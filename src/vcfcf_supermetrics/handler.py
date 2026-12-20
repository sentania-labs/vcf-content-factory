"""Content handler for super metrics (vcfcf_packaging sync integration).

Exposes a module-level HANDLER instance that the vcfcf_packaging sync
orchestrator discovers automatically.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Dict, List, Optional

from vcfcf_packaging.handler import (
    ContentHandler,
    DeleteResult,
    ItemResult,
    SyncResult,
    ValidateResult,
)

from .client import VCFOpsClient, VCFOpsError
from .loader import SuperMetricValidationError, load_file


class SuperMetricsHandler(ContentHandler):
    content_type = "supermetrics"
    sync_order = 1

    def validate(self, yaml_paths: List[str]) -> ValidateResult:
        result = ValidateResult(content_type=self.content_type)
        for p in yaml_paths:
            try:
                sm = load_file(Path(p))
                result.items.append(ItemResult(name=sm.name, status="ok"))
            except (SuperMetricValidationError, Exception) as exc:
                result.items.append(
                    ItemResult(name=p, status="failed", message=str(exc))
                )
        return result

    def sync(self, yaml_paths: List[str], session: VCFOpsClient) -> SyncResult:
        result = SyncResult(content_type=self.content_type)
        bundle = []
        for p in yaml_paths:
            try:
                sm = load_file(Path(p))
                bundle.append({
                    "id": sm.id,
                    "name": sm.name,
                    "formula": sm.formula,
                    "description": sm.description,
                    "unitId": sm.unit_id,
                    "resourceKinds": sm.resource_kinds,
                })
            except (SuperMetricValidationError, Exception) as exc:
                result.items.append(
                    ItemResult(name=p, status="failed", message=str(exc))
                )

        if not bundle:
            return result

        # An instance whose every license has expired (8.18.7) drops super
        # metrics from an import while reporting it finished: refuse before
        # sending, unless VCFOPS_IGNORE_EXPIRED_LICENSE=1. Any unclear answer
        # (9.x 404) skips this; the import result check below is what
        # guarantees an honest status.
        import sys
        from vcfcf_dashboards.client import license_preflight
        lic = license_preflight(session)
        refusal = lic.refusal("super metrics")
        if refusal:
            for entry in bundle:
                result.items.append(
                    ItemResult(name=entry["name"], status="failed", message=refusal))
            return result
        if lic.warning("super metrics"):
            print(f"WARNING: {lic.warning('super metrics')}", file=sys.stderr)

        try:
            api_result = session.import_supermetrics_bundle(bundle)
        except VCFOpsError as exc:
            for entry in bundle:
                result.items.append(
                    ItemResult(name=entry["name"], status="failed", message=str(exc))
                )
            return result

        # Report per-item results based on import summary
        summaries = api_result.get("operationSummaries") or []
        imported = sum(int(s.get("imported") or 0) for s in summaries)
        failed = sum(int(s.get("failed") or 0) for s in summaries)
        errors = [
            msg
            for s in summaries
            for msg in (s.get("errorMessages") or [])
        ]

        from vcfcf_dashboards.client import (
            import_shortfall_errors,
            import_type_verdict,
            print_import_count_warnings,
        )
        print_import_count_warnings(api_result)
        shortfall = " ".join(import_shortfall_errors(
            api_result, None, lic.could_be_8x, {"SUPER_METRICS": len(bundle)}))
        # "ok" only when the result says every super metric sent was imported
        # (imported equals the count sent, nothing skipped or failed, after
        # the client's ghost-state retry), never from the count sent alone.
        verdict, _n, verdict_msg = import_type_verdict(
            api_result, "SUPER_METRICS", len(bundle), lic.could_be_8x)
        for entry in bundle:
            if shortfall:
                result.items.append(
                    ItemResult(name=entry["name"], status="failed",
                               message=f"IMPORT SHORTFALL: {shortfall}")
                )
            elif verdict == "error":
                result.items.append(
                    ItemResult(name=entry["name"], status="failed", message=verdict_msg))
            elif verdict == "unconfirmed":
                result.items.append(
                    ItemResult(name=entry["name"], status="warn", message=verdict_msg))
            elif failed > 0 and errors:
                result.items.append(
                    ItemResult(
                        name=entry["name"],
                        status="warn",
                        message="; ".join(errors[:2]),
                    )
                )
            else:
                result.items.append(
                    ItemResult(name=entry["name"], status="ok")
                )
        return result

    def delete(
        self,
        names: List[str],
        session: VCFOpsClient,
        force: bool = False,
        ids: Optional[Dict[str, str]] = None,
    ) -> DeleteResult:
        """Delete each super metric by name.

        ``ids`` (bundle uninstall): ``{name: YAML id}``. A name in it is
        deleted only as the instance object carrying that id; a same-named
        super metric with another id is kept and reported
        (``not_owned``), never deleted. A name not in it is deleted by name,
        as before (the caller decided, e.g. ``--force`` on an id-less YAML).
        """
        result = DeleteResult(content_type=self.content_type)
        for name in names:
            try:
                want = (ids or {}).get(name)
                if want:
                    matches = session.find_all_by_name(name)
                    ours = [m for m in matches
                            if str(m.get("id", "")).lower() == want.lower()]
                    if not ours:
                        if matches:
                            others = ", ".join(sorted(str(m.get("id", "?")) for m in matches))
                            result.items.append(ItemResult(
                                name=name, status="skipped", outcome="not_owned",
                                message=f"kept: not this bundle's copy (instance id "
                                        f"{others}, bundle id {want})"))
                        else:
                            result.items.append(ItemResult(
                                name=name, status="skipped", outcome="absent",
                                message="not found on instance"))
                        continue
                    sm = ours[0]
                else:
                    sm = session.find_by_name(name)
                if sm is None:
                    result.items.append(
                        ItemResult(name=name, status="skipped", outcome="absent",
                                   message="not found on instance")
                    )
                    continue
                # DELETE returns 409 when SM is still referenced by a view/formula
                r = session._request("DELETE", f"/api/supermetrics/{sm['id']}")
                if r.status_code in (200, 204):
                    result.items.append(ItemResult(name=name, status="ok", outcome="removed"))
                elif r.status_code == 409:
                    if force:
                        # Force: still can't delete a referenced SM via the API.
                        # Report as warn — the caller may want to clean up views first.
                        result.items.append(
                            ItemResult(
                                name=name,
                                status="warn",
                                outcome="in_use",
                                message="409 Conflict: still referenced by other content; "
                                        "delete dependents first",
                            )
                        )
                    else:
                        result.items.append(
                            ItemResult(
                                name=name,
                                status="skipped",
                                outcome="in_use",
                                message="referenced by other content (use --force to attempt deletion)",
                            )
                        )
                else:
                    result.items.append(
                        ItemResult(
                            name=name,
                            status="failed",
                            message=f"HTTP {r.status_code}: {r.text[:120]}",
                        )
                    )
            except VCFOpsError as exc:
                result.items.append(
                    ItemResult(name=name, status="failed", message=str(exc))
                )
        return result

HANDLER = SuperMetricsHandler()
