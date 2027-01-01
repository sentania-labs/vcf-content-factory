"""Content handler for views and dashboards (vcfcf_packaging sync integration).

Views and dashboards are always synced together (they share a single
content-import zip). This handler's content_type is "views" because views
must be imported before dashboards can reference them, but the sync call
also imports all dashboards whose YAML files are passed alongside views.

For the bundle sync orchestrator, the convention is:
  - views handler (sync_order=3): sync yaml_paths of view YAMLs
  - dashboards handler (sync_order=4): sync yaml_paths of dashboard YAMLs

Each handler only imports its own type. The shared marker/owner discovery
is done once in the handler using the session passed in.

Delete uses the UI session (Ext.Direct RPC for views,
dashboard.action for dashboards).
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
from vcfcf_supermetrics.client import VCFOpsClient, VCFOpsError

from .client import (
    all_skipped_content_types,
    check_dashboard_materialization,
    current_user_name,
    discover_marker_filename,
    get_current_user,
    import_content_zip,
    import_shortfall_errors,
    plan_dashboard_import,
    print_import_count_warnings,
    skipped_import_advice,
)
from .loader import DashboardValidationError, load_view, load_dashboard
from .packager import build_import_zip
from . import sm_columns
from .ui_client import (
    SAME_ID_COPY_NOTE,
    UIClientError,
    VCFOpsUIClient,
    dashboard_delete_blockers,
)


def _sm_resolver_or_fail(views, items, result: SyncResult):
    """The ``supermetric:"<name>"`` column resolver for ``views`` (issue
    #270): each column binds to the SM of its view's own content set, then
    the factory, from the same corpus ``vcfcf_dashboards sync`` reads.

    Returns the renderer callable, or None after marking every one of
    ``items`` failed with the column errors (ambiguous, unresolved, or an
    id-less SM), so nothing is imported with a column bound to the wrong SM
    or to none.
    """
    resolver = sm_columns.load_sm_corpus().resolver()
    errors = resolver.column_errors(views)
    if not errors:
        return resolver.uuid_for
    message = "; ".join(errors)
    for item in items:
        result.items.append(
            ItemResult(name=item.name, status="failed", message=message)
        )
    return None


def views_not_imported_message(view_names) -> str:
    """A dashboard imported while the views it shows, shipped in the same
    import, were not. Same text in the installer templates."""
    return ("imported, but the views it shows, shipped in the same import, "
            "were not imported: " + ", ".join(view_names) + " (see "
            "VIEW_DEFINITIONS above). Those widgets stay empty until the "
            "views exist.")


def _all_skipped_message(api_result: dict, content_type: str) -> str:
    """WARN text when THIS content type imported nothing, else "".

    ``state == FINISHED`` on its own used to be reported as ok, so an
    import that skipped every object looked like a successful sync.

    The content-type filter is not optional. Every zip these handlers
    send carries two content types (the dashboards handler deliberately
    re-imports the views the views handler just imported), so an
    unfiltered check reports a dashboard that imported fine as "changed
    nothing" whenever the co-shipped views were skipped. Each handler
    speaks only for its own type.
    """
    flagged = all_skipped_content_types(api_result, (content_type,))
    if content_type not in flagged:
        return ""
    imported, skipped = flagged[content_type]
    return (
        f"import finished but changed nothing for {content_type} "
        f"(imported={imported} skipped={skipped}). "
        + skipped_import_advice(content_type)
    )


def _materialization_by_id(session, dashboards, owner_user_id=None) -> dict:
    """``{dashboard id: MaterializationStatus}`` after a FINISHED import (#167).

    ``{"__error__": message}`` when the check itself failed, so every
    dashboard says it is unverified instead of a bare ok. ``owner_user_id``
    (the importing user) lets an ABSENT status say when the export held
    nothing at all for that owner, which means a broken export, not a
    missing dashboard.
    """
    def _on_wait(count: int, seconds: int) -> None:
        print(
            f"  WAIT  MATERIALIZATION WAIT: {count} dashboard(s) still building; "
            f"re-checking once in {seconds} s",
            flush=True,
        )

    try:
        statuses = check_dashboard_materialization(
            session, dashboards, on_wait=_on_wait, owner_user_id=owner_user_id,
        )
    except Exception as exc:  # noqa: BLE001  advisory check; never fail the import over it
        return {"__error__": str(exc)}
    return {st.id: st for st in statuses}


def _materialization_item(d, status) -> ItemResult:
    """ItemResult for one dashboard from its phase-2 status.

    Waiting on an adapter kind the target lacks is a failure (it never
    completes on its own). Still building after the re-check, or absent
    from the instance, is a warn with the reason, so bundle sync counts it
    in its "need attention" trailer. Only complete is a bare ok.
    """
    from vcfcf_core.dashboards.materialization import (
        COMPLETE,
        STALLED,
        describe_status,
    )

    if status is None or status.state == COMPLETE:
        return ItemResult(name=d.name, status="ok")
    message = f"MATERIALIZATION {status.state.upper()}: {describe_status(status)}"
    if status.state == STALLED:
        return ItemResult(name=d.name, status="failed", message=message)
    return ItemResult(name=d.name, status="warn", message=message)


class ViewsHandler(ContentHandler):
    content_type = "views"
    sync_order = 3

    def validate(self, yaml_paths: List[str]) -> ValidateResult:
        result = ValidateResult(content_type=self.content_type)
        for p in yaml_paths:
            try:
                v = load_view(Path(p))
                result.items.append(ItemResult(name=v.name, status="ok"))
            except (DashboardValidationError, Exception) as exc:
                result.items.append(
                    ItemResult(name=p, status="failed", message=str(exc))
                )
        return result

    def sync(self, yaml_paths: List[str], session: VCFOpsClient) -> SyncResult:
        result = SyncResult(content_type=self.content_type)
        views = []
        for p in yaml_paths:
            try:
                v = load_view(Path(p))
                views.append(v)
            except (DashboardValidationError, Exception) as exc:
                result.items.append(
                    ItemResult(name=p, status="failed", message=str(exc))
                )

        if not views:
            return result

        sm_resolver = _sm_resolver_or_fail(views, views, result)
        if sm_resolver is None:
            return result

        # Every license expired (8.18.7): the import would drop the views
        # while reporting it finished. Refuse before sending, unless
        # VCFOPS_IGNORE_EXPIRED_LICENSE=1; an unclear answer (9.x 404) skips
        # this.
        from .client import license_preflight
        lic = license_preflight(session)
        license_refusal = lic.refusal("views")
        if license_refusal:
            for v in views:
                result.items.append(
                    ItemResult(name=v.name, status="failed", message=license_refusal))
            return result
        if lic.warning("views"):
            print(f"WARNING: {lic.warning('views')}", file=sys.stderr)

        try:
            user = get_current_user(session)
            marker = discover_marker_filename(session)
            # Import views-only (no dashboards)
            blob = build_import_zip(
                views, [],
                owner_user_id=user["id"],
                owner_username=current_user_name(user),
                marker_filename=marker,
                sm_resolver=sm_resolver,
            )
            api_result = import_content_zip(session, blob)
        except VCFOpsError as exc:
            for v in views:
                result.items.append(
                    ItemResult(name=v.name, status="failed", message=str(exc))
                )
            return result

        from .client import import_type_verdict
        state = api_result.get("state", "")
        all_skipped = _all_skipped_message(api_result, "VIEW_DEFINITIONS")
        shortfall = " ".join(import_shortfall_errors(
            api_result, ("VIEW_DEFINITIONS",), lic.could_be_8x,
            {"VIEW_DEFINITIONS": len(views)}))
        print_import_count_warnings(api_result, ("VIEW_DEFINITIONS",))
        # "ok" only when the result says every view sent was imported
        # (imported equals the count sent, nothing skipped or failed); a task
        # state other than FINISHED is a failure.
        verdict, _n, verdict_msg = import_type_verdict(
            api_result, "VIEW_DEFINITIONS", len(views), lic.could_be_8x)
        for v in views:
            if shortfall:
                result.items.append(
                    ItemResult(name=v.name, status="failed",
                               message=f"IMPORT SHORTFALL: {shortfall}")
                )
            elif state == "FINISHED" and all_skipped:
                result.items.append(
                    ItemResult(name=v.name, status="warn", message=all_skipped)
                )
            elif verdict == "ok":
                result.items.append(ItemResult(name=v.name, status="ok"))
            else:
                result.items.append(
                    ItemResult(name=v.name,
                               status="failed" if verdict == "error" else "warn",
                               message=verdict_msg)
                )
        return result

    def delete(
        self,
        names: List[str],
        session: VCFOpsClient,
        force: bool = False,
        ids: Optional[Dict[str, str]] = None,
    ) -> DeleteResult:
        """Delete each view by name through the UI session.

        A name more than one view carries is refused: none is deleted and
        each copy's id is listed (the listing once collapsed duplicates to
        the last one, which was deleted whoever owned it). ``ids`` (bundle
        uninstall): ``{name: YAML id}``; a name in it is deleted only when
        the one view of that name carries that id, otherwise kept and
        reported (``not_owned``).
        """
        result = DeleteResult(content_type=self.content_type)
        try:
            ui = VCFOpsUIClient.from_env()
            ui.login()
        except (UIClientError, Exception) as exc:
            for name in names:
                result.items.append(
                    ItemResult(name=name, status="failed",
                               message=f"UI login failed: {exc}")
                )
            return result

        try:
            groups = ui.list_views()
            all_views: list = []
            for item in groups:
                if isinstance(item, dict):
                    for key in ("viewDefinitions", "views", "items"):
                        sub = item.get(key)
                        if isinstance(sub, list):
                            all_views.extend(sub)
                            break
                    else:
                        if "id" in item:
                            all_views.append(item)
                elif isinstance(item, list):
                    all_views.extend(item)

            by_name: dict = {}
            for v in all_views:
                if "id" in v and v.get("name"):
                    by_name.setdefault(v["name"], []).append(str(v["id"]))

            for name in names:
                view_ids = by_name.get(name) or []
                if not view_ids:
                    result.items.append(
                        ItemResult(name=name, status="skipped", outcome="absent",
                                   message="not found on instance")
                    )
                    continue
                if len(view_ids) > 1:
                    result.items.append(ItemResult(
                        name=name, status="failed",
                        message=(f"{len(view_ids)} views carry this name "
                                 f"({', '.join(view_ids)}); none deleted. Remove the "
                                 f"intended copy by id in the UI.")))
                    continue
                view_id = view_ids[0]
                want = (ids or {}).get(name)
                if want and view_id.lower() != want.lower():
                    result.items.append(ItemResult(
                        name=name, status="skipped", outcome="not_owned",
                        message=f"kept: not this bundle's copy (instance id {view_id}, "
                                f"bundle id {want})"))
                    continue
                try:
                    ui.delete_view(view_id, name)
                    result.items.append(ItemResult(name=name, status="ok", outcome="removed"))
                except (UIClientError, Exception) as exc:
                    result.items.append(
                        ItemResult(name=name, status="failed", message=str(exc))
                    )
        finally:
            try:
                ui.logout()
            except Exception:
                pass

        return result


class DashboardsHandler(ContentHandler):
    content_type = "dashboards"
    sync_order = 4

    def validate(self, yaml_paths: List[str]) -> ValidateResult:
        result = ValidateResult(content_type=self.content_type)
        for p in yaml_paths:
            try:
                d = load_dashboard(Path(p))
                result.items.append(ItemResult(name=d.name, status="ok"))
            except (DashboardValidationError, Exception) as exc:
                result.items.append(
                    ItemResult(name=p, status="failed", message=str(exc))
                )
        return result

    def sync(self, yaml_paths: List[str], session: VCFOpsClient) -> SyncResult:
        result = SyncResult(content_type=self.content_type)
        dashboards = []
        for p in yaml_paths:
            try:
                d = load_dashboard(Path(p))
                dashboards.append(d)
            except (DashboardValidationError, Exception) as exc:
                result.items.append(
                    ItemResult(name=p, status="failed", message=str(exc))
                )

        if not dashboards:
            return result

        # Collect view names referenced by View widgets across all dashboards.
        # The renderer needs ViewDef objects (for their UUIDs) even though views
        # are not re-imported alongside dashboards. Resolve them by scanning the
        # repo's views/ directory, which lives at the same level as dashboards/.
        # Dashboard YAML paths are absolute (e.g. /repo/dashboards/foo.yaml),
        # so repo root = Path(yaml_paths[0]).parent.parent.
        referenced_view_names = {
            w.view_name
            for d in dashboards
            for w in d.widgets
            if w.type == "View" and w.view_name
        }
        views_by_name = {}
        if referenced_view_names:
            repo_root = Path(yaml_paths[0]).parent.parent
            views_dir = repo_root / "views"
            if views_dir.is_dir():
                for vp in sorted(views_dir.rglob("*.y*ml")):
                    try:
                        v = load_view(vp)
                        if v.name in referenced_view_names:
                            views_by_name[v.name] = v
                    except Exception:  # noqa: BLE001
                        pass
            missing = referenced_view_names - set(views_by_name)
            if missing:
                for d in dashboards:
                    result.items.append(
                        ItemResult(
                            name=d.name,
                            status="failed",
                            message=(
                                f"view(s) referenced but not found in views/: "
                                f"{', '.join(sorted(missing))}"
                            ),
                        )
                    )
                return result

        sm_resolver = _sm_resolver_or_fail(
            list(views_by_name.values()), dashboards, result)
        if sm_resolver is None:
            return result

        # Widget types this instance's version cannot import (issue #199):
        # one such dashboard loses every dashboard in the import, so every
        # dashboard is refused, before anything is sent. A dashboard with
        # section_fallback: omit is imported without its Sections instead.
        dashboards, refusal, notes = plan_dashboard_import(session, dashboards)
        for note in notes:
            print(f"  WARN  {note}", file=sys.stderr)
        if refusal:
            for d in dashboards:
                result.items.append(
                    ItemResult(name=d.name, status="failed", message=f"REFUSED: {refusal}")
                )
            return result

        try:
            user = get_current_user(session)
            marker = discover_marker_filename(session)
            # Pass resolved views alongside dashboards so the renderer can
            # look up viewDefinitionId for each View widget. The views are
            # already installed from the views sync step; re-importing them
            # here is idempotent and harmless.
            blob = build_import_zip(
                list(views_by_name.values()),
                dashboards,
                owner_user_id=user["id"],
                owner_username=current_user_name(user),
                marker_filename=marker,
                sm_resolver=sm_resolver,
            )
            api_result = import_content_zip(session, blob)
        except VCFOpsError as exc:
            for d in dashboards:
                result.items.append(
                    ItemResult(name=d.name, status="failed", message=str(exc))
                )
            return result

        state = api_result.get("state", "")
        all_skipped = _all_skipped_message(api_result, "DASHBOARDS")
        shortfall = " ".join(import_shortfall_errors(api_result, ("DASHBOARDS",)))
        materialization = {}
        if state == "FINISHED" and (shortfall or not all_skipped):
            # After a shortfall this is the by-id existence check: it says
            # which dashboards are absent.
            materialization = _materialization_by_id(
                session, dashboards, owner_user_id=user.get("id"))
        # The views re-imported with these dashboards speak through this
        # handler only when they fell short (the views handler reports the
        # rest of their outcome).
        print_import_count_warnings(api_result)
        view_shortfall = " ".join(import_shortfall_errors(
            api_result, ("VIEW_DEFINITIONS",), True,
            {"VIEW_DEFINITIONS": len(views_by_name)}))
        if view_shortfall:
            for name in sorted(views_by_name):
                result.items.append(ItemResult(
                    name=name, status="failed",
                    message=f"IMPORT SHORTFALL (re-imported with the dashboards): {view_shortfall}",
                ))
        for d in dashboards:
            if shortfall:
                st = materialization.get(str(getattr(d, "id", "") or "").lower())
                on_instance = (
                    f" On the instance: MATERIALIZATION {st.state.upper()}."
                    if st is not None and "__error__" not in materialization else ""
                )
                result.items.append(ItemResult(
                    name=d.name, status="failed",
                    message=f"IMPORT SHORTFALL: {shortfall}{on_instance}",
                ))
            elif state == "FINISHED" and all_skipped:
                result.items.append(
                    ItemResult(name=d.name, status="warn", message=all_skipped)
                )
            elif state == "FINISHED" and "__error__" in materialization:
                result.items.append(ItemResult(
                    name=d.name, status="warn",
                    message=(
                        "MATERIALIZATION UNCHECKED: imported, but could not check whether it finished "
                        f"building: {materialization['__error__']}"
                    ),
                ))
            elif state == "FINISHED":
                item = _materialization_item(
                    d, materialization.get(str(getattr(d, "id", "") or "").lower()))
                # The views this dashboard shows were re-imported with it and
                # were not imported: imported, but not a clean success.
                lost_views = sorted({
                    w.view_name for w in getattr(d, "widgets", []) or []
                    if getattr(w, "type", None) == "View" and w.view_name in views_by_name
                }) if view_shortfall else []
                if lost_views and item.status == "ok":
                    item = ItemResult(name=d.name, status="warn",
                                      message=views_not_imported_message(lost_views))
                result.items.append(item)
            else:
                result.items.append(
                    ItemResult(name=d.name, status="warn",
                               message=f"import state={state}")
                )
        return result

    def delete(
        self,
        names: List[str],
        session: VCFOpsClient,
        force: bool = False,
        ids: Optional[Dict[str, str]] = None,
    ) -> DeleteResult:
        """Delete each dashboard by name, verified by a strict re-list.

        ``ids`` (bundle uninstall): ``{name: YAML id}``; a name in it is
        deleted only as the dashboard carrying that id, otherwise kept and
        reported (``not_owned``). A name several dashboards carry is refused.
        """
        result = DeleteResult(content_type=self.content_type)
        try:
            ui = VCFOpsUIClient.from_env()
            ui.login()
        except (UIClientError, Exception) as exc:
            for name in names:
                result.items.append(
                    ItemResult(name=name, status="failed",
                               message=f"UI login failed: {exc}")
                )
            return result

        try:
            # Strict listing, name -> every id, and a verified delete: HTTP 200
            # from deleteTab is not a delete (knowledge/lessons/
            # ui-delete-200-is-not-a-delete.md).
            all_dashboards = ui.list_dashboards_strict()
            by_name: dict = {}
            for d in all_dashboards:
                if d.get("name") and d.get("id"):
                    by_name.setdefault(d["name"], []).append(str(d["id"]))

            to_delete = []
            for name in names:
                listed = by_name.get(name) or []
                if not listed:
                    result.items.append(
                        ItemResult(name=name, status="skipped", outcome="absent",
                                   message="not found on instance")
                    )
                    continue
                if len(listed) > 1:
                    result.items.append(ItemResult(
                        name=name, status="failed",
                        message=(f"{len(listed)} dashboards carry this name "
                                 f"({', '.join(listed)}); none deleted. Delete by id: "
                                 f"python3 -m vcfcf_dashboards delete-dashboard <id>...")))
                    continue
                want = (ids or {}).get(name)
                if want and listed[0].lower() != want.lower():
                    result.items.append(ItemResult(
                        name=name, status="skipped", outcome="not_owned",
                        message=f"kept: not this bundle's copy (instance id {listed[0]}, "
                                f"bundle id {want})"))
                    continue
                to_delete.append((listed[0], name))

            if to_delete:
                try:
                    session_user = current_user_name(get_current_user(session),
                                                     default="") or None
                except Exception:  # noqa: BLE001 - the owner is then not compared
                    session_user = None
                try:
                    res = ui.delete_dashboards_verified(to_delete, before=all_dashboards)
                    for _, name in res.deleted:
                        result.items.append(ItemResult(name=name, status="ok", outcome="removed"))
                    for e in res.remaining:
                        why = dashboard_delete_blockers(e, session_user)
                        result.items.append(ItemResult(
                            name=str(e.get("name")), status="failed",
                            message=("still listed after the delete (the server "
                                     "answered 200)"
                                     + (f"; likely cause: {'; '.join(why)}" if why else "")
                                     + f"; {SAME_ID_COPY_NOTE}")))
                    for _, name in res.unverifiable + res.unlisted:
                        result.items.append(ItemResult(
                            name=name, status="failed",
                            message="delete not verified: "
                                    + (res.note or "not listed before the delete")))
                except (UIClientError, Exception) as exc:
                    for _, name in to_delete:
                        result.items.append(
                            ItemResult(name=name, status="failed", message=str(exc))
                        )
        finally:
            try:
                ui.logout()
            except Exception:
                pass

        return result


HANDLERS = [ViewsHandler(), DashboardsHandler()]
