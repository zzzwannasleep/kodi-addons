# -*- coding: utf-8 -*-
"""Entrypoint and router for plugin.video.uhdnow (Kodi 21, reuselanguageinvoker-safe)."""

import os
import re
import shutil
import sys
import urllib.parse

import xbmc
import xbmcgui
import xbmcplugin
import xbmcvfs

from resources.lib import auth
from resources.lib import catalog
from resources.lib import config
from resources.lib import constants
from resources.lib import domains
from resources.lib import playback
from resources.lib import state
from resources.lib.client import UhdClient
from resources.lib.errors import (
    AuthError,
    DomainError,
    ForbiddenError,
    NetworkError,
    RateLimitError,
    UhdError,
)
from resources.lib.i18n import L, addon, log
from resources.lib.smart_view import SmartViewManager
from resources.lib.ux.detail_dialog import MovieDetailDialog, ShowDetailDialog
from resources.lib.ux.models import (
    DetailCast,
    DetailEpisode,
    DetailMedia,
    DetailProvider,
    DetailSeason,
    DetailVersion,
)


def tile_art(name):
    """Return absolute path to a 16:9 home menu tile image."""
    return catalog.addon_path("resources", "media", "menu_%s.jpg" % name)


def _parse_params(query_str):
    if not query_str:
        return {}
    raw = query_str[1:] if query_str.startswith("?") else query_str
    parsed = urllib.parse.parse_qs(raw, keep_blank_values=True)
    return {k: v[0] for k, v in parsed.items() if v}


def _active_mode(params=None):
    if params and params.get("mode") in constants.MODES:
        return params["mode"]
    override = config.get_int("library_mode", 0)
    if override == 1:
        return "normal"
    if override == 2:
        return "anime"
    mode = config.get_mode()
    return mode if mode in constants.MODES else "normal"


def _make_client():
    return UhdClient()


def _notify(msg, icon=xbmcgui.NOTIFICATION_INFO, ms=3500):
    xbmcgui.Dialog().notification("UHDNow", msg, icon, ms)


def _handle_error(exc, handle=None, is_dir=False):
    if isinstance(exc, AuthError):
        state.clear_token()
        _notify(L(30802), xbmcgui.NOTIFICATION_ERROR)
    elif isinstance(exc, ForbiddenError):
        _notify(str(exc) or L(30803), xbmcgui.NOTIFICATION_ERROR)
    elif isinstance(exc, RateLimitError):
        _notify(L(30806), xbmcgui.NOTIFICATION_WARNING)
    elif isinstance(exc, DomainError):
        _notify(str(exc) or L(30804), xbmcgui.NOTIFICATION_ERROR)
    elif isinstance(exc, NetworkError):
        _notify(L(30809, str(exc)), xbmcgui.NOTIFICATION_ERROR)
    else:
        _notify(L(30814, str(exc)), xbmcgui.NOTIFICATION_ERROR)
    log("Route error: %s" % exc, xbmc.LOGERROR)
    if is_dir and handle is not None:
        xbmcplugin.endOfDirectory(handle, succeeded=False)


def _ensure_ready(client):
    """Ensure API base and token exist; returns True if ready."""
    if not config.get_access_domain():
        _notify(L(30801), xbmcgui.NOTIFICATION_WARNING)
        return False
    try:
        return bool(auth.ensure_authenticated(client))
    except AuthError:
        _notify(L(30801), xbmcgui.NOTIFICATION_WARNING)
        return False
    except UhdError as exc:
        _handle_error(exc)
        return False


# ---------------------------------------------------------------------------
# Home & Hall Switching
# ---------------------------------------------------------------------------

def route_home(handle, base_url, params):
    mode = _active_mode(params)
    other_mode = "anime" if mode == "normal" else "normal"
    items = []

    if not config.get_access_domain() or not state.get_token():
        # Guided onboarding menu when not yet configured/authenticated
        li, is_f = catalog.make_action_item(L(30115), tile_art("account"), "top", False)
        items.append((catalog.build_plugin_url(base_url, action="login_code"), li, is_f))

        li, is_f = catalog.make_action_item(L(30130), tile_art("account"), "top", False)
        items.append((catalog.build_plugin_url(base_url, action="login_password"), li, is_f))

        li, is_f = catalog.make_action_item(L(30713), tile_art("account"), "bottom", False)
        items.append((catalog.build_plugin_url(base_url, action="open_settings"), li, is_f))

        catalog.finish_directory(handle, content="files", items=items, view_bucket="home")
        return

    # Fixed top functional hub
    switch_label = L(30017, catalog.hall_label(mode), catalog.hall_label(other_mode))
    li, is_f = catalog.make_action_item(switch_label, tile_art("hall"), "top", False)
    items.append((
        catalog.build_plugin_url(base_url, action="switch_hall", target_mode=other_mode),
        li,
        is_f,
    ))

    top_entries = (
        (L(30004), "continue", {"action": "playback_states"}),
        (L(30005), "hot", {"action": "hot", "mode": mode}),
        (L(30006), "calendar", {"action": "calendar_days", "mode": mode}),
        (L(30007), "movies", {"action": "movies", "mode": mode}),
        (L(30008), "tv", {"action": "tv", "mode": mode}),
        (L(30009), "genres", {"action": "genres", "mode": mode}),
        (L(30010), "search", {"action": "search_hub", "mode": mode}),
        (L(30011), "favorites", {"action": "favorites_hub"}),
    )
    for label, tile_name, q in top_entries:
        li, is_f = catalog.make_action_item(label, tile_art(tile_name), "top", True)
        items.append((catalog.build_plugin_url(base_url, **q), li, is_f))

    # Dynamic collections from server home endpoint
    client = _make_client()
    try:
        home_data = client.get_home(mode=mode)
        collections = []
        if isinstance(home_data, dict):
            collections = home_data.get("items") or home_data.get("collections") or []
        elif isinstance(home_data, list):
            collections = home_data
        for col in collections:
            if not isinstance(col, dict) or not col.get("id"):
                continue
            col_name = col.get("name") or col.get("title") or str(col["id"])
            count = col.get("item_count")
            label = "%s (%d)" % (col_name, int(count)) if count is not None else col_name
            poster = client.image_url(col["poster_url"]) if col.get("poster_url") else catalog.default_icon()
            li = xbmcgui.ListItem(label=label)
            li.setArt({
                "poster": poster,
                "thumb": poster,
                "icon": poster,
                "fanart": catalog.default_fanart(),
            })
            url = catalog.build_plugin_url(
                base_url,
                action="collection_items",
                collection_id=str(col["id"]),
                mode=mode,
                media_type=col.get("media_type") or "",
            )
            items.append((url, li, True))
    except AuthError:
        state.clear_token()
        _notify(L(30802), xbmcgui.NOTIFICATION_ERROR)
    except UhdError as exc:
        log("Home collections fetch failed: %s" % exc, xbmc.LOGWARNING)

    # Bottom account & settings hub
    li, is_f = catalog.make_action_item(L(30012), tile_art("account"), "bottom", True)
    items.append((catalog.build_plugin_url(base_url, action="account_hub"), li, is_f))

    catalog.finish_directory(handle, content="files", items=items, view_bucket="home")


def route_switch_hall(base_url, params):
    current = _active_mode(params)
    target = params.get("target_mode") or ("anime" if current == "normal" else "normal")
    if target not in constants.MODES:
        target = "normal"

    choice = xbmcgui.Dialog().select(
        L(30003),
        [L(30018), L(30019)],
    )
    if choice < 0:
        return
    config.set_mode(target)
    if choice == 1:
        config.set_int("library_mode", 2 if target == "anime" else 1)
    _notify(L(30020, catalog.hall_label(target)))
    target_url = catalog.build_plugin_url(base_url, action="home", mode=target)
    xbmc.executebuiltin("Container.Update(%s,replace)" % target_url)


# ---------------------------------------------------------------------------
# Movies, TV & Collection Listings (Cursor-Paginated)
# ---------------------------------------------------------------------------

def _listing_signature(action_name, mode="", media_type="", collection_id="", genre_id="", person_id="", q="", sort_by="", sort_order=""):
    return "%s|%s|%s|%s|%s|%s|%s|%s|%s" % (
        action_name,
        mode or "",
        media_type or "",
        collection_id or "",
        genre_id or "",
        person_id or "",
        q or "",
        sort_by or "",
        sort_order or "",
    )


