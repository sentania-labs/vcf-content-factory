"""VCF Operations Suite API client for alert definition management.

Alert definitions use direct REST (not content-zip) because they are
identified by name; the server assigns id on create.

Endpoints used:
  GET    /api/alertdefinitions            list (paged)
  GET    /api/alertdefinitions/{id}       fetch one
  POST   /api/alertdefinitions            create
  PUT    /api/alertdefinitions            update (id in body)
  DELETE /api/alertdefinitions/{id}       delete
  PUT    /api/alertdefinitions/{id}/enable   enable
  PUT    /api/alertdefinitions/{id}/disable  disable

Symptom name resolution:
  GET    /api/symptomdefinitions          used to build name→id map at sync time

Recommendations (issue #346, recommendation_sync_wire_format.md):
  POST   /api/content/operations/import   recommendationdefs.xml (creates
                                          under the factory key; REST POST
                                          cannot, it assigns its own id)
  GET    /api/recommendations?id=...      verify presence (the by-key GET's
                                          answers are not measured)
  DELETE /api/recommendations/{key}       never with force=true
"""
from __future__ import annotations

from typing import Dict, Iterator, Optional, Tuple
from urllib.parse import quote

from vcfcf_common.client import VCFOpsClient, VCFOpsError


class VCFOpsAlertsError(VCFOpsError):
    pass


