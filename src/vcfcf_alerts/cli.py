"""CLI: validate / list / sync / delete / enable / disable alert definitions."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List

from vcfcf_common._profile_cli import add_profile_arg, validate_profile_arg, resolve_profile_from_args

from .client import VCFOpsAlertsClient, VCFOpsAlertsError
from .sync import (
    delete_alert_and_recommendations, delete_recommendation, format_event, sync_alerts,
)
from .loader import (
    AlertDef, AlertValidationError,
    Recommendation,
    load_dir, load_file,
    load_recommendations,
)

DEFAULT_ALERT_DIR = "content/alerts"
DEFAULT_SYMPTOM_DIR = "content/symptoms"
DEFAULT_RECOMMENDATION_DIR = "content/recommendations"


def _collect_alerts(paths: List[str]) -> List[AlertDef]:
    if not paths:
        return load_dir(DEFAULT_ALERT_DIR)
    defs: List[AlertDef] = []
    for p in paths:
        path = Path(p)
        if path.is_dir():
            defs.extend(load_dir(path))
        else:
            defs.append(load_file(path))
    return defs


def _collect_repo_symptom_names() -> set:
    """Return the set of symptom names defined in the local symptoms/ dir.

    Used for cross-reference validation during validate command.
    Missing symptoms/ dir is not an error — some alerts reference only
    built-in symptoms.
    """
    symptom_dir = Path(DEFAULT_SYMPTOM_DIR)
    if not symptom_dir.exists():
        return set()
    try:
        from vcfcf_symptoms.loader import load_dir as load_symptoms
        return {sd.name for sd in load_symptoms(symptom_dir)}
    except ImportError:
        return set()
    except Exception as e:
        print(f"WARN: failed to load symptoms from {symptom_dir}: {e}", file=sys.stderr)
        return set()


def _collect_repo_recommendations() -> List[Recommendation]:
    """Return the list of Recommendation objects from the local recommendations/ dir."""
    rec_dir = Path(DEFAULT_RECOMMENDATION_DIR)
    try:
        return load_recommendations(rec_dir)
    except Exception as e:
        if not rec_dir.exists():
            return []
        print(f"WARN: failed to load recommendations from {rec_dir}: {e}", file=sys.stderr)
        return []


def sync_refusal_warnings(defs, recs) -> List[str]:
    """What ``sync`` would refuse in ``defs`` / ``recs``, one message each:
    an alert whose recommendations do not resolve to keys with priorities
    the Suite API takes (inline legacy form, gap or no 1, a non-factory
    name), and a recommendation key content import fails the whole file on.
    Offline: the same checks sync runs before it sends anything."""
    from vcfcf_core.alerts.recommendation_import import content_import_key_problem

    rec_map = {r.name: r for r in recs}
    out: List[str] = []
    for d in defs:
        try:
            d.recommendation_priority_map(rec_map)
        except AlertValidationError as e:
            out.append(str(e))
    for r in recs:
        problem = content_import_key_problem(r.id)
        if problem:
            src = r.source_file or r.name
            out.append(f"{src}: recommendation {r.name!r}: {problem}")
    return out


def cmd_validate(args) -> int:
    validate_profile_arg(args)  # validate --profile name if supplied; exits on unknown profile
    try:
        defs = _collect_alerts(args.paths)
    except AlertValidationError as e:
        print(f"INVALID: {e}", file=sys.stderr)
        return 1

    repo_symptom_names = _collect_repo_symptom_names()
    repo_recs = _collect_repo_recommendations()
    rec_map = {r.name: r for r in repo_recs}

    rc = 0
    for d in defs:
        try:
            d.validate_symptom_refs(repo_symptom_names)
        except AlertValidationError as e:
            print(f"WARN: {e}", file=sys.stderr)
            # Cross-ref warnings are non-fatal at validate time — alerts
            # may reference built-in symptoms that we cannot enumerate
            # without a live instance. The sync command fails hard on
            # unresolvable symptoms.

    # Recommendation cross-ref validation is fatal — if a factory-prefixed
    # recommendation name doesn't exist in recommendations/,
    # the AlertContent.xml would have a dangling ref.
    for d in defs:
        try:
            d.validate_recommendation_refs(rec_map)
        except AlertValidationError as e:
            print(f"INVALID: {e}", file=sys.stderr)
            rc = 1

    # What sync refuses (issue #346), said at validate time. A warning, not
    # INVALID: the pak / XML path tolerates some of it, and existing content
    # (legacy inline recommendations) still validates while it migrates.
    for msg in sync_refusal_warnings(defs, repo_recs):
        print(f"WARN: sync will refuse: {msg}", file=sys.stderr)

    # Stock content ids (#345): no alert or recommendation may ship under a
    # stock id (ids as rendered into AlertContent.xml / a pak). Checked
    # before the OK line, which prints only when every check passed.
    from vcfcf_packaging.stock_ids import alert_definitions, report_stock_ids
    try:
        rc |= report_stock_ids(alert_definitions(defs, repo_recs),
                               "alert definitions and recommendations")
    except ValueError as e:
        # AlertContent did not render (every bundle and pak renders it):
        # two definitions under one id, or a symptom-set threshold the XML
        # cannot carry.
        print(f"INVALID: {e}", file=sys.stderr)
        return 1

    if rc == 0:
        symptom_count = len(_collect_repo_symptom_names())
        print(
            f"OK: {symptom_count} symptom definition(s), "
            f"{len(defs)} alert definition(s), "
            f"{len(repo_recs)} recommendation(s) valid"
        )
        for d in defs:
            print(
                f"  - {d.name}  "
                f"({d.adapter_kind}/{d.resource_kind}, "
                f"criticality={d.criticality})"
            )
        for r in repo_recs:
            print(
                f"  - {r.name}  "
                f"({r.adapter_kind}, ref={r.id})"
            )

    # Slug-uniqueness check across content/ and third_party/*/
    if not args.paths:
        try:
            from vcfcf_packaging.project import check_slug_uniqueness
            for content_type, default_dir in (
                ("alerts", DEFAULT_ALERT_DIR),
                ("recommendations", DEFAULT_RECOMMENDATION_DIR),
            ):
                slug_errors = check_slug_uniqueness(
                    content_type=content_type,
                    content_type_dir=default_dir,
                )
                if slug_errors:
                    for err in slug_errors:
                        print(f"SLUG-COLLISION: {err}", file=sys.stderr)
                    rc = 1
        except ImportError:
            pass  # vcfcf_packaging not available — skip cross-provenance check

    return rc


def cmd_list(args) -> int:
    profile, default = resolve_profile_from_args(args)
    client = VCFOpsAlertsClient.from_env(profile=profile, default_profile=default)
    for ad in client.list_alerts():
        print(f"{ad.get('id')}  {ad.get('name')}")
    return 0


def _load_sync_recommendations(args) -> List[Recommendation]:
    """Every recommendation the synced alerts may reference: each
    ``--recommendations-dir`` (default content/recommendations). A load
    error is fatal here: sync must not attach a partial set."""
    dirs = getattr(args, "recommendations_dir", None) or [DEFAULT_RECOMMENDATION_DIR]
    recs: List[Recommendation] = []
    for d in dirs:
        recs.extend(load_recommendations(d))
    seen: dict = {}
    for r in recs:
        if r.name in seen:
            raise AlertValidationError(
                f"recommendation name {r.name!r} is defined in both "
                f"{seen[r.name]} and {r.source_file}")
        seen[r.name] = r.source_file
    return recs


def _print_events(events) -> int:
    rc = 0
    for e in events:
        line = format_event(e)
        if e.status == "failed":
            rc = 1
            print(line, file=sys.stderr)
        elif line:
            print(line)
    return rc


def cmd_sync(args) -> int:
    try:
        defs = _collect_alerts(args.paths)
        recs = _load_sync_recommendations(args)
    except AlertValidationError as e:
        print(f"INVALID: {e}", file=sys.stderr)
        return 1
    if not defs:
        print("nothing to sync", file=sys.stderr)
        return 1

    profile, default = resolve_profile_from_args(args)
    client = VCFOpsAlertsClient.from_env(profile=profile, default_profile=default)

    # Recommendations by content zip first, then alerts by REST with their
    # recommendationPriorityMap, then a read-back of each (issue #346).
    print("resolving symptom definitions and installing recommendations on instance...")
    return _print_events(sync_alerts(client, defs, recs))


def cmd_enable(args) -> int:
    profile, default = resolve_profile_from_args(args)
    client = VCFOpsAlertsClient.from_env(profile=profile, default_profile=default)
    ad = client.find_by_name(args.name)
    if not ad:
        print(f"not found: {args.name}", file=sys.stderr)
        return 1
    client.enable_alert(ad["id"])
    print(f"enabled  {ad['id']}  {args.name}")
    return 0


def cmd_disable(args) -> int:
    profile, default = resolve_profile_from_args(args)
    client = VCFOpsAlertsClient.from_env(profile=profile, default_profile=default)
    ad = client.find_by_name(args.name)
    if not ad:
        print(f"not found: {args.name}", file=sys.stderr)
        return 1
    client.disable_alert(ad["id"])
    print(f"disabled {ad['id']}  {args.name}")
    return 0


def _yaml_recommendation_keys(name: str, recs: List[Recommendation]) -> "List[str] | None":
    """The keys of the factory recommendations the alert YAML named ``name``
    references (under ``content/alerts``), or None when no alert YAML has
    that name. An alert sync refused may have left these on the instance
    attached to nothing (before the refusal moved ahead of the import)."""
    try:
        defs = load_dir(DEFAULT_ALERT_DIR)
    except AlertValidationError as e:
        print(f"WARN: cannot read {DEFAULT_ALERT_DIR} for {name!r}'s recommendations: {e}",
              file=sys.stderr)
        return None
    by_name = {r.name: r for r in recs}
    for d in defs:
        if d.name == name:
            return sorted({by_name[ref.name].id for ref in d.recommendations
                           if ref.name in by_name})
    return None


def cmd_delete(args) -> int:
    try:
        recs = _load_sync_recommendations(args)
    except AlertValidationError as e:
        print(f"INVALID: {e}", file=sys.stderr)
        return 1
    owned = {r.id for r in recs}
    profile, default = resolve_profile_from_args(args)
    client = VCFOpsAlertsClient.from_env(profile=profile, default_profile=default)
    ad = client.find_by_name(args.name)
    if not ad:
        keys = _yaml_recommendation_keys(args.name, recs)
        if not keys:
            print(f"not found: {args.name}", file=sys.stderr)
            return 1
        # The alert is gone (or never synced) but its YAML names factory
        # recommendations: remove them, as bundle uninstall does when the
        # alert is already gone. Unforced: one another alert uses is kept.
        events = [delete_recommendation(client, k, check_absent=True) for k in keys]
        if all(e.action == "absent" for e in events):
            # Nothing on the instance, nothing done: still "not found".
            print(f"not found: {args.name} (its recommendations are already absent)",
                  file=sys.stderr)
            return 1
        print(f"alert not on the instance: {args.name}; removing the "
              f"recommendations its YAML names")
        return _print_events(events)
    # The alert first, then each factory recommendation it had attached,
    # never forced (issue #346).
    return _print_events(delete_alert_and_recommendations(client, ad, owned))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="vcfcf_alerts")
    sub = p.add_subparsers(dest="cmd", required=True)

    pv = sub.add_parser("validate", help="validate YAML definitions")
    pv.add_argument("paths", nargs="*")
    add_profile_arg(pv, default="prod")
    pv.set_defaults(func=cmd_validate)

    pl = sub.add_parser("list", help="list alert definitions on the instance")
    add_profile_arg(pl, default="prod")
    pl.set_defaults(func=cmd_list)

    ps = sub.add_parser(
        "sync",
        help="install the recommendations the alerts reference, then "
             "create/update alert definitions from YAML with them attached",
    )
    ps.add_argument("paths", nargs="*")
    ps.add_argument(
        "--recommendations-dir", action="append", metavar="DIR",
        help="directory of recommendation YAML the alerts reference "
             f"(repeatable; default {DEFAULT_RECOMMENDATION_DIR})",
    )
    add_profile_arg(ps, default="devel")
    ps.set_defaults(func=cmd_sync)

    pe = sub.add_parser(
        "enable",
        help="enable an alert definition by name (public API endpoint)",
    )
    pe.add_argument("name")
    add_profile_arg(pe, default="devel")
    pe.set_defaults(func=cmd_enable)

    pdi = sub.add_parser(
        "disable",
        help="disable an alert definition by name",
    )
    pdi.add_argument("name")
    add_profile_arg(pdi, default="devel")
    pdi.set_defaults(func=cmd_disable)

    pd = sub.add_parser(
        "delete",
        help="delete an alert definition by name, then the factory "
             "recommendations it had attached that no other alert uses; "
             "with the alert not on the instance, the factory "
             "recommendations its YAML (content/alerts) names",
    )
    pd.add_argument("name")
    pd.add_argument(
        "--recommendations-dir", action="append", metavar="DIR",
        help="directory of the factory's recommendation YAML: only these "
             f"are deleted (repeatable; default {DEFAULT_RECOMMENDATION_DIR})",
    )
    add_profile_arg(pd, default="devel")
    pd.set_defaults(func=cmd_delete)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except VCFOpsAlertsError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