def route_load_more(params):
    """Manual fallback or trigger for infinite-scroll sentinel item."""
    target_url = (params.get("target_url") or "").strip()
    if not target_url:
        return
    focus_pos = (params.get("focus_pos") or "").strip()
    home = xbmcgui.Window(10000)
    if focus_pos:
        home.setProperty("uhdnow.pending_focus_pos", focus_pos)
    home.setProperty("uhdnow.pending_focus_path", target_url)
    xbmc.executebuiltin('Container.Update("%s", replace)' % target_url)


def _render_media_listing(handle, base_url, client, action_name, params, fetch_fn, content="videos"):
    mode = _active_mode(params)
    default_sb, default_so = catalog.default_sort_from_settings()
    sort_by = params.get("sort_by") or default_sb
    sort_order = params.get("sort_order") or default_so
    media_type = params.get("type") or params.get("media_type") or ""
    try:
        pages = max(1, min(catalog.INFINITE_SCROLL_MAX_PAGES, int(params.get("pages") or 1)))
    except (TypeError, ValueError):
        pages = 1

    page_size = max(10, min(100, config.get_int("page_size", 40)))
    sig = _listing_signature(
        action_name,
        mode=mode,
        media_type=media_type,
        collection_id=params.get("collection_id") or "",
        genre_id=params.get("genre_id") or "",
        person_id=params.get("person_id") or "",
        q=params.get("q") or "",
        sort_by=sort_by,
        sort_order=sort_order,
    )

    def _fetch_page(cursor):
        resp = fetch_fn(
            mode=mode,
            media_type=media_type or None,
            sort_by=sort_by,
            sort_order=sort_order,
            limit=page_size,
            cursor=cursor,
        )
        return catalog.extract_items_and_cursor(resp)

    try:
        all_media_items, next_cursor, loaded_pages = catalog.fetch_cumulative_pages(
            sig, pages, _fetch_page
        )
    except UhdError as exc:
        _handle_error(exc, handle=handle, is_dir=True)
        return

    dir_items = []

    # Top sort/filter picker
    arrow = "↓" if sort_order == "desc" else "↑"
    sort_label = L(30023, catalog.sort_field_label(sort_by), arrow)
    li, is_f = catalog.make_action_item(sort_label, catalog.default_icon(), "top", False)
    picker_params = {
        "action": "sort_picker",
        "return_action": action_name,
        "mode": mode,
        "sort_by": sort_by,
        "sort_order": sort_order,
    }
    if media_type:
        picker_params["type"] = media_type
    if params.get("collection_id"):
        picker_params["collection_id"] = params["collection_id"]
    if params.get("person_id"):
        picker_params["person_id"] = params["person_id"]
    dir_items.append((catalog.build_plugin_url(base_url, **picker_params), li, is_f))

    for item in all_media_items:
        dir_items.append(catalog.make_media_item(base_url, client, item))

    if next_cursor and all_media_items and loaded_pages < catalog.INFINITE_SCROLL_MAX_PAGES:
        next_params = dict(params)
        next_params.pop("cursor_key", None)
        next_params.pop("page_num", None)
        next_params["action"] = action_name
        next_params["mode"] = mode
        next_params["sort_by"] = sort_by
        next_params["sort_order"] = sort_order
        next_params["pages"] = str(loaded_pages + 1)
        next_url = catalog.build_plugin_url(base_url, **next_params)
        focus_pos = len(dir_items)
        dir_items.append(
            catalog.make_load_more_item(base_url, next_url, focus_pos, next_page_num=loaded_pages + 1)
        )

    catalog.finish_directory(handle, content=content, items=dir_items)


def route_movies(handle, base_url, params):
    client = _make_client()
    if not _ensure_ready(client):
        xbmcplugin.endOfDirectory(handle, succeeded=False)
        return

    def _fetch(mode, media_type, sort_by, sort_order, limit, cursor):
        return client.list_movies(
            mode=mode,
            sort_by=sort_by,
            sort_order=sort_order,
            limit=limit,
            cursor=cursor,
        )

    _render_media_listing(handle, base_url, client, "movies", params, _fetch, content="movies")


def route_tv(handle, base_url, params):
    client = _make_client()
    if not _ensure_ready(client):
        xbmcplugin.endOfDirectory(handle, succeeded=False)
        return

    def _fetch(mode, media_type, sort_by, sort_order, limit, cursor):
        return client.list_tv(
            mode=mode,
            sort_by=sort_by,
            sort_order=sort_order,
            limit=limit,
            cursor=cursor,
        )

    _render_media_listing(handle, base_url, client, "tv", params, _fetch, content="tvshows")


def route_collection_items(handle, base_url, params):
    client = _make_client()
    if not _ensure_ready(client):
        xbmcplugin.endOfDirectory(handle, succeeded=False)
        return
    col_id = params.get("collection_id") or ""
    media_type_hint = params.get("type") or params.get("media_type") or ""

    def _fetch(mode, media_type, sort_by, sort_order, limit, cursor):
        if hasattr(client, "list_collection_items"):
            return client.list_collection_items(
                col_id,
                media_type=media_type,
                sort_by=sort_by,
                sort_order=sort_order,
                limit=limit,
                cursor=cursor,
            )
        if media_type == "tv" or media_type_hint == "tv":
            return client.list_tv(
                mode=mode,
                sort_by=sort_by,
                sort_order=sort_order,
                limit=limit,
                cursor=cursor,
            )
        return client.list_movies(
            mode=mode,
            sort_by=sort_by,
            sort_order=sort_order,
            limit=limit,
            cursor=cursor,
        )

    content = "tvshows" if media_type_hint == "tv" else ("movies" if media_type_hint == "movie" else "videos")
    _render_media_listing(handle, base_url, client, "collection_items", params, _fetch, content=content)


def route_sort_picker(base_url, params):
    return_action = params.get("return_action") or "movies"
    options = []
    choices = []
    for field, sid, default_order in catalog.SORT_FIELDS:
        for order, order_sid in (("desc", 30065), ("asc", 30064)):
            options.append((field, order))
            choices.append("%s (%s)" % (L(sid), L(order_sid)))

    idx = xbmcgui.Dialog().select(L(30066), choices)
    if idx < 0:
        return
    sort_by, sort_order = options[idx]
    new_params = {
        "action": return_action,
        "mode": _active_mode(params),
        "sort_by": sort_by,
        "sort_order": sort_order,
        "pages": "1",
    }
    for key in ("type", "collection_id", "person_id", "person_name"):
        if params.get(key):
            new_params[key] = params[key]
    url = catalog.build_plugin_url(base_url, **new_params)
    xbmc.executebuiltin("Container.Update(%s,replace)" % url)


# ---------------------------------------------------------------------------
# Hot & Trending
# ---------------------------------------------------------------------------

def route_hot(handle, base_url, params):
    client = _make_client()
    if not _ensure_ready(client):
        xbmcplugin.endOfDirectory(handle, succeeded=False)
        return
    mode = _active_mode(params)
    media_type = params.get("type") or ""

    try:
        resp = client.get_hot(mode=mode, media_type=media_type or None, limit=100)
    except UhdError as exc:
        _handle_error(exc, handle=handle, is_dir=True)
        return

    media_items, _ = catalog.extract_items_and_cursor(resp)
    dir_items = []

    # Type filter cycle: all -> movie -> tv -> all
    next_type = {"": "movie", "movie": "tv", "tv": ""}.get(media_type, "")
    cur_type_label = {"": L(30021), "movie": L(30007), "tv": L(30008)}.get(media_type, L(30021))
    li, is_f = catalog.make_action_item(L(30022, cur_type_label), catalog.default_icon(), "top", True)
    dir_items.append((
        catalog.build_plugin_url(base_url, action="hot", mode=mode, type=next_type),
        li,
        is_f,
    ))

    for rank, item in enumerate(media_items, start=1):
        dir_items.append(catalog.make_media_item(base_url, client, item, rank=rank))

    content = "movies" if media_type == "movie" else ("tvshows" if media_type == "tv" else "videos")
    catalog.finish_directory(handle, content=content, items=dir_items)


# ---------------------------------------------------------------------------
# Airing Calendar (Asia/Shanghai UTC+8)
# ---------------------------------------------------------------------------