class VCFOpsAlertsClient(VCFOpsClient):
    """VCFOpsClient subclass with alert definition helpers."""

    def list_alerts(self, page_size: int = 1000) -> Iterator[dict]:
        page = 0
        while True:
            r = self._request(
                "GET",
                "/api/alertdefinitions",
                params={"page": page, "pageSize": page_size},
            )
            if r.status_code != 200:
                raise VCFOpsAlertsError(
                    f"list failed ({r.status_code}): {r.text}"
                )
            body = r.json()
            items = body.get("alertDefinitions") or []
            for item in items:
                yield item
            info = body.get("pageInfo") or {}
            total = info.get("totalCount", len(items))
            if (page + 1) * page_size >= total or not items:
                return
            page += 1

    def find_by_name(self, name: str) -> Optional[dict]:
        """Return the first alert definition with matching name, or None."""
        for ad in self.list_alerts():
            if ad.get("name") == name:
                return ad
        return None

    def get_symptom_name_to_id_map(self, page_size: int = 1000) -> Dict[str, str]:
        """Fetch all symptom definitions and return a name→id mapping.

        Used at alert sync time to resolve YAML symptom name references
        to the server-assigned IDs that the alert definition wire format
        requires.
        """
        result: Dict[str, str] = {}
        page = 0
        while True:
            r = self._request(
                "GET",
                "/api/symptomdefinitions",
                params={"page": page, "pageSize": page_size},
            )
            if r.status_code != 200:
                raise VCFOpsAlertsError(
                    f"symptom list failed ({r.status_code}): {r.text}"
                )
            body = r.json()
            items = body.get("symptomDefinitions") or []
            for sd in items:
                sid = sd.get("id")
                sname = sd.get("name")
                if sid and sname:
                    result[sname] = sid
            info = body.get("pageInfo") or {}
            total = info.get("totalCount", len(items))
            if (page + 1) * page_size >= total or not items:
                return result
            page += 1

    def create_alert(self, body: dict) -> dict:
        """POST a new alert definition. id must be absent or null."""
        r = self._request("POST", "/api/alertdefinitions", json=body)
        if r.status_code not in (200, 201):
            raise VCFOpsAlertsError(
                f"create alert failed ({r.status_code}): {r.text}"
            )
        return r.json()

    def update_alert(self, alert_id: str, body: dict) -> dict:
        """PUT an existing alert definition. id must be set in body."""
        body = dict(body)
        body["id"] = alert_id
        r = self._request("PUT", "/api/alertdefinitions", json=body)
        if r.status_code != 200:
            raise VCFOpsAlertsError(
                f"update alert failed ({r.status_code}): {r.text}"
            )
        return r.json()

    def upsert_alert(
        self, body: dict
    ) -> tuple[str, dict]:
        """Create or update by name. Returns ('created'|'updated', alert_dict)."""
        existing = self.find_by_name(body["name"])
        if existing:
            updated = self.update_alert(existing["id"], body)
            return ("updated", updated)
        created = self.create_alert(body)
        return ("created", created)

    def get_alert(self, alert_id: str) -> dict:
        """GET one alert definition by id."""
        r = self._request("GET", f"/api/alertdefinitions/{quote(alert_id, safe='')}")
        if r.status_code != 200:
            raise VCFOpsAlertsError(
                f"read alert {alert_id} failed ({r.status_code}): {r.text}"
            )
        return r.json()

    def recommendations_present(self, keys) -> set:
        """The subset of ``keys`` present on the instance, from the list
        endpoint filtered by id (``GET /api/recommendations?id=..``,
        repeatable). The list form is the measured one; what
        ``GET /api/recommendations/{key}`` answers for a missing key is not
        recorded (the spec documents only 200). Only ids in the response
        that were asked for count, so a server that ignored the filter
        still gives the right answer. Raises on any non-200."""
        keys = list(keys)
        if not keys:
            return set()
        r = self._request("GET", "/api/recommendations", params={"id": keys})
        if r.status_code != 200:
            raise VCFOpsAlertsError(
                f"list recommendations failed ({r.status_code}): {r.text}"
            )
        body = r.json() or {}
        found = {item.get("id") for item in (body.get("recommendations") or [])
                 if isinstance(item, dict)}
        return {k for k in keys if k in found}

    def delete_recommendation(self, key: str) -> Tuple[str, str]:
        """DELETE one recommendation, never forced.

        Returns ``("deleted", "")`` on 200/204 (204 also answers an unknown
        key, so callers re-read with :meth:`recommendations_present`), or ``("referenced", text)`` on
        the 500 "is referenced by Alert Definition(s)": another alert still
        uses it. ``force=true`` would delete it anyway and leave a dangling id
        in every alert's map, failing that alert's next PUT, so it is never
        sent. Anything else raises.
        """
        r = self._request("DELETE", f"/api/recommendations/{quote(key, safe='')}")
        if r.status_code in (200, 204):
            return ("deleted", "")
        if r.status_code == 500 and "is referenced by" in (r.text or ""):
            return ("referenced", r.text)
        raise VCFOpsAlertsError(
            f"delete recommendation {key} failed ({r.status_code}): {r.text}"
        )

    def import_recommendations(self, recommendations) -> dict:
        """Import ``recommendations`` by content zip and return the import
        result (unchecked: see ``recommendation_import_problems``). The zip
        builder refuses a bare key before anything is sent. The stock-id
        guard runs inside ``import_content_zip``, but its baseline holds no
        recommendation ids, so it does not stop a key that collides with a
        product recommendation; ``sync_alerts`` refuses a key already
        attached to an alert the factory does not define."""
        from vcfcf_core.alerts.recommendation_import import build_recommendation_import_zip
        from vcfcf_dashboards.client import (
            discover_marker_filename,
            get_current_user,
            import_content_zip,
        )
        from vcfcf_common.client import VCFOpsError

        recs = list(recommendations)
        try:
            # Refuse a bad key before any call to the instance.
            build_recommendation_import_zip(recs, "probe", "probe")
        except ValueError as exc:
            raise VCFOpsAlertsError(str(exc)) from None
        try:
            owner = get_current_user(self)["id"]
            if self._marker_filename is None:
                self._marker_filename = discover_marker_filename(self)
            blob = build_recommendation_import_zip(recs, owner, self._marker_filename)
            return import_content_zip(self, blob)
        except VCFOpsAlertsError:
            raise
        except VCFOpsError as exc:
            raise VCFOpsAlertsError(f"recommendation import failed: {exc}") from exc

    def delete_alert(self, alert_id: str) -> None:
        r = self._request("DELETE", f"/api/alertdefinitions/{alert_id}")
        if r.status_code not in (200, 204):
            raise VCFOpsAlertsError(
                f"delete failed ({r.status_code}): {r.text}"
            )

    def enable_alert(self, alert_id: str) -> None:
        r = self._request("PUT", f"/api/alertdefinitions/{alert_id}/enable")
        if r.status_code != 200:
            raise VCFOpsAlertsError(
                f"enable failed ({r.status_code}): {r.text}"
            )

    def disable_alert(self, alert_id: str) -> None:
        r = self._request("PUT", f"/api/alertdefinitions/{alert_id}/disable")
        if r.status_code != 200:
            raise VCFOpsAlertsError(
                f"disable failed ({r.status_code}): {r.text}"
            )
