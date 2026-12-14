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
from .sync import sync_alerts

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

        for e in sync_alerts(client, alerts, recommendations, install_all=install_all):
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
    ) -> DeleteResult:
        result = DeleteResult(content_type=self.content_type)
        try:
            client = VCFOpsAlertsClient.from_env()
        except VCFOpsAlertsError as exc:
            result.items.append(
                ItemResult(name="(auth)", status="failed", message=str(exc))
            )
            return result

        for name in names:
            try:
                ad = client.find_by_name(name)
                if ad is None:
                    result.items.append(
                        ItemResult(
                            name=name,
                            status="skipped",
                            message="not found on instance",
                        )
                    )
                    continue
                client.delete_alert(ad["id"])
                result.items.append(ItemResult(name=name, status="ok"))
            except VCFOpsAlertsError as exc:
                result.items.append(
                    ItemResult(name=name, status="failed", message=str(exc))
                )
        return result


HANDLER = AlertsHandler()