def route_calendar_days(handle, base_url, params):
    client = _make_client()
    if not _ensure_ready(client):
        xbmcplugin.endOfDirectory(handle, succeeded=False)
        return
    mode = _active_mode(params)
    today_wd = catalog.shanghai_today_weekday()

    counts = {}
    try:
        cal = client.get_calendar(mode=mode)
        if isinstance(cal, dict):
            days_list = cal.get("days") or cal.get("items") or []
            if isinstance(days_list, list):
                for d in days_list:
                    if isinstance(d, dict) and d.get("weekday"):
                        counts[int(d["weekday"])] = int(d.get("total") or 0)
            else:
                for wd in range(1, 8):
                    val = cal.get(str(wd)) or cal.get(wd)
                    if isinstance(val, list):
                        counts[wd] = len(val)
        elif isinstance(cal, list):
            for d in cal:
                if isinstance(d, dict) and d.get("weekday"):
                    counts[int(d["weekday"])] = int(d.get("total") or len(d.get("items") or []))
    except UhdError as exc:
        _handle_error(exc, handle=handle, is_dir=True)
        return

    dir_items = []
    other_mode = "anime" if mode == "normal" else "normal"
    li, is_f = catalog.make_action_item(
        L(30017, catalog.hall_label(mode), catalog.hall_label(other_mode)),
        tile_art("calendar"),
        "top",
        True,
    )
    dir_items.append((
        catalog.build_plugin_url(base_url, action="calendar_days", mode=other_mode),
        li,
        is_f,
    ))

    for wd in range(1, 8):
        day_name = L(catalog.WEEKDAY_STRINGS[wd])
        suffix = " (%d)" % counts[wd] if wd in counts else ""
        if wd == today_wd:
            label = "★ %s [%s]%s" % (day_name, L(30027), suffix)
        else:
            label = "%s%s" % (day_name, suffix)
        li, is_f = catalog.make_action_item(label, tile_art("calendar"), None, True)
        dir_items.append((
            catalog.build_plugin_url(base_url, action="calendar_items", mode=mode, weekday=wd),
            li,
            is_f,
        ))

    catalog.finish_directory(handle, content="files", items=dir_items)


def route_calendar_items(handle, base_url, params):
    client = _make_client()
    if not _ensure_ready(client):
        xbmcplugin.endOfDirectory(handle, succeeded=False)
        return
    mode = _active_mode(params)
    weekday = int(params.get("weekday") or catalog.shanghai_today_weekday())

    try:
        cal = client.get_calendar(mode=mode, weekday=weekday)
    except TypeError:
        try:
            cal = client.get_calendar(mode=mode)
        except UhdError as exc:
            _handle_error(exc, handle=handle, is_dir=True)
            return
    except UhdError as exc:
        _handle_error(exc, handle=handle, is_dir=True)
        return

    items_list = []
    if isinstance(cal, dict):
        items_list = cal.get("items") or cal.get(str(weekday)) or []
    elif isinstance(cal, list):
        items_list = cal

    dir_items = []
    for item in items_list:
        if not isinstance(item, dict):
            continue
        schedule = item.get("schedule") if isinstance(item.get("schedule"), dict) else None
        dir_items.append(catalog.make_media_item(base_url, client, item, schedule=schedule))

    if not dir_items:
        li, is_f = catalog.make_action_item(L(30712), catalog.default_icon(), None, False)
        dir_items.append((base_url, li, is_f))

    catalog.finish_directory(handle, content="tvshows", items=dir_items)


# ---------------------------------------------------------------------------
# Genres (with client-side bounded scan fallback)
# ---------------------------------------------------------------------------

def route_genres(handle, base_url, params):
    client = _make_client()
    if not _ensure_ready(client):
        xbmcplugin.endOfDirectory(handle, succeeded=False)
        return
    mode = _active_mode(params)
    try:
        genres = client.list_genres()
    except UhdError as exc:
        _handle_error(exc, handle=handle, is_dir=True)
        return

    if isinstance(genres, dict):
        genres = genres.get("items") or genres.get("genres") or []

    dir_items = []
    for g in genres:
        if not isinstance(g, dict) or g.get("id") is None:
            continue
        gid = str(g["id"])
        gname = g.get("name") or gid
        li, is_f = catalog.make_action_item(gname, tile_art("genres"), None, True)
        url = catalog.build_plugin_url(
            base_url,
            action="genre_items",
            genre_id=gid,
            genre_name=gname,
            mode=mode,
        )
        dir_items.append((url, li, is_f))

    catalog.finish_directory(handle, content="files", items=dir_items)


def _matches_genre(item, genre_id, genre_name):
    for g in (item.get("genres") or []):
        if isinstance(g, dict):
            if str(g.get("id") or "") == str(genre_id):
                return True
            if genre_name and str(g.get("name") or "").lower() == str(genre_name).lower():
                return True
        elif isinstance(g, str) and genre_name and g.lower() == str(genre_name).lower():
            return True
    return False


def route_genre_items(handle, base_url, params):
    """Client-side bounded pagination scan with cumulative infinite scroll."""
    client = _make_client()
    if not _ensure_ready(client):
        xbmcplugin.endOfDirectory(handle, succeeded=False)
        return
    mode = _active_mode(params)
    genre_id = str(params.get("genre_id") or "")
    genre_name = params.get("genre_name") or ""
    media_type = params.get("type") or "movie"
    try:
        pages = max(1, min(catalog.INFINITE_SCROLL_MAX_PAGES, int(params.get("pages") or 1)))
    except (TypeError, ValueError):
        pages = 1

    target_count = 20
    max_pages = 5
    sig = _listing_signature("genre_items", mode=mode, media_type=media_type, genre_id=genre_id)

    def _fetch_batch(cursor):
        matched = []
        seen_ids = set()
        next_cursor = None
        if cursor is None:
            hot_resp = client.get_hot(mode=mode, limit=100)
            hot_items, _ = catalog.extract_items_and_cursor(hot_resp)
            for item in hot_items:
                if _matches_genre(item, genre_id, genre_name):
                    iid = str(item.get("id") or "")
                    if iid not in seen_ids:
                        seen_ids.add(iid)
                        matched.append(item)

        pages_scanned = 0
        cur = cursor
        while len(matched) < target_count and pages_scanned < max_pages:
            if media_type == "tv":
                resp = client.list_tv(mode=mode, limit=100, cursor=cur)
            else:
                resp = client.list_movies(mode=mode, limit=100, cursor=cur)
            page_items, next_cursor = catalog.extract_items_and_cursor(resp)
            pages_scanned += 1
            for item in page_items:
                if _matches_genre(item, genre_id, genre_name):
                    iid = str(item.get("id") or "")
                    if iid not in seen_ids:
                        seen_ids.add(iid)
                        matched.append(item)
            if not next_cursor or not page_items:
                next_cursor = None
                break
            cur = next_cursor
        return matched, next_cursor

    try:
        all_matched, next_cursor, loaded_pages = catalog.fetch_cumulative_pages(
            sig, pages, _fetch_batch
        )
    except UhdError as exc:
        _handle_error(exc, handle=handle, is_dir=True)
        return

    dir_items = []
    other_type = "tv" if media_type == "movie" else "movie"
    cur_label = L(30008) if media_type == "tv" else L(30007)
    li, is_f = catalog.make_action_item(L(30022, cur_label), catalog.default_icon(), "top", True)
    dir_items.append((
        catalog.build_plugin_url(
            base_url,
            action="genre_items",
            genre_id=genre_id,
            genre_name=genre_name,
            mode=mode,
            type=other_type,
        ),
        li,
        is_f,
    ))

    for item in all_matched:
        dir_items.append(catalog.make_media_item(base_url, client, item))

    if next_cursor and loaded_pages < catalog.INFINITE_SCROLL_MAX_PAGES:
        next_url = catalog.build_plugin_url(
            base_url,
            action="genre_items",
            genre_id=genre_id,
            genre_name=genre_name,
            mode=mode,
            type=media_type,
            pages=str(loaded_pages + 1),
        )
        focus_pos = len(dir_items)
        dir_items.append(
            catalog.make_load_more_item(base_url, next_url, focus_pos, next_page_num=loaded_pages + 1)
        )

    catalog.finish_directory(handle, content="videos", items=dir_items)


# ---------------------------------------------------------------------------
# Credits & Person Works
# ---------------------------------------------------------------------------

