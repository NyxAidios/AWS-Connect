"""Restore saved searches or select bookmarked rows in native resource views."""

from PyQt6.QtCore import QSignalBlocker, Qt
from PyQt6.QtWidgets import QTreeWidget

from ..aws.bookmark_resolution import BookmarkNotFound, bookmark_target_missing
from ..aws.s3_listing import split_s3_address
from ..bookmarks import DRILL_LEVELS, row_identity
from ..constants import strings
from ..logging_utils import logger

ROLE = Qt.ItemDataRole.UserRole


def _select_row(app, widget, resource, level, row):
    if isinstance(widget, QTreeWidget):
        items = (widget.topLevelItem(index) for index in range(widget.topLevelItemCount()))
        roles = (0, ROLE)
    else:
        items = (widget.item(index) for index in range(widget.count()))
        roles = (ROLE,)
    identity = row_identity(resource, level, row)
    for item in items:
        if row_identity(resource, level, item.data(*roles) or {}) == identity:
            if item.isHidden():
                app._active_search_field().clear()
            widget.setCurrentItem(item)
            widget.scrollToItem(item)
            widget.setFocus()
            return item
    raise BookmarkNotFound()


def _show_resolved_rows(app, target):
    app._active_search_field().clear()
    ref = target.bookmark
    resource = ref.resource
    if resource == "s3":
        app.s3_widget.show_bookmark(target)
        return
    scope = app._resource_cache_key(*ref.context)
    previous = app._resource_cache.get(resource, {}).get(scope, {})
    if previous.get("items") is not target.levels[0]:
        app._cache_resource_items(resource, *ref.context, target.levels[0])
    if resource in DRILL_LEVELS:
        drills = getattr(app, f"_{resource}_drill_cache")
        children = drills.setdefault(scope, {})
        for index, (parent, rows) in enumerate(zip(target.ancestors, target.levels[1:])):
            base = parent["base"]
            key = base["ARN"] if resource == "ecs" or index == 0 else base["_cache_key"]
            children[key] = rows
        setattr(app, f"_{resource}_drilling", False)
    app._restore_cached_resource(resource, *ref.context)
    if resource in DRILL_LEVELS:
        columns = getattr(app, f"_{resource}_lists")
        for level, row in zip(DRILL_LEVELS[resource], target.ancestors):
            _select_row(app, columns[level], resource, level, row)
        column = columns[ref.kind]
        item = _select_row(app, column, resource, ref.kind, target.row)
        if ref.kind != "container":
            column.itemActivated.emit(item)
    else:
        _select_row(app, app._resource_trees[resource], resource, ref.kind, target.row)


def _clear_old_context(app):
    for resource in ("ec2", "rds", "ecs", "eks", "s3"):
        app._begin_resource_request(resource)
        app._set_tab_loading(resource, False)
        app._last_refresh_times.pop(resource, None)
    app._displayed_resource_contexts.clear()
    for resource in ("ec2", "rds"):
        setattr(app, f"{resource}_all_items", [])
        app._resource_trees[resource].clear()
        getattr(app, f"update_{resource}_action_buttons")()
    for resource, levels in DRILL_LEVELS.items():
        app._clear_drill_levels(resource, levels)
        setattr(app, f"_{resource}_drilling", False)
        getattr(app, f"update_{resource}_action_buttons")()
    app.s3_widget.discard_listing()


def _open_saved_search(app, ref, changed, load_context):
    if ref.resource == "s3" and len(ref.path) == 2:
        app.s3_widget.set_session(*ref.context, defer_client=True)
        app.s3_widget.set_listing_location(*split_s3_address(ref.path[1]))
    elif ref.resource == "s3" and not changed:
        app.s3_widget.set_session(*ref.context)
    field = app._active_search_field()
    field.setText(ref.path[0])
    field.setFocus()
    needs_listing = (
        ref.resource != "s3"
        and app._displayed_resource_contexts.get(ref.resource) != ref.context
        and ref.resource not in app._loading_tabs
    )
    if changed or needs_listing:
        app.refresh_views(load_context=load_context)
    elif ref.resource == "s3":
        app.s3_widget.ensure_loaded()


