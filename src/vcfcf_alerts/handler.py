"""Content handler for alert definitions (vcfcf_packaging sync integration).

Exposes a module-level HANDLER instance that the vcfcf_packaging sync
orchestrator discovers automatically.

Sync order 6 — after symptoms (5).  Alerts reference symptoms by name
so symptoms must be synced first to ensure all ids are resolvable.
"""
from __future__ import annotations

from pathlib import Path
from typing import List

from vcfcf_packaging.handler import (
    ContentHandler,
    DeleteResult,
    ItemResult,
    SyncResult,
    ValidateResult,
)

from .client import VCFOpsAlertsClient, VCFOpsAlertsError
from .loader import AlertDef, AlertValidationError, load_file, load_recommendations
from .sync import delete_alert_and_recommendations, delete_recommendation, sync_alerts

#: Where the path-only sync entry point reads recommendations from.
DEFAULT_RECOMMENDATION_DIR = "content/recommendations"


class AlertsHandler(ContentHandler):
    content_type = "alerts"
    sync_order = 6

    def validate(self, yaml_paths: List[str]) -> ValidateResult:
        result = ValidateResult(content_type=self.content_type)
        for p in yaml_paths:
            try:
                ad = load_file(Path(p))
                result.items.append(ItemResult(name=ad.name, status="ok"))
            except (AlertValidationError, Exception) as exc:
                result.items.append(
                    ItemResult(name=p, status="failed", message=str(exc))
                )
        return result

    def sync(self, yaml_paths: List[str], session) -> SyncResult:  # noqa: ANN001
        """Sync alerts from paths; their recommendations come from
        content/recommendations (the path-only entry point has no bundle)."""
        return self.sync_loaded(None, yaml_paths, session)

    def sync_loaded(self, alerts, yaml_paths: List[str], session,  # noqa: ANN001
                    recommendations=None) -> SyncResult:
        """Sync ``alerts`` (loaded by the bundle; None loads ``yaml_paths``)
        with their recommendations installed and attached (issue #346).

        ``recommendations``: the bundle's, all installed; None loads
        content/recommendations and installs those the alerts reference.
        """
        result = SyncResult(content_type=self.content_type)
        if alerts is None:
            alerts = []
            for p in yaml_paths:
                try:
                    alerts.append(load_file(Path(p)))
                except (AlertValidationError, Exception) as exc:
                    result.items.append(
                        ItemResult(name=p, status="failed", message=str(exc))
                    )
        install_all = recommendations is not None
        if recommendations is None:
            try:
                recommendations = load_recommendations(DEFAULT_RECOMMENDATION_DIR)
            except AlertValidationError as exc:
                result.items.append(ItemResult(
                    name="(recommendations)", status="failed", message=str(exc)))
                return result
        if not alerts:
            return result
        try:
            client = VCFOpsAlertsClient.from_env()
        except VCFOpsAlertsError as exc:
            result.items.append(
                ItemResult(name="(auth)", status="failed", message=str(exc))
            )
            return result

        source = "the bundle manifest's recommendations" if install_all else None
        for e in sync_alerts(client, alerts, recommendations, install_all=install_all,
                             recommendation_source=source):
            if e.status == "info":
                continue
            if e.kind == "recommendation":
                name = f"recommendation {e.name} ({e.ident})"
            elif e.kind == "detach":
                name = f"{e.name}: detached {e.ident}"
            else:
                name = e.name
            status = {"ok": "ok", "warn": "warn"}.get(e.status, "failed")
            result.items.append(ItemResult(name=name, status=status,
                                           message=e.message or e.action))
        return result

    def delete(
        self,
        names: List[str],
        session,  # noqa: ANN001
        force: bool = False,
        recommendations=None,
        keep_recommendations=(),
    ) -> DeleteResult:
        """Delete each alert, then the factory recommendations it had
        attached that no other alert uses (never forced; issue #346).

        ``names`` are alert names or alert YAML paths (bundle uninstall
        passes paths; each is loaded for its name). ``recommendations``: the
        bundle's, whose keys are the ones this delete may remove; None loads
        content/recommendations. ``force`` (skip the cross-bundle check) is
        never passed on to a recommendation delete.

        With ``recommendations`` given (bundle uninstall), every key the
        manifest lists is then removed too, whether or not an alert carried
        it, because bundle sync installs every one of them: the delete
        mirrors the install, and does not depend on finding the alerts.
        Each is reported deleted, kept (still referenced) or already absent.
        Without it, only keys attached to the deleted alerts are touched:
        content/recommendations is every factory recommendation, not this
        delete's own.

        ``keep_recommendations``: keys never deleted here, already reported
        by the caller (bundle uninstall keeps a recommendation another
        sync-enabled bundle lists, and says so itself).
        """
        keep = set(keep_recommendations or ())
        sweep_manifest = recommendations is not None
        result = DeleteResult(content_type=self.content_type)
        if recommendations is None:
            try:
                recommendations = load_recommendations(DEFAULT_RECOMMENDATION_DIR)
            except AlertValidationError as exc:
                result.items.append(ItemResult(
                    name="(recommendations)", status="failed", message=str(exc)))
                return result
        owned = {r.id for r in recommendations}
        try:
            client = VCFOpsAlertsClient.from_env()
        except VCFOpsAlertsError as exc:
            result.items.append(
                ItemResult(name="(auth)", status="failed", message=str(exc))
            )
            return result

        handled: set = set()
        for name in names:
            path = Path(name)
            if path.suffix in (".yaml", ".yml") and path.is_file():
                try:
                    # Only the name is needed; the bundle already enforced
                    # its own prefix rule when it loaded.
                    name = load_file(path, enforce_framework_prefix=False).name
                except (AlertValidationError, Exception) as exc:
                    result.items.append(
                        ItemResult(name=str(path), status="failed", message=str(exc)))
                    continue
            try:
                ad = client.find_by_name(name)
            except VCFOpsAlertsError as exc:
                result.items.append(
                    ItemResult(name=name, status="failed", message=str(exc)))
                continue
            if ad is None:
                result.items.append(ItemResult(name=name, status="skipped", outcome="absent",
                                               message="not found on instance"))
                continue
            for e in delete_alert_and_recommendations(client, ad, owned, keep=keep):
                if e.kind == "recommendation":
                    handled.add(e.ident)
                label = name if e.kind == "alert" else f"{name}: recommendation {e.ident}"
                result.items.append(_item(label, e))

        if sweep_manifest:
            for key in sorted(owned - handled - keep):
                e = delete_recommendation(client, key, check_absent=True)
                result.items.append(_item(f"recommendation {key}", e))
        return result


def _item(label: str, e) -> ItemResult:
    """A delete event as an item: deleted, kept and already absent are ok
    (the message says which); anything else failed. ``outcome`` says what
    is left on the instance: a key kept because an alert still uses it is
    ``in_use``; a non-factory key the deleted alert carried is ``info``
    (bundle uninstall was not asked to remove it)."""
    status = "ok" if e.status in ("ok", "info") else "failed"
    outcome = ""
    if status == "ok":
        if e.action == "deleted":
            outcome = "removed"
        elif e.action == "absent":
            outcome = "absent"
        elif e.action == "kept":
            outcome = "info" if "not a recommendation the factory defines" in e.message \
                else "in_use"
    return ItemResult(name=label, status=status, message=e.message or e.action,
                      outcome=outcome)


HANDLER = AlertsHandler()