def route_credits(handle, base_url, params):
    client = _make_client()
    if not _ensure_ready(client):
        xbmcplugin.endOfDirectory(handle, succeeded=False)
        return
    media_id = params.get("media_id") or ""
    role = params.get("role") or ""
    try:
        pages = max(1, min(catalog.INFINITE_SCROLL_MAX_PAGES, int(params.get("pages") or 1)))
    except (TypeError, ValueError):
        pages = 1

    sig = _listing_signature("credits", media_type=role, collection_id=media_id)

    def _fetch_page(cursor):
        try:
            resp = client.get_credits(media_id, role=role or None, limit=50, cursor=cursor)
        except TypeError:
            resp = client.get_credits(media_id)
        return catalog.extract_items_and_cursor(resp)

    try:
        # Do NOT deduplicate by person_id: directors who also act appear twice with distinct roles
        credit_items, next_cursor, loaded_pages = catalog.fetch_cumulative_pages(
            sig, pages, _fetch_page, dedup=False
        )
    except UhdError as exc:
        _handle_error(exc, handle=handle, is_dir=True)
        return

    dir_items = []

    next_role = {"": "director", "director": "actor", "actor": ""}.get(role, "")
    role_label = {"": L(30053), "director": L(30054), "actor": L(30055)}.get(role, L(30053))
    li, is_f = catalog.make_action_item(L(30022, role_label), catalog.default_icon(), "top", True)
    dir_items.append((
        catalog.build_plugin_url(base_url, action="credits", media_id=media_id, role=next_role),
        li,
        is_f,
    ))

    for c in credit_items:
        if not isinstance(c, dict):
            continue
        if role and c.get("role") and c.get("role") != role:
            continue
        dir_items.append(catalog.make_person_item(base_url, client, c))

    if next_cursor and credit_items and loaded_pages < catalog.INFINITE_SCROLL_MAX_PAGES:
        next_url = catalog.build_plugin_url(
            base_url,
            action="credits",
            media_id=media_id,
            role=role,
            pages=str(loaded_pages + 1),
        )
        focus_pos = len(dir_items)
        dir_items.append(
            catalog.make_load_more_item(base_url, next_url, focus_pos, next_page_num=loaded_pages + 1)
        )

    catalog.finish_directory(handle, content="files", items=dir_items, view_bucket="people")


def route_person_works(handle, base_url, params):
    client = _make_client()
    if not _ensure_ready(client):
        xbmcplugin.endOfDirectory(handle, succeeded=False)
        return
    person_id = params.get("person_id") or ""
    try:
        pages = max(1, min(catalog.INFINITE_SCROLL_MAX_PAGES, int(params.get("pages") or 1)))
    except (TypeError, ValueError):
        pages = 1

    try:
        person = client.get_person(person_id)
    except UhdError as exc:
        _handle_error(exc, handle=handle, is_dir=True)
        return

    dir_items = []
    if isinstance(person, dict):
        is_fav = bool(person.get("favorite"))
        fav_label = L(30058) if is_fav else L(30057)
        li, is_f = catalog.make_action_item(fav_label, catalog.default_icon(), "top", False)
        dir_items.append((
            catalog.build_plugin_url(
                base_url,
                action="toggle_favorite",
                item_type="person",
                item_id=person_id,
                target="0" if is_fav else "1",
            ),
            li,
            is_f,
        ))

    works = []
    next_cursor = None
    loaded_pages = 1
    if hasattr(client, "get_person_works"):
        sig = _listing_signature("person_works", person_id=person_id)

        def _fetch_page(cursor):
            resp = client.get_person_works(person_id, limit=40, cursor=cursor)
            return catalog.extract_items_and_cursor(resp)

        try:
            works, next_cursor, loaded_pages = catalog.fetch_cumulative_pages(
                sig, pages, _fetch_page
            )
        except UhdError as exc:
            log("get_person_works failed: %s" % exc, xbmc.LOGWARNING)
    elif isinstance(person, dict) and isinstance(person.get("works"), list):
        works = person["works"]

    for item in works:
        if isinstance(item, dict):
            dir_items.append(catalog.make_media_item(base_url, client, item))

    if next_cursor and works and loaded_pages < catalog.INFINITE_SCROLL_MAX_PAGES:
        next_url = catalog.build_plugin_url(
            base_url,
            action="person_works",
            person_id=person_id,
            pages=str(loaded_pages + 1),
        )
        focus_pos = len(dir_items)
        dir_items.append(
            catalog.make_load_more_item(base_url, next_url, focus_pos, next_page_num=loaded_pages + 1)
        )

    catalog.finish_directory(handle, content="videos", items=dir_items)


# ---------------------------------------------------------------------------
# Search Hub -> Search Prompt (RunPlugin) -> Search Results (Idempotent Dir)
# ---------------------------------------------------------------------------

def route_search_hub(handle, base_url, params):
    mode = _active_mode(params)
    dir_items = []

    li, is_f = catalog.make_action_item(L(30040), tile_art("search"), "top", False)
    dir_items.append((
        catalog.build_plugin_url(base_url, action="search_prompt", mode=mode, search_kind="keyword"),
        li,
        is_f,
    ))

    li, is_f = catalog.make_action_item(L(30041), tile_art("search"), "top", False)
    dir_items.append((
        catalog.build_plugin_url(base_url, action="search_prompt", mode=mode, search_kind="tmdb"),
        li,
        is_f,
    ))

    history = state.get_search_history() or []
    for entry in history:
        if isinstance(entry, dict):
            q_val = str(entry.get("query") or "")
            kind = entry.get("kind") or "keyword"
            e_mode = entry.get("mode") or mode
        else:
            q_val = str(entry)
            kind = "keyword"
            e_mode = mode
        if not q_val:
            continue
        label = ("TMDB: %s" % q_val) if kind == "tmdb" else q_val
        li, is_f = catalog.make_action_item(label, tile_art("search"), None, True)
        li.addContextMenuItems([
            (
                L(30042),
                "RunPlugin(%s)" % catalog.build_plugin_url(base_url, action="search_history_delete", clear_all="1"),
            ),
        ])
        if kind == "tmdb":
            url = catalog.build_plugin_url(base_url, action="search_results", tmdb_id=q_val, mode=e_mode)
        else:
            url = catalog.build_plugin_url(base_url, action="search_results", q=q_val, mode=e_mode)
        dir_items.append((url, li, is_f))

    if history:
        li, is_f = catalog.make_action_item(L(30042), catalog.default_icon(), "bottom", False)
        dir_items.append((
            catalog.build_plugin_url(base_url, action="search_history_delete", clear_all="1"),
            li,
            is_f,
        ))

    catalog.finish_directory(handle, content="files", items=dir_items, view_bucket="search")


def route_search_prompt(base_url, params):
    mode = _active_mode(params)
    kind = params.get("search_kind") or "keyword"
    if kind == "tmdb":
        raw = xbmcgui.Dialog().input(L(30044), type=xbmcgui.INPUT_NUMERIC)
        raw = (raw or "").strip()
        if not raw:
            return
        if not raw.isdigit() or not (1 <= int(raw) <= 2147483647):
            _notify(L(30045), xbmcgui.NOTIFICATION_WARNING)
            return
        state.add_search_history("tmdb:%s" % raw)
        url = catalog.build_plugin_url(base_url, action="search_results", tmdb_id=raw, mode=mode)
    else:
        raw = xbmcgui.Dialog().input(L(30043), type=xbmcgui.INPUT_ALPHANUM)
        raw = (raw or "").strip()
        if not raw:
            return
        state.add_search_history(raw)
        url = catalog.build_plugin_url(base_url, action="search_results", q=raw, mode=mode)
    xbmc.executebuiltin("Container.Update(%s)" % url)


def route_search_results(handle, base_url, params):
    client = _make_client()
    if not _ensure_ready(client):
        xbmcplugin.endOfDirectory(handle, succeeded=False)
        return
    mode = _active_mode(params)
    q = (params.get("q") or "").strip()
    tmdb_id = (params.get("tmdb_id") or "").strip()
    media_type = params.get("type") or ""

    if q.startswith("tmdb:") and q[5:].isdigit():
        tmdb_id = q[5:]
        q = ""

    try:
        if tmdb_id:
            resp = client.search(q=None, tmdb_id=int(tmdb_id), mode=mode, media_type=media_type or None)
        else:
            resp = client.search(q=q, mode=mode, media_type=media_type or None, limit=100)
    except UhdError as exc:
        _handle_error(exc, handle=handle, is_dir=True)
        return

    media_items, _ = catalog.extract_items_and_cursor(resp)
    truncated = bool(isinstance(resp, dict) and resp.get("truncated"))
    dir_items = []

    if truncated:
        li, is_f = catalog.make_action_item(L(30046), catalog.default_icon(), "top", False)
        dir_items.append((base_url, li, is_f))

    if not media_items:
        li, is_f = catalog.make_action_item(L(30047, q or tmdb_id), catalog.default_icon(), "top", False)
        dir_items.append((
            catalog.build_plugin_url(base_url, action="search_prompt", mode=mode, search_kind="keyword"),
            li,
            is_f,
        ))
    else:
        for item in media_items:
            dir_items.append(catalog.make_media_item(base_url, client, item))

    catalog.finish_directory(handle, content="videos", items=dir_items, view_bucket="search")