def start_bookmark_navigation(app, ref):
    if reason := app._bookmark_unavailable(ref):
        app._bookmark_notice(ref, reason)
        return None
    tab = app._bookmark_tab(ref)
    if tab is None:
        app._bookmark_notice(ref, strings.BOOKMARK_TAB_DISABLED)
        return None
    same_profile = app.get_profile_region()[0] == ref.profile
    changed = app.get_profile_region() != ref.context
    region_index = app.region_combo.findData(ref.region, ROLE) if same_profile else -1
    groups = app._region_cache.get(ref.profile)
    with QSignalBlocker(app.account_combo), QSignalBlocker(app.region_combo), QSignalBlocker(app.tab_widget):
        app.account_combo.setCurrentIndex(app.account_combo.findData(ref.profile, ROLE))
        if region_index >= 0:
            app.region_combo.setCurrentIndex(region_index)
        elif groups is not None:
            app._populate_region_combo(groups, ref.region, retain_missing=True)
        else:
            app._seed_region_combo(ref.region)
        app.tab_widget.setCurrentWidget(tab)
    app._bookmark_destination = ref
    app._refresh_after_regions = False
    app.settings["aws"].setdefault("account_regions", {})[ref.profile] = ref.region
    app.settings["window"]["active_tab"] = ref.resource
    load_context = app._begin_automatic_load(ref.context) if changed else app._load_error_context_for(ref.context)
    if changed:
        _clear_old_context(app)
    if ref.resource in app._pending_distribution:
        app._distribute_columns_evenly(ref.resource)
    app._update_refresh_tooltip()
    app._try_unlock_toolbar()
    try:
        app.save_settings()
    except OSError as error:
        logger.warning("Unable to save bookmark navigation settings: %s", error)
        app._show_non_modal_message(strings.BOOKMARKS, strings.SETTINGS_SAVE_FAILED.format(error=error))

    if ref.is_search:
        _open_saved_search(app, ref, changed, load_context)
        interrupt = None
    else:
        interrupt = _select_bookmarked_resource(app, ref, changed, load_context)
    if groups is None and region_index < 0:
        app.load_regions(load_context=load_context, bookmark_region=ref.region)
    return interrupt


def _select_bookmarked_resource(app, ref, changed, load_context):
    if ref.resource == "s3" and not changed:
        app.s3_widget.discard_listing()
    request = app._begin_resource_request(ref.resource)
    s3_generation = app.s3_widget._list_request_id
    app._set_tab_loading(ref.resource, True)
    pending = True

    def same_listing():
        return ref.resource != "s3" or app.s3_widget._list_request_id == s3_generation

    def current():
        return (
            pending
            and app._current_tab_key() == ref.resource
            and same_listing()
            and app._resource_request_current(ref.resource, request, ref.context)
        )

    def cancel():
        nonlocal pending
        if pending:
            pending = False
            if same_listing():
                app._end_resource_request(ref.resource, request)

    def failed(error):
        cancel()
        app._bookmark_notice(ref, error)
        if changed and bookmark_target_missing(error):
            app.refresh_views(load_context=load_context, preserve=ref.resource)

    def completed(target):
        cancel()
        try:
            _show_resolved_rows(app, target)
        except BookmarkNotFound as error:
            app._bookmark_notice(ref, error)
        else:
            app._clear_load_error(ref.resource, load_context)
            if changed:
                app.refresh_views(load_context=load_context, preserve=ref.resource)

    app._resolve_bookmark(ref, completed, failed, interactive=True, force=False, is_current=current, navigate=True)

    def interrupted():
        refresh_context = pending and changed and app.get_profile_region() == ref.context and not app._is_shutting_down
        cancel()
        if refresh_context:
            app.refresh_views(load_context=load_context)

    return interrupted
