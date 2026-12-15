"""argparse CLI for vcfcf_extractor.

Subcommands:
  extract dashboard  -- walk a dashboard and its deps, emit YAML + manifest
  list-dashboards    -- list dashboards available on the lab instance
  reverse-local      -- one dashboard JSON + its views to YAML (offline)
  import-local       -- a whole content tree (every type) to YAML (offline)

No interactive prompts anywhere in this module.  All missing required flags
produce a clear error message and a non-zero exit code.  The /extract slash
command is the interactive UX; this module is the scriptable workhorse.

Connection:
  --host / VCFOPS_HOST    hostname or IP of the VCF Ops instance
  --user / VCFOPS_USER    admin-privileged username
  --password / VCFOPS_PASSWORD  password

Credentials are read from the environment (sourced from .env automatically
by the _env loader).  The CLI never prompts for missing credentials --
it aborts with a clear error naming the missing variable.
"""
from __future__ import annotations

import argparse
import os
import sys


# ---------------------------------------------------------------------------
# Top-level parser + subcommand dispatch
# ---------------------------------------------------------------------------

def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m vcfcf_extractor",
        description=(
            "Reverse-engineering toolkit for VCF Operations content.\n"
            "\n"
            "Pulls a live dashboard (and its dependency graph) from a VCF Ops\n"
            "instance and emits factory-shape YAML under bundles/third_party/<slug>/\n"
            "plus a bundle manifest that vcfcf_packaging build can consume.\n"
            "\n"
            "Connection is controlled by env vars or --host/--user/--password flags.\n"
            "No interactive prompts -- missing required flags abort with a clear error."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    # Global connection flags (apply to all subcommands)
    conn = p.add_argument_group("connection (defaults from env / .env)")
    conn.add_argument(
        "--profile", metavar="NAME",
        default=None,
        help=(
            "Credential profile to use (prod or devel; any further profile is "
            "named from its VCFOPS_<NAME>_* prefix, lowercased, e.g. devel_9_1; "
            "default: 'devel'). "
            "Reads VCFOPS_<PROFILE>_HOST/USER/PASSWORD from .env. "
            "Explicit --host / --user / --password flags override the profile."
        ),
    )
    conn.add_argument(
        "--host", metavar="HOST",
        help="VCF Ops hostname or IP (overrides profile VCFOPS_<P>_HOST)",
    )
    conn.add_argument(
        "--user", metavar="USER",
        help=("VCF Ops username (overrides profile VCFOPS_<P>_USER). The user logs "
              "in against the profile's AUTH_SOURCE unless --auth-source is given "
              "(or --host names another host, which logs in as Local)"),
    )
    conn.add_argument(
        "--password", metavar="PASSWORD",
        help="VCF Ops password (overrides profile VCFOPS_<P>_PASSWORD)",
    )
    conn.add_argument(
        "--auth-source", metavar="NAME", dest="auth_source", default=None,
        help=("auth source to log in against, by name as the instance lists it "
              "(e.g. Local, ad); overrides VCFOPS_<P>_AUTH_SOURCE. Without it: the "
              "profile's AUTH_SOURCE, except that a --host different from the "
              "profile's host uses Local; --user/--password alone keep the "
              "profile's source (issue #318)"),
    )
    conn.add_argument(
        "--no-verify-ssl", action="store_true",
        help="Disable SSL certificate verification",
    )

    sub = p.add_subparsers(dest="subcommand", metavar="SUBCOMMAND")
    sub.required = True

    # --- extract -----------------------------------------------------------
    extract_p = sub.add_parser(
        "extract",
        help="Extract content from a live VCF Ops instance",
        description=(
            "Extract content (dashboard, views, super metrics) from a live VCF Ops\n"
            "instance and emit factory-shape YAML + a bundle manifest.\n"
            "\n"
            "Phase 1 supports 'dashboard' only.  See also: extract --help."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    extract_sub = extract_p.add_subparsers(dest="extract_type", metavar="TYPE")
    extract_sub.required = True

    # extract dashboard
    dash_p = extract_sub.add_parser(
        "dashboard",
        help="Extract a dashboard and its dependency graph (views, super metrics)",
        description=(
            "Walk a dashboard's dependency graph (dashboard -> views -> super metrics,\n"
            "plus SM->SM recursion) and emit factory-shape YAML + a bundle manifest.\n"
            "\n"
            "Required: one of --dashboard-id or --dashboard-name; --bundle-slug;\n"
            "          --author; --license; --description-file\n"
            "\n"
            "In --dry-run mode the dependency walk is printed without writing files.\n"
            "\n"
            "Examples:\n"
            "  python -m vcfcf_extractor extract dashboard \\\n"
            "    --dashboard-name 'IDPS Planner' \\\n"
            "    --bundle-slug idps-planner \\\n"
            "    --author 'Scott Bowe' \\\n"
            "    --license Proprietary \\\n"
            "    --description-file bundles/third_party/idps-planner/DESCRIPTION.md \\\n"
            "    --source-url https://sentania.net \\\n"
            "    --source-version 3.2 \\\n"
            "    --yes\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_dashboard_flags(dash_p)

    # --- reverse-local -----------------------------------------------------
    rl_p = sub.add_parser(
        "reverse-local",
        help="Reverse-port local MP source files (dashboard JSON + view XML) to factory YAML",
        description=(
            "Convert original MP dashboard JSON and view XML source files into\n"
            "factory-shape YAML without touching a live VCF Ops instance.\n"
            "\n"
            "SM UUID->name resolution is driven by the ported SM YAML files\n"
            "(--sm-dir), so @supermetric:\"<name>\" cross-references are emitted\n"
            "rather than raw sm_<uuid> tokens.\n"
            "\n"
            "Unsupported widget types (PropertyList, ResourceRelationshipAdvanced)\n"
            "emit WARN per dashboard and are skipped — results are still written\n"
            "with the remaining supported widgets.\n"
            "\n"
            "After writing YAML, a structural round-trip diff is run:\n"
            "  MATCH      — rendered JSON matches source JSON structure\n"
            "  PARTIAL    — rendered differs (divergences listed)\n"
            "  UNSUPPORTED — no supported widgets could be rendered\n"
            "\n"
            "Examples:\n"
            "  python -m vcfcf_extractor reverse-local \\\n"
            "    --dashboard-json 'reference/references/vmbro_vcf_operations_vcommunity/Management Pack/content/dashboards/Cluster Performance 2.0.json' \\\n"
            "    --view-xml-dir 'reference/references/vmbro_vcf_operations_vcommunity/Management Pack/content/reports' \\\n"
            "    --sm-dir content/sdk-adapters/vcommunity/supermetrics \\\n"
            "    --output-views content/sdk-adapters/vcommunity/views \\\n"
            "    --output-dashboards content/sdk-adapters/vcommunity/dashboards\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    rl_p.add_argument(
        "--dashboard-json", metavar="PATH", required=True,
        help=(
            "Path to source dashboard JSON file.  May contain one or many "
            "dashboards in the '{entries, dashboards[]}' content-zip shape, or "
            "a single bare dashboard object."
        ),
    )
    rl_p.add_argument(
        "--view-xml-dir", metavar="DIR", required=True,
        help=(
            "Directory containing source view XML files.  Each file may contain "
            "many <ViewDef> elements; all are scanned and merged into a single "
            "UUID->ViewDef map."
        ),
    )
    rl_p.add_argument(
        "--sm-dir", metavar="DIR", required=True,
        help=(
            "Directory of ported SM YAML files used to build the UUID->name map "
            "for rewriting sm_<uuid> view column attributes to "
            "@supermetric:\"<name>\".  Point at the pak's supermetrics/ subdir."
        ),
    )
    rl_p.add_argument(
        "--output-views", metavar="DIR", required=True,
        help="Directory where emitted view YAML files are written.",
    )
    rl_p.add_argument(
        "--output-dashboards", metavar="DIR", required=True,
        help="Directory where emitted dashboard YAML files are written.",
    )
    rl_p.add_argument(
        "--name-path", metavar="FOLDER", default=None,
        help=(
            "Override the name_path (UI folder) in emitted dashboard YAML. "
            "Pass '' to suppress the name_path field entirely. "
            "Default: preserve the source JSON's namePath / folder prefix."
        ),
    )
    rl_p.add_argument(
        "--no-diff", action="store_true",
        help="Skip the round-trip diff check (faster; use when views are incomplete).",
    )
    rl_p.add_argument(
        "--dry-run", action="store_true",
        help="Parse and plan without writing any files.",
    )

    # --- import-local ------------------------------------------------------
    # The offline converter for whole content trees (every type, every
    # fidelity field). A sibling, not an extension of reverse-local: that
    # command keeps its one-dashboard contract and output for its users.
    from .importer import add_parser as _add_import_local
    _add_import_local(sub)

    # --- list-dashboards ---------------------------------------------------
    list_p = sub.add_parser(
        "list-dashboards",
        help="List dashboards available on the lab instance (name + UUID)",
        description=(
            "Query the live VCF Ops instance for all available dashboards and print\n"
            "each one as 'UUID  name' for use in subsequent extract commands.\n"
            "\n"
            "The --folder flag filters to dashboards under a specific UI folder.\n"
            "\n"
            "Examples:\n"
            "  python -m vcfcf_extractor list-dashboards\n"
            "  python -m vcfcf_extractor list-dashboards --folder 'IDPS'\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    list_p.add_argument(
        "--folder", metavar="FOLDER",
        help="Filter to dashboards under this folder name (substring match)",
    )

    return p


def _add_dashboard_flags(p: argparse.ArgumentParser) -> None:
    """Add all flags for the 'extract dashboard' subcommand."""

    # Identification (one of id or name required)
    id_group = p.add_argument_group("dashboard identification (one required)")
    id_group.add_argument(
        "--dashboard-id", metavar="UUID",
        help="Dashboard UUID (preferred; unambiguous)",
    )
    id_group.add_argument(
        "--dashboard-name", metavar="NAME",
        help="Dashboard display name (resolved via list-dashboards; must match exactly)",
    )

    # Required attribution
    req = p.add_argument_group("attribution (required)")
    req.add_argument(
        "--bundle-slug", metavar="SLUG", required=True,
        help=(
            "Short identifier for the bundle, e.g. 'idps-planner'.  "
            "Used as the directory name under third_party/ and "
            "the manifest filename (third_party/<slug>/PROJECT.yaml)."
        ),
    )
    req.add_argument(
        "--author", metavar="AUTHOR", required=True,
        help="Attribution line for the bundle README, e.g. 'Scott Bowe'",
    )
    req.add_argument(
        "--license", metavar="LICENSE", required=True,
        help=(
            "SPDX identifier or free-form license name, "
            "e.g. 'MIT', 'Apache-2.0', 'Proprietary', 'CC-BY-4.0'"
        ),
    )
    req.add_argument(
        "--description-file", metavar="PATH", required=True,
        help=(
            "Path to a Markdown file containing the long-form bundle description.  "
            "Written by the /extract slash command to "
            "bundles/third_party/<slug>/DESCRIPTION.md before invoking this CLI."
        ),
    )

    # Optional provenance
    prov = p.add_argument_group("provenance (optional)")
    prov.add_argument(
        "--source-url", metavar="URL",
        help="URL where the source dashboard can be found or referenced",
    )
    prov.add_argument(
        "--source-version", metavar="VERSION",
        help="Version string for the source dashboard, e.g. '3.2'",
    )

    # Output control
    out = p.add_argument_group("output control")
    out.add_argument(
        "--output-dir", metavar="DIR", default="third_party",
        help="Root directory for emitted YAML and manifest (default: third_party)",
    )

    # Per-type filters
    filt = p.add_argument_group("dependency filters")
    filt.add_argument(
        "--skip-supermetric", metavar="NAME", action="append", default=[],
        help=(
            "Skip a super metric by name (may be repeated).  Use when a dependency "
            "already exists in the factory repo or should not be redistributed."
        ),
    )
    filt.add_argument(
        "--include-customgroup", metavar="NAME", action="append", default=[],
        help=(
            "Force-include a custom group by name (may be repeated).  "
            "Phase 1: custom group extraction is not yet implemented; this flag "
            "is accepted but has no effect (a WARN is emitted instead)."
        ),
    )

    # Prefix
    pfx = p.add_argument_group("prefix (optional)")
    pfx.add_argument(
        "--prefix", metavar="PREFIX", default="",
        help=(
            "Prepend this string to every super metric name, view name, and dashboard "
            "name in the extracted bundle, e.g. '[IDPS] '.  Cross-references are "
            "rewritten automatically: SM->SM @supermetric:\"...\" refs in formulas and "
            "dashboard widget view: refs are all updated to use the prefixed names.  "
            "UUIDs (id: fields) are never touched.  Filenames on disk are also "
            "unchanged — only display names get the prefix."
        ),
    )

    # Run mode
    mode = p.add_argument_group("run mode")
    mode.add_argument(
        "--dry-run", action="store_true",
        help=(
            "Walk the dependency graph and print the plan without writing any files.  "
            "Use this to preview what would be extracted before committing."
        ),
    )
    mode.add_argument(
        "--yes", action="store_true",
        help="Skip the confirmation prompt and proceed immediately",
    )


# ---------------------------------------------------------------------------
# Subcommand handlers
# ---------------------------------------------------------------------------

def _resolve_credentials(args) -> tuple[str, str, str, bool, str]:
    """Resolve host/user/password from flags then the active credential profile.

    Returns (host, user, password, verify_ssl, auth_source). The auth source
    follows :func:`vcfcf_common.ui_login.choose_auth_source` (issue #318):
    --auth-source, else Local when --host differs from the profile's host,
    else the profile's AUTH_SOURCE, else Local.
    Aborts with a clear error if any required value is missing.

    CLI flags (--host / --user / --password) take priority over profile values.
    Profile is resolved from --profile flag > VCFOPS_PROFILE env var > "devel".
    """
    from vcfcf_common._env import load_dotenv, resolve_profile_credentials
    from vcfcf_common.ui_login import choose_auth_source, is_local_source
    load_dotenv()

    profile = getattr(args, "profile", None)
    try:
        creds = resolve_profile_credentials(profile, default="devel")
        profile_host = creds.host
        profile_user = creds.user
        profile_password = creds.password
        profile_verify_ssl = creds.verify_ssl
        profile_var = f"VCFOPS_{creds.profile_name.upper()}_AUTH_SOURCE"
        # An unset variable resolves to "Local"; only a set one is the profile's.
        profile_source = ((creds.auth_source or "").strip()
                          if os.environ.get(profile_var, "").strip() else "")
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)

    host = (args.host or "").strip() or profile_host
    user = (args.user or "").strip() or profile_user
    password = (args.password or "").strip() or profile_password
    verify_ssl = profile_verify_ssl
    if getattr(args, "no_verify_ssl", False):
        verify_ssl = False

    missing = []
    if not host:
        missing.append("VCFOPS_DEVEL_HOST (or --host)")
    if not user:
        missing.append("VCFOPS_DEVEL_USER (or --user)")
    if not password:
        missing.append("VCFOPS_DEVEL_PASSWORD (or --password)")
    if missing:
        print(
            f"ERROR: missing required connection parameters: {', '.join(missing)}",
            file=sys.stderr,
        )
        print(
            "  Set them in the .env file at the repo root or pass them as flags.",
            file=sys.stderr,
        )
        sys.exit(1)
    flag_source = getattr(args, "auth_source", None)
    auth_source, origin = choose_auth_source(
        profile_source=profile_source, profile_var=profile_var,
        profile_host=profile_host, host_flag=args.host, source_flag=flag_source)
    if (not is_local_source(auth_source) or (args.host or "").strip()
            or (args.user or "").strip() or (flag_source or "").strip()):
        print(f"Auth source: {auth_source!r} from {origin}")
    return host, user, password, verify_ssl, auth_source


def cmd_extract_dashboard(args) -> int:
    """Handler for: python -m vcfcf_extractor extract dashboard ..."""
    from .extractor import extract_dashboard

    if not args.dashboard_id and not args.dashboard_name:
        print(
            "ERROR: one of --dashboard-id or --dashboard-name is required",
            file=sys.stderr,
        )
        return 1

    from pathlib import Path
    desc_path = Path(args.description_file)
    if not args.dry_run and not desc_path.exists():
        print(
            f"ERROR: --description-file not found: {desc_path}",
            file=sys.stderr,
        )
        print(
            "  Create this file with the bundle's long-form description before running.",
            file=sys.stderr,
        )
        return 1

    host, user, password, verify_ssl, auth_source = _resolve_credentials(args)

    return extract_dashboard(
        host=host,
        user=user,
        password=password,
        verify_ssl=verify_ssl,
        auth_source=auth_source,
        dashboard_id=args.dashboard_id or None,
        dashboard_name=args.dashboard_name or None,
        bundle_slug=args.bundle_slug,
        author=args.author,
        license_=args.license,
        description_file=desc_path,
        source_url=args.source_url or "",
        source_version=args.source_version or "",
        output_dir=args.output_dir,
        skip_supermetrics=set(args.skip_supermetric or []),
        include_customgroups=list(args.include_customgroup or []),
        prefix=getattr(args, "prefix", "") or "",
        dry_run=args.dry_run,
        yes=args.yes,
    )


def cmd_reverse_local(args) -> int:
    """Handler for: python -m vcfcf_extractor reverse-local ..."""
    from pathlib import Path
    from .reverse_local import reverse_local_port

    rc = reverse_local_port(
        source_dashboard_json=Path(args.dashboard_json),
        source_view_xml_dir=Path(args.view_xml_dir),
        sm_yaml_dir=Path(args.sm_dir),
        output_views_dir=Path(args.output_views),
        output_dashboards_dir=Path(args.output_dashboards),
        name_path_override=args.name_path,  # None means "preserve source"
        dry_run=args.dry_run,
        run_diff=not args.no_diff,
    )
    if rc == 0 and not args.dry_run:
        # Factory next steps stay with the factory CLI: the library
        # (vcfcf_core.extractor.reverse_local) has no `validate` to point at.
        print()
        print("Next steps:")
        print("  1. Review emitted YAML files")
        print("  2. Validate: python3 -m vcfcf_dashboards validate")
        print("  3. Address any PARTIAL/WARN items manually")
    return rc


def cmd_list_dashboards(args) -> int:
    """Handler for: python -m vcfcf_extractor list-dashboards ..."""
    from .extractor import list_dashboards

    host, user, password, verify_ssl, auth_source = _resolve_credentials(args)
    return list_dashboards(
        host=host,
        user=user,
        password=password,
        verify_ssl=verify_ssl,
        auth_source=auth_source,
        folder_filter=getattr(args, "folder", None) or "",
    )


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def main() -> None:
    parser = _build_parser()
    args = parser.parse_args()

    if args.subcommand == "list-dashboards":
        sys.exit(cmd_list_dashboards(args))
    elif args.subcommand == "reverse-local":
        sys.exit(cmd_reverse_local(args))
    elif args.subcommand == "import-local":
        from .importer import run as _run_import_local
        sys.exit(_run_import_local(args))
    elif args.subcommand == "extract":
        if args.extract_type == "dashboard":
            sys.exit(cmd_extract_dashboard(args))
        else:
            print(f"ERROR: unknown extract type: {args.extract_type}", file=sys.stderr)
            sys.exit(1)
    else:
        print(f"ERROR: unknown subcommand: {args.subcommand}", file=sys.stderr)
        sys.exit(1)