def route_search_history_delete():
    state.clear_search_history()
    xbmc.executebuiltin("Container.Refresh")


# ---------------------------------------------------------------------------
# Favourites & Continue Watching
# ---------------------------------------------------------------------------

def route_favorites_hub(handle, base_url):
    dir_items = []
    for fav_type, sid in (("movie", 30048), ("tv", 30049), ("person", 30050)):
        li, is_f = catalog.make_action_item(L(sid), tile_art("favorites"), None, True)
        dir_items.append((
            catalog.build_plugin_url(base_url, action="favorites_list", type=fav_type),
            li,
            is_f,
        ))
    catalog.finish_directory(handle, content="files", items=dir_items)


def route_favorites_list(handle, base_url, params):
    client = _make_client()
    if not _ensure_ready(client):
        xbmcplugin.endOfDirectory(handle, succeeded=False)
        return
    fav_type = params.get("type") or "movie"
    try:
        pages = max(1, min(catalog.INFINITE_SCROLL_MAX_PAGES, int(params.get("pages") or 1)))
    except (TypeError, ValueError):
        pages = 1
    page_size = max(10, min(100, config.get_int("page_size", 40)))
    sig = _listing_signature("favorites_list", media_type=fav_type)

    def _fetch_page(cursor):
        try:
            resp = client.list_favorites(item_type=fav_type, limit=page_size, cursor=cursor)
        except TypeError:
            resp = client.list_favorites(fav_type)
        return catalog.extract_items_and_cursor(resp)

    try:
        fav_items, next_cursor, loaded_pages = catalog.fetch_cumulative_pages(
            sig, pages, _fetch_page
        )
    except UhdError as exc:
        _handle_error(exc, handle=handle, is_dir=True)
        return

    dir_items = []
    for item in fav_items:
        if not isinstance(item, dict):
            continue
        if fav_type == "person":
            dir_items.append(catalog.make_person_item(base_url, client, item))
        else:
            dir_items.append(catalog.make_media_item(base_url, client, item))

    if next_cursor and fav_items and loaded_pages < catalog.INFINITE_SCROLL_MAX_PAGES:
        next_url = catalog.build_plugin_url(
            base_url,
            action="favorites_list",
            type=fav_type,
            pages=str(loaded_pages + 1),
        )
        focus_pos = len(dir_items)
        dir_items.append(
            catalog.make_load_more_item(base_url, next_url, focus_pos, next_page_num=loaded_pages + 1)
        )

    content = "movies" if fav_type == "movie" else ("tvshows" if fav_type == "tv" else "files")
    bucket = "people" if fav_type == "person" else content
    catalog.finish_directory(handle, content=content, items=dir_items, view_bucket=bucket)


def route_playback_states(handle, base_url, params):
    client = _make_client()
    if not _ensure_ready(client):
        xbmcplugin.endOfDirectory(handle, succeeded=False)
        return
    section = params.get("section") or "all"

    try:
        resp = client.list_continue_watching(limit=40)
    except TypeError:
        try:
            resp = client.list_continue_watching()
        except UhdError as exc:
            _handle_error(exc, handle=handle, is_dir=True)
            return
    except UhdError as exc:
        _handle_error(exc, handle=handle, is_dir=True)
        return

    resume_items = []
    next_up_items = []
    if isinstance(resp, dict):
        resume_items = resp.get("resume") or []
        next_up_items = resp.get("next_up") or []
    elif isinstance(resp, list):
        resume_items = resp

    dir_items = []
    next_sec = {"all": "resume", "resume": "next_up", "next_up": "all"}.get(section, "all")
    sec_label = {"all": L(30021), "resume": L(30024), "next_up": L(30025)}.get(section, L(30021))
    li, is_f = catalog.make_action_item(L(30022, sec_label), tile_art("continue"), "top", True)
    dir_items.append((
        catalog.build_plugin_url(base_url, action="playback_states", section=next_sec),
        li,
        is_f,
    ))

    if section in ("all", "resume"):
        for item in resume_items:
            if isinstance(item, dict):
                dir_items.append(catalog.make_playback_state_item(base_url, client, item, is_next_up=False))
    if section in ("all", "next_up"):
        for item in next_up_items:
            if isinstance(item, dict):
                dir_items.append(catalog.make_playback_state_item(base_url, client, item, is_next_up=True))

    catalog.finish_directory(handle, content="episodes", items=dir_items)


# ---------------------------------------------------------------------------
# TV Seasons & Season Episodes (strictly using SeasonCard.id ULID)
# ---------------------------------------------------------------------------

def route_tv_seasons(handle, base_url, params):
    client = _make_client()
    if not _ensure_ready(client):
        xbmcplugin.endOfDirectory(handle, succeeded=False)
        return
    tv_id = params.get("tv_id") or ""
    if not tv_id:
        xbmcplugin.endOfDirectory(handle, succeeded=False)
        return

    try:
        tv_detail = client.get_tv_detail(tv_id) or {}
        seasons_resp = client.get_tv_seasons(tv_id)
    except UhdError as exc:
        _handle_error(exc, handle=handle, is_dir=True)
        return

    seasons, _ = catalog.extract_items_and_cursor(seasons_resp)
    dir_items = []

    # Optional resume / next_up shortcut at top of season list
    if hasattr(client, "get_tv_playback_state"):
        try:
            pb_state = client.get_tv_playback_state(tv_id) or {}
            res_ep = pb_state.get("resume")
            nxt_ep = pb_state.get("next_up")
            if isinstance(res_ep, dict) and res_ep.get("episode_id"):
                ep_code = "S%02dE%02d" % (
                    int(res_ep.get("season_number") or 0),
                    int(res_ep.get("episode_number") or 0),
                )
                label = L(30062, ep_code, int(res_ep.get("progress_pct") or 0))
                li, _ = catalog.make_action_item(label, catalog.default_icon(), "top", False)
                li.setProperty("IsPlayable", "true")
                url = catalog.build_plugin_url(
                    base_url,
                    action="play",
                    item_type="episode",
                    item_id=str(res_ep["episode_id"]),
                    media_id=tv_id,
                    resume_ms=int(res_ep.get("position_ms") or 0),
                )
                dir_items.append((url, li, False))
            elif isinstance(nxt_ep, dict) and nxt_ep.get("episode_id"):
                ep_code = "S%02dE%02d" % (
                    int(nxt_ep.get("season_number") or 0),
                    int(nxt_ep.get("episode_number") or 0),
                )
                label = L(30063, ep_code)
                li, _ = catalog.make_action_item(label, catalog.default_icon(), "top", False)
                li.setProperty("IsPlayable", "true")
                url = catalog.build_plugin_url(
                    base_url,
                    action="play",
                    item_type="episode",
                    item_id=str(nxt_ep["episode_id"]),
                    media_id=tv_id,
                )
                dir_items.append((url, li, False))
        except UhdError as exc:
            log("TV playback state skipped: %s" % exc, xbmc.LOGWARNING)

    for season in seasons:
        if isinstance(season, dict) and season.get("id"):
            dir_items.append(catalog.make_season_item(base_url, client, tv_id, season, tv_detail))

    catalog.finish_directory(handle, content="seasons", items=dir_items)


def route_season_episodes(handle, base_url, params):
    client = _make_client()
    if not _ensure_ready(client):
        xbmcplugin.endOfDirectory(handle, succeeded=False)
        return
    tv_id = params.get("tv_id") or ""
    season_id = params.get("season_id") or ""
    season_number = int(params.get("season_number") or 0)
    try:
        pages = max(1, min(catalog.INFINITE_SCROLL_MAX_PAGES, int(params.get("pages") or params.get("page") or 1)))
    except (TypeError, ValueError):
        pages = 1
    page_size = max(10, min(100, int(params.get("page_size") or 50)))

    if not tv_id or not season_id:
        xbmcplugin.endOfDirectory(handle, succeeded=False)
        return

    sig = _listing_signature("season_episodes", collection_id="%s:%s" % (tv_id, season_id))

    def _fetch_page(cursor):
        pg = int(cursor) if cursor else 1
        ep_resp = client.get_season_episodes(tv_id, season_id, page=pg, page_size=page_size)
        eps, _ = catalog.extract_items_and_cursor(ep_resp)
        total = int(ep_resp.get("total") or 0) if isinstance(ep_resp, dict) else len(eps)
        next_cur = str(pg + 1) if (eps and ((pg - 1) * page_size + len(eps) < total)) else None
        return eps, next_cur

    try:
        tv_detail = client.get_tv_detail(tv_id) or {}
        episodes, next_cursor, loaded_pages = catalog.fetch_cumulative_pages(
            sig, pages, _fetch_page
        )
    except UhdError as exc:
        _handle_error(exc, handle=handle, is_dir=True)
        return

    dir_items = []
    for ep in episodes:
        if isinstance(ep, dict):
            dir_items.append(
                catalog.make_episode_item(base_url, client, tv_id, season_number, ep, tv_detail)
            )

    if next_cursor and episodes and loaded_pages < catalog.INFINITE_SCROLL_MAX_PAGES:
        next_url = catalog.build_plugin_url(
            base_url,
            action="season_episodes",
            tv_id=tv_id,
            season_id=season_id,
            season_number=season_number,
            pages=str(loaded_pages + 1),
            page_size=page_size,
        )
        focus_pos = len(dir_items)
        dir_items.append(
            catalog.make_load_more_item(base_url, next_url, focus_pos, next_page_num=loaded_pages + 1)
        )

    catalog.finish_directory(handle, content="episodes", items=dir_items)


# ---------------------------------------------------------------------------
# Unified Cinema Detail Pages (WindowXMLDialog + UhdDetailAdapter)
# ---------------------------------------------------------------------------

class UhdDetailAdapter(DetailProvider):
    """Adapts UhdClient REST responses to DetailProvider for Movie/Show dialogs."""

    def __init__(self, client):
        self.client = client
        self._media_types = {}

    def _img(self, rel_path, fallback=""):
        if not rel_path or not isinstance(rel_path, str):
            return fallback
        return self.client.image_url(rel_path.strip()) or fallback

    def _parse_rating(self, raw_rating):
        try:
            val = float(raw_rating or 0)
        except (TypeError, ValueError):
            return 0.0
        if val > 10.0:
            val = val / 10.0
        return val

    def _load_cast(self, media_id):
        cast_list = []
        try:
            resp = self.client.get_credits(media_id, limit=20)
            items, _ = catalog.extract_items_and_cursor(resp)
            for c in items:
                if not isinstance(c, dict):
                    continue
                pid = str(c.get("person_id") or c.get("id") or "")
                name = str(c.get("name") or pid)
                if not name:
                    continue
                role = str(c.get("character") or "")
                ptype = str(c.get("role") or "Actor")
                cast_list.append(
                    DetailCast(
                        person_id=pid,
                        name=name,
                        role=role,
                        thumb=self._img(c.get("image_url"), catalog.default_icon()),
                        person_type=ptype,
                    )
                )
        except UhdError as exc:
            log("UhdDetailAdapter cast skipped: %s" % exc, xbmc.LOGWARNING)
        return cast_list

    def load_versions(self, target_id, media_type):
        try:
            if media_type == "episode":
                assets = self.client.get_episode_assets(target_id) or {}
            else:
                assets = self.client.get_movie_assets(target_id) or {}
        except UhdError as exc:
            log("UhdDetailAdapter load_versions error: %s" % exc, xbmc.LOGWARNING)
            return []

        videos = assets.get("videos") or []
        ordered = playback._sort_versions_for_display(videos)
        result = []
        for v in ordered:
            if not isinstance(v, dict):
                continue
            aid = str(v.get("asset_id") or "")
            if not aid:
                continue
            line1, line2 = playback.format_version_lines(v)
            badges = [
                b for b in (
                    playback.format_resolution(v),
                    playback.format_hdr(v),
                    playback.format_video_codec(v),
                    playback.format_audio(v),
                )
                if b
            ]
            result.append(
                DetailVersion(
                    version_id=aid,
                    label=line1,
                    sublabel=line2,
                    badges=badges,
                    bitrate=int(v.get("bit_rate") or 0),
                    size_bytes=int(v.get("file_size") or 0),
                    raw=v,
                )
            )
        return result

    def load_seasons(self, series_id):
        seasons_list = []
        try:
            resp = self.client.get_tv_seasons(series_id)
            raw_seasons, _ = catalog.extract_items_and_cursor(resp)
        except UhdError as exc:
            log("UhdDetailAdapter seasons error: %s" % exc, xbmc.LOGWARNING)
            return []

        for s in raw_seasons:
            if not isinstance(s, dict) or not s.get("id"):
                continue
            s_num = int(s.get("season_number") or 0)
            default_title = L(30037) if s_num == 0 else L(30038, s_num)
            seasons_list.append(
                DetailSeason(
                    season_id=str(s["id"]),
                    season_number=s_num,
                    title=str(s.get("title") or default_title),
                    episode_count=int(s.get("total_episodes") or 0),
                    poster=self._img(s.get("poster_url"), ""),
                )
            )
        return seasons_list

    def load_episodes(self, series_id, season_id):
        eps = []
        try:
            resp = self.client.get_season_episodes(series_id, season_id, page=1, page_size=100)
            raw_eps, _ = catalog.extract_items_and_cursor(resp)
        except UhdError as exc:
            log("UhdDetailAdapter episodes error: %s" % exc, xbmc.LOGWARNING)
            return []

        for ep in raw_eps:
            if not isinstance(ep, dict) or not ep.get("id"):
                continue
            ep_num = int(ep.get("episode_number") or 0)
            s_num = int(ep.get("season_number") or 0)
            user_state = ep.get("user_state") or {}
            pos_ms = int(user_state.get("position_ms") or 0)
            eps.append(
                DetailEpisode(
                    episode_id=str(ep["id"]),
                    title=str(ep.get("title") or L(30039, ep_num)),
                    season_number=s_num,
                    episode_number=ep_num,
                    overview=str(ep.get("description") or ep.get("overview") or ""),
                    thumb=self._img(ep.get("thumb_url"), ""),
                    runtime_sec=int(ep.get("duration") or 0),
                    resume_sec=int(pos_ms // 1000) if pos_ms > 0 else 0,
                    is_watched=bool(user_state.get("played")),
                    rating=self._parse_rating(ep.get("rating")),
                    aired=str(ep.get("air_date") or "")[:10],
                    raw=ep,
                )
            )
        return eps

    def load_detail(self, item_id, media_type):
        api_type = "tv" if media_type == "tvshow" else "movie"
        self._media_types[str(item_id)] = api_type

        if api_type == "tv":
            data = self.client.get_tv_detail(item_id) or {}
        else:
            data = self.client.get_movie_detail(item_id) or {}

        user_state = data.get("user_state") or {}
        pos_ms = int(user_state.get("position_ms") or 0)
        genres_raw = data.get("genres") or []
        genres = [
            str(g["name"]) for g in genres_raw
            if isinstance(g, dict) and g.get("name")
        ]

        versions = []
        badges = []
        seasons = []
        next_ep = None

        if api_type == "movie":
            versions = self.load_versions(item_id, "movie")
            if versions and versions[0].badges:
                badges = list(versions[0].badges)
        else:
            seasons = self.load_seasons(item_id)
            if hasattr(self.client, "get_tv_playback_state"):
                try:
                    pb = self.client.get_tv_playback_state(item_id) or {}
                    cand = pb.get("resume") or pb.get("next_up")
                    if isinstance(cand, dict) and cand.get("episode_id"):
                        cand_pos_ms = int(cand.get("position_ms") or 0)
                        next_ep = DetailEpisode(
                            episode_id=str(cand["episode_id"]),
                            title=str(cand.get("title") or ""),
                            season_number=int(cand.get("season_number") or 0),
                            episode_number=int(cand.get("episode_number") or 0),
                            runtime_sec=int(cand.get("duration") or 0),
                            resume_sec=int(cand_pos_ms // 1000) if cand_pos_ms > 0 else 0,
                        )
                except UhdError as exc:
                    log("UhdDetailAdapter tv playback state skipped: %s" % exc, xbmc.LOGWARNING)

        cast = self._load_cast(item_id)
        year = str(data.get("release_year") or "")
        if not year and isinstance(data.get("release_date"), str) and len(data["release_date"]) >= 4:
            year = data["release_date"][:4]

        return DetailMedia(
            item_id=str(item_id),
            media_type="tvshow" if api_type == "tv" else "movie",
            title=str(data.get("title") or item_id),
            original_title=str(data.get("origin_title") or ""),
            year=year,
            rating=self._parse_rating(data.get("rating")),
            overview=str(data.get("description") or data.get("overview") or ""),
            tagline=str(data.get("tagline") or ""),
            poster=self._img(data.get("poster_url"), catalog.default_icon()),
            fanart=self._img(data.get("fanart_url"), catalog.default_fanart()),
            clearlogo=self._img(data.get("logo_url"), ""),
            runtime_sec=int(data.get("duration") or 0),
            resume_sec=int(pos_ms // 1000) if pos_ms > 0 else 0,
            is_favorite=bool(user_state.get("favorite")),
            is_watched=bool(user_state.get("played")),
            genres=genres,
            badges=badges,
            versions=versions,
            cast=cast,
            seasons=seasons,
            next_episode=next_ep,
            raw=data,
        )

    def toggle_favorite(self, item_id, current):
        api_type = self._media_types.get(str(item_id), "movie")
        try:
            if current:
                self.client.remove_favorite(api_type, item_id)
                _notify(L(30709))
                return False
            self.client.add_favorite(api_type, item_id)
            _notify(L(30708))
            return True
        except UhdError as exc:
            _handle_error(exc)
            return current

    def toggle_watched(self, item_id, current):
        api_type = self._media_types.get(str(item_id), "movie")
        try:
            if current:
                self.client.unmark_played(api_type, item_id)
                _notify(L(30711))
                return False
            self.client.mark_played(api_type, item_id)
            _notify(L(30710))
            return True
        except UhdError as exc:
            _handle_error(exc)
            return current


def _handle_detail_result(base_url, client, res):
    act = (res or {}).get("action")
    if act == "play":
        playback.play_direct(
            client=client,
            item_type=str(res.get("item_type") or "movie"),
            item_id=str(res.get("item_id") or ""),
            media_id=str(res.get("media_id") or res.get("item_id") or ""),
            asset_id=str(res.get("asset_id") or ""),
            ask=bool(res.get("force_pick")),
            title=str(res.get("title") or ""),
            resume_ms=int(res.get("resume_ms") or 0),
            series_id=str(res.get("series_id") or res.get("media_id") or ""),
        )
    elif act == "person":
        url = catalog.build_plugin_url(
            base_url,
            action="person_works",
            person_id=str(res.get("person_id") or ""),
            person_name=str(res.get("person_name") or ""),
        )
        xbmc.executebuiltin("Container.Update(%s)" % url)
    elif act == "movie_detail":
        route_movie_detail(base_url, {"item_id": str(res.get("item_id") or "")})
    elif act == "show_detail":
        route_show_detail(base_url, {"item_id": str(res.get("item_id") or "")})


def route_movie_detail(base_url, params):
    client = _make_client()
    if not _ensure_ready(client):
        return
    item_id = params.get("item_id") or params.get("id") or ""
    if not item_id:
        return
    provider = UhdDetailAdapter(client)
    dlg = MovieDetailDialog(
        "UhdMovieDetail.xml",
        catalog.addon_path(),
        "Default",
        "1080i",
        provider=provider,
        item_id=item_id,
    )
    dlg.doModal()
    res = dlg.result
    del dlg
    if res:
        _handle_detail_result(base_url, client, res)


def route_show_detail(base_url, params):
    client = _make_client()
    if not _ensure_ready(client):
        return
    item_id = params.get("item_id") or params.get("tv_id") or params.get("id") or ""
    season_id = params.get("season_id") or ""
    if not item_id:
        return
    provider = UhdDetailAdapter(client)
    dlg = ShowDetailDialog(
        "UhdShowDetail.xml",
        catalog.addon_path(),
        "Default",
        "1080i",
        provider=provider,
        item_id=item_id,
        season_id=season_id,
    )
    dlg.doModal()
    res = dlg.result
    del dlg
    if res:
        _handle_detail_result(base_url, client, res)


# ---------------------------------------------------------------------------
# State Mutations (Favourite / Played)
# ---------------------------------------------------------------------------

def route_toggle_favorite(params):
    client = _make_client()
    if not _ensure_ready(client):
        return
    item_type = params.get("item_type") or ""
    item_id = params.get("item_id") or ""
    target = params.get("target") == "1"
    if not item_type or not item_id:
        return
    try:
        if target:
            client.add_favorite(item_type, item_id)
            _notify(L(30708))
        else:
            client.remove_favorite(item_type, item_id)
            _notify(L(30709))
        xbmc.executebuiltin("Container.Refresh")
    except UhdError as exc:
        _handle_error(exc)


def route_toggle_played(params):
    client = _make_client()
    if not _ensure_ready(client):
        return
    item_type = params.get("item_type") or ""
    item_id = params.get("item_id") or ""
    target = params.get("target") == "1"
    if not item_type or not item_id:
        return
    try:
        if target:
            client.mark_played(item_type, item_id)
            _notify(L(30710))
        else:
            client.unmark_played(item_type, item_id)
            _notify(L(30711))
        xbmc.executebuiltin("Container.Refresh")
    except UhdError as exc:
        _handle_error(exc)


# ---------------------------------------------------------------------------
# Account, Auth, Delivery Lines & 5-Step Speed Test
# ---------------------------------------------------------------------------

def route_account_hub(handle, base_url):
    dir_items = []
    entries = (
        (L(30123), "account_info"),
        (L(30214), "select_domain"),
        (L(30218), "speed_test"),
        (L(30121), "test_connection"),
        (L(30115), "login_code"),
        (L(30130), "login_password"),
        (L(30125), "logout"),
        (L(30618), "clear_cache"),
        (L(30713), "open_settings"),
    )
    for label, act in entries:
        li, is_f = catalog.make_action_item(label, tile_art("account"), None, False)
        dir_items.append((catalog.build_plugin_url(base_url, action=act), li, is_f))
    catalog.finish_directory(handle, content="files", items=dir_items)


def route_account_info():
    client = _make_client()
    if not _ensure_ready(client):
        return
    lines = []
    try:
        me = client.get_me() or {}
        if isinstance(me, dict):
            uname = me.get("username") or me.get("email") or me.get("id") or "-"
            lines.append(L(30136, uname))
    except UhdError as exc:
        _handle_error(exc)
        return

    try:
        sub = client.get_subscription() or {}
        if isinstance(sub, dict):
            plan = sub.get("plan_name") or sub.get("name") or sub.get("status") or "-"
            expires = sub.get("expires_at") or sub.get("end_at") or "-"
            lines.append(L(30137, plan))
            lines.append(L(30138, expires))
    except UhdError as exc:
        log("get_subscription failed: %s" % exc, xbmc.LOGWARNING)

    try:
        traffic = client.get_traffic() or {}
        if isinstance(traffic, dict):
            used = catalog.format_bytes(traffic.get("used_bytes") or traffic.get("used") or 0)
            total = catalog.format_bytes(traffic.get("total_bytes") or traffic.get("limit_bytes") or 0)
            rem = catalog.format_bytes(traffic.get("remaining_bytes") or traffic.get("remaining") or 0)
            lines.append(L(30139, used, total))
            lines.append(L(30140, rem))
    except UhdError as exc:
        log("get_traffic failed: %s" % exc, xbmc.LOGWARNING)

    line_name = config.get_str("domain_name") or config.get_delivery_domain_id() or "-"
    lines.append(L(30141, line_name))
    xbmcgui.Dialog().textviewer(L(30123), "\n".join(lines))


def route_test_connection():
    client = _make_client()
    if not _ensure_ready(client):
        return
    try:
        me = auth.refresh_me(client) or client.get_me()
        uname = (me or {}).get("username") or (me or {}).get("id") or "OK"
        _notify("%s (%s)" % (L(30134), uname))
    except UhdError as exc:
        _handle_error(exc)


def _bootstrap_delivery_line(client):
    """Best-effort fetch and auto-select default delivery line right after login."""
    try:
        lines = domains.list_delivery_domains(client) or []
        if lines and not config.get_delivery_domain_id():
            first = lines[0]
            did = str(first.get("id") or "")
            dname = str(first.get("name") or did)
            if did:
                config.set_str("domain_id", did)
                config.set_str("delivery_domain_id", did)
                config.set_str("domain_name", dname)
                domains._persist_selected_domain(first)
    except Exception as exc:
        log("Auto-select delivery line skipped: %s" % exc, xbmc.LOGDEBUG)


def route_login_code(base_url):
    raw = xbmcgui.Dialog().input(L(30131), type=xbmcgui.INPUT_ALPHANUM)
    if not raw:
        return
    # Preserve leading zeros; strip spaces/hyphens only
    code = re.sub(r"[\s-]+", "", raw)
    if not re.match(r"^[0-9]{8}$", code):
        _notify(L(30811), xbmcgui.NOTIFICATION_WARNING)
        return

    client = _make_client()
    try:
        auth.login_code(client, code)
        _bootstrap_delivery_line(client)
        _notify(L(30132))
        xbmc.executebuiltin(
            "Container.Update(%s,replace)" % catalog.build_plugin_url(base_url, action="home")
        )
    except AuthError:
        _notify(L(30811), xbmcgui.NOTIFICATION_ERROR)
    except UhdError as exc:
        _handle_error(exc)


def route_login_password(base_url):
    username = config.get_str("username")
    password = config.get_str("password")
    if not username:
        username = xbmcgui.Dialog().input(L(30117), type=xbmcgui.INPUT_ALPHANUM)
        if not username:
            return
        config.set_str("username", username)
    if not password:
        password = xbmcgui.Dialog().input(
            L(30119),
            type=xbmcgui.INPUT_ALPHANUM,
            option=xbmcgui.ALPHANUM_HIDE_INPUT,
        )
        if not password:
            return
        config.set_str("password", password)

    client = _make_client()
    try:
        auth.login_password(client, username, password)
        _bootstrap_delivery_line(client)
        _notify(L(30132))
        xbmc.executebuiltin(
            "Container.Update(%s,replace)" % catalog.build_plugin_url(base_url, action="home")
        )
    except UhdError as exc:
        _handle_error(exc)


def route_logout(base_url):
    if not xbmcgui.Dialog().yesno(L(30142), L(30143)):
        return
    client = _make_client()
    try:
        auth.logout(client)
    except UhdError as exc:
        log("Logout warning: %s" % exc, xbmc.LOGWARNING)
        state.clear_token()
    _notify(L(30133))
    xbmc.executebuiltin(
        "Container.Update(%s,replace)" % catalog.build_plugin_url(base_url, action="home")
    )


def route_select_domain():
    client = _make_client()
    if not _ensure_ready(client):
        return
    try:
        lines = domains.list_delivery_domains(client) or []
    except UhdError as exc:
        _handle_error(exc)
        return
    if not lines:
        _notify(L(30234), xbmcgui.NOTIFICATION_WARNING)
        return

    current_id = config.get_delivery_domain_id()
    labels = []
    for d in lines:
        did = str(d.get("id") or "")
        name = str(d.get("name") or did)
        desc = str(d.get("description") or "")
        mark = "★ " if did == current_id else ""
        labels.append("%s%s%s" % (mark, name, (" · %s" % desc) if desc else ""))

    idx = xbmcgui.Dialog().select(L(30214), labels)
    if idx < 0:
        return
    chosen = lines[idx]
    did = str(chosen.get("id") or "")
    dname = str(chosen.get("name") or did)
    config.set_str("domain_id", did)
    config.set_str("delivery_domain_id", did)
    config.set_str("domain_name", dname)
    domains._persist_selected_domain(chosen)
    _notify(L(30230, dname))


def route_speed_test():
    client = _make_client()
    if not _ensure_ready(client):
        return
    dlg = xbmcgui.DialogProgress()
    dlg.create(L(30218), L(30231))
    try:
        def _progress_cb(pct, message):
            if dlg.iscanceled():
                return False
            dlg.update(min(100, max(0, int(pct))), str(message))
            return True

        outcome = domains.select_best_delivery_domain(client, progress_cb=_progress_cb)
        dlg.close()

        best = outcome.get("best") if isinstance(outcome, dict) and "best" in outcome else outcome
        if isinstance(best, dict):
            did = str(best.get("domain_id") or best.get("id") or "")
            dname = str(best.get("name") or best.get("domain_name") or did)
            if did:
                config.set_str("domain_id", did)
                config.set_str("delivery_domain_id", did)
                config.set_str("domain_name", dname)
            speed_mbps = best.get("average_mbps") or best.get("avg_mbps") or best.get("speed_mbps")
            summary = dname if speed_mbps is None else "%s (%.1f Mbps)" % (dname, float(speed_mbps))
            _notify("%s: %s" % (L(30233), summary))
        else:
            _notify(L(30233))
    except UhdError as exc:
        dlg.close()
        _handle_error(exc)
    except Exception as exc:
        dlg.close()
        _handle_error(exc)


def route_clear_cache():
    for folder in (
        config.cache_dir(),
        xbmcvfs.translatePath("special://temp/uhdnow_subs"),
        xbmcvfs.translatePath("special://temp/uhdnow_danmu"),
    ):
        if folder and os.path.isdir(folder):
            for name in os.listdir(folder):
                path = os.path.join(folder, name)
                try:
                    if os.path.isdir(path):
                        shutil.rmtree(path, ignore_errors=True)
                    else:
                        os.remove(path)
                except OSError:
                    pass
    state.save_json(catalog.CURSOR_CACHE_FILE, {})
    catalog.clear_listing_page_cache()
    _notify(L(30620))


# ---------------------------------------------------------------------------
# Main Dispatcher
# ---------------------------------------------------------------------------

def run(argv):
    base_url = argv[0]
    handle = int(argv[1])
    params = _parse_params(argv[2] if len(argv) > 2 else "")
    action = params.get("action") or "home"

    if action == "home":
        route_home(handle, base_url, params)
    elif action == "switch_hall":
        route_switch_hall(base_url, params)
    elif action == "movies":
        route_movies(handle, base_url, params)
    elif action == "tv":
        route_tv(handle, base_url, params)
    elif action == "collection_items":
        route_collection_items(handle, base_url, params)
    elif action == "sort_picker":
        route_sort_picker(base_url, params)
    elif action == "load_more":
        route_load_more(params)
    elif action == "hot":
        route_hot(handle, base_url, params)
    elif action == "calendar_days":
        route_calendar_days(handle, base_url, params)
    elif action == "calendar_items":
        route_calendar_items(handle, base_url, params)
    elif action == "genres":
        route_genres(handle, base_url, params)
    elif action == "genre_items":
        route_genre_items(handle, base_url, params)
    elif action == "credits":
        route_credits(handle, base_url, params)
    elif action == "person_works":
        route_person_works(handle, base_url, params)
    elif action == "search_hub":
        route_search_hub(handle, base_url, params)
    elif action == "search_prompt":
        route_search_prompt(base_url, params)
    elif action == "search_results":
        route_search_results(handle, base_url, params)
    elif action == "search_history_delete":
        route_search_history_delete()
    elif action == "favorites_hub":
        route_favorites_hub(handle, base_url)
    elif action == "favorites_list":
        route_favorites_list(handle, base_url, params)
    elif action == "playback_states":
        route_playback_states(handle, base_url, params)
    elif action == "tv_seasons":
        route_tv_seasons(handle, base_url, params)
    elif action == "season_episodes":
        route_season_episodes(handle, base_url, params)
    elif action == "movie_detail":
        route_movie_detail(base_url, params)
    elif action == "show_detail":
        route_show_detail(base_url, params)
    elif action == "toggle_favorite":
        route_toggle_favorite(params)
    elif action == "toggle_played":
        route_toggle_played(params)
    elif action == "play":
        client = _make_client()
        if _ensure_ready(client):
            playback.route_play(handle, client, params)
        else:
            xbmcplugin.setResolvedUrl(handle, False, xbmcgui.ListItem())
    elif action == "account_hub":
        route_account_hub(handle, base_url)
    elif action == "account_info":
        route_account_info()
    elif action == "test_connection":
        route_test_connection()
    elif action in ("login_code", "web_login"):
        route_login_code(base_url)
    elif action == "login_password":
        route_login_password(base_url)
    elif action == "logout":
        route_logout(base_url)
    elif action == "select_domain":
        route_select_domain()
    elif action == "speed_test":
        route_speed_test()
    elif action == "clear_cache":
        route_clear_cache()
    elif action == "smart_view_summary":
        SmartViewManager().show_summary_dialog()
    elif action == "smart_view_reset":
        SmartViewManager().prompt_reset_dialog()
    elif action == "open_settings":
        addon().openSettings()
    else:
        route_home(handle, base_url, params)


if __name__ == "__main__":
    run(sys.argv)
