# -*- coding: utf-8 -*-
"""Kodi 21 catalog rendering, InfoTagVideo mapping, cursor cache, and UI helpers."""

import datetime
import hashlib
import os
import time
import urllib.parse

import xbmc
import xbmcgui
import xbmcplugin

from resources.lib import config
from resources.lib import constants
from resources.lib import state
from resources.lib.i18n import L, addon, log

CURSOR_CACHE_FILE = "cursor_cache.json"
CURSOR_CACHE_MAX = 200
CURSOR_CACHE_TTL = 86400  # 24 hours

LISTING_CACHE_FILE = "listing_page_cache.json"
LISTING_CACHE_TTL = 600  # 10 minutes
LISTING_CACHE_MAX = 32
INFINITE_SCROLL_MAX_PAGES = 20

_LISTING_PAGE_CACHE = {}

SHANGHAI_TZ = datetime.timezone(datetime.timedelta(hours=8))

SORT_FIELDS = (
    ("release_date", 30317, "desc"),
    ("title", 30318, "asc"),
    ("rating", 30319, "desc"),
    ("asset_updated_at", 30320, "desc"),
    ("hot", 30321, "desc"),
)

WEEKDAY_STRINGS = {
    1: 30030,
    2: 30031,
    3: 30032,
    4: 30033,
    5: 30034,
    6: 30035,
    7: 30036,
}


def build_plugin_url(base_url, **kwargs):
    """Build a UTF-8 encoded plugin:// URL omitting None/empty values."""
    clean = {}
    for k, v in kwargs.items():
        if v is None or v == "":
            continue
        clean[k] = str(v)
    if not clean:
        return base_url
    return "%s?%s" % (base_url, urllib.parse.urlencode(clean))


def addon_path(*parts):
    """Return an absolute path inside the addon directory."""
    root = addon().getAddonInfo("path")
    return os.path.join(root, *parts)


def default_icon():
    return addon_path("icon.png")


def default_fanart():
    return addon_path("fanart.jpg")


def shanghai_now():
    return datetime.datetime.now(SHANGHAI_TZ)


def shanghai_today_weekday():
    """Return ISO weekday 1 (Monday) .. 7 (Sunday) in Asia/Shanghai."""
    return shanghai_now().isoweekday()


def shanghai_today_str():
    return shanghai_now().strftime("%Y-%m-%d")


def hall_label(mode):
    return L(30002) if mode == "anime" else L(30001)


def default_sort_from_settings():
    idx = config.get_int("sort_by", 0)
    if idx < 0 or idx >= len(SORT_FIELDS):
        idx = 0
    field = SORT_FIELDS[idx][0]
    order = "desc" if config.get_bool("sort_desc", True) else "asc"
    return field, order


def sort_field_label(sort_by):
    for key, sid, _default_order in SORT_FIELDS:
        if key == sort_by:
            return L(sid)
    return sort_by


def to_kodi_datetime(rfc3339_str):
    """Convert an RFC3339 timestamp to Kodi's 'YYYY-MM-DD HH:MM:SS' format."""
    if not rfc3339_str or not isinstance(rfc3339_str, str):
        return ""
    text = rfc3339_str.strip()
    if len(text) < 19:
        return ""
    return "%s %s" % (text[:10], text[11:19])


# ---------------------------------------------------------------------------
# Long cursor cache (safe short 16-char handles for plugin:// URLs)
# ---------------------------------------------------------------------------

def store_cursor(route_sig, cursor):
    """Store a potentially multi-KB cursor and return a 16-char hex handle."""
    if not cursor:
        return ""
    now = int(time.time())
    digest = hashlib.sha256(
        ("%s|%s" % (route_sig, cursor)).encode("utf-8")
    ).hexdigest()[:16]
    data = state.load_json(CURSOR_CACHE_FILE, {})
    if not isinstance(data, dict):
        data = {}
    # Prune expired
    cleaned = {}
    for k, v in data.items():
        if isinstance(v, dict) and (now - int(v.get("ts", 0))) < CURSOR_CACHE_TTL:
            cleaned[k] = v
    cleaned[digest] = {"cursor": cursor, "ts": now}
    if len(cleaned) > CURSOR_CACHE_MAX:
        # Keep newest CURSOR_CACHE_MAX entries
        ordered = sorted(
            cleaned.items(),
            key=lambda kv: int(kv[1].get("ts", 0)),
            reverse=True,
        )[:CURSOR_CACHE_MAX]
        cleaned = dict(ordered)
    state.save_json(CURSOR_CACHE_FILE, cleaned)
    return digest


def load_cursor(cursor_key):
    """Retrieve a cursor by its 16-char handle, or None if missing/expired."""
    if not cursor_key:
        return None
    data = state.load_json(CURSOR_CACHE_FILE, {})
    if not isinstance(data, dict):
        return None
    entry = data.get(cursor_key)
    if not isinstance(entry, dict):
        return None
    if (int(time.time()) - int(entry.get("ts", 0))) >= CURSOR_CACHE_TTL:
        return None
    return entry.get("cursor")


# ---------------------------------------------------------------------------
# Cumulative infinite-scroll page cache (in-memory + short-TTL JSON)
# ---------------------------------------------------------------------------

def get_cached_listing_pages(sig):
    """Return (pages_list, next_cursor) for a route signature if cached & fresh, else (None, None)."""
    if not sig:
        return None, None
    now = time.time()
    entry = _LISTING_PAGE_CACHE.get(sig)
    if not isinstance(entry, dict):
        disk = state.load_json(LISTING_CACHE_FILE, {})
        if isinstance(disk, dict):
            entry = disk.get(sig)
    if not isinstance(entry, dict):
        return None, None
    if (now - float(entry.get("ts", 0))) >= LISTING_CACHE_TTL:
        _LISTING_PAGE_CACHE.pop(sig, None)
        return None, None
    pages = entry.get("pages")
    if not isinstance(pages, list):
        return None, None
    _LISTING_PAGE_CACHE[sig] = entry
    return [list(p) for p in pages if isinstance(p, list)], entry.get("next_cursor")


def save_cached_listing_pages(sig, pages_list, next_cursor):
    """Store cumulative pages & next_cursor for a route signature (TTL 10m, max 32 routes)."""
    if not sig:
        return
    now = time.time()
    _LISTING_PAGE_CACHE[sig] = {
        "pages": [list(p) for p in (pages_list or [])],
        "next_cursor": next_cursor,
        "ts": now,
    }
    # Prune expired entries
    cleaned = {}
    for k, v in _LISTING_PAGE_CACHE.items():
        if isinstance(v, dict) and (now - float(v.get("ts", 0))) < LISTING_CACHE_TTL:
            cleaned[k] = v
    if len(cleaned) > LISTING_CACHE_MAX:
        ordered = sorted(
            cleaned.items(),
            key=lambda kv: float(kv[1].get("ts", 0)),
            reverse=True,
        )[:LISTING_CACHE_MAX]
        cleaned = dict(ordered)
    _LISTING_PAGE_CACHE.clear()
    _LISTING_PAGE_CACHE.update(cleaned)
    try:
        state.save_json(LISTING_CACHE_FILE, _LISTING_PAGE_CACHE)
    except Exception:
        pass


def clear_listing_page_cache():
    """Clear both in-memory and persisted cumulative listing page caches."""
    _LISTING_PAGE_CACHE.clear()
    state.save_json(LISTING_CACHE_FILE, {})


def fetch_cumulative_pages(sig, target_pages, fetch_page_fn, id_key="id", dedup=True):
    """Load pages 1..target_pages cumulatively, reusing cached prefix pages.

    Returns (flattened_items, next_cursor, loaded_page_count).
    """
    try:
        wanted = int(target_pages or 1)
    except (TypeError, ValueError):
        wanted = 1
    wanted = max(1, min(INFINITE_SCROLL_MAX_PAGES, wanted))

    if wanted == 1:
        items_p1, next_cursor = fetch_page_fn(None)
        page1 = list(items_p1 or [])
        pages_list = [page1]
        next_cursor = next_cursor if (next_cursor and page1) else None
        save_cached_listing_pages(sig, pages_list, next_cursor)
    else:
        cached_pages, cached_cursor = get_cached_listing_pages(sig)
        if cached_pages is None:
            pages_list = []
            cursor = None
            has_more = True
        else:
            pages_list = [list(p) for p in cached_pages]
            cursor = cached_cursor
            has_more = bool(cached_cursor)

        while len(pages_list) < wanted and has_more:
            page_items, fetched_cursor = fetch_page_fn(cursor)
            page_items = list(page_items or [])
            pages_list.append(page_items)
            cursor = fetched_cursor
            has_more = bool(fetched_cursor) and bool(page_items)

        next_cursor = cursor if has_more else None
        save_cached_listing_pages(sig, pages_list, next_cursor)

    all_items = []
    seen_ids = set()
    for page in pages_list[:wanted]:
        for item in page:
            if dedup and isinstance(item, dict):
                iid = str(item.get(id_key) or item.get("id") or item.get("person_id") or "")
                if iid:
                    if iid in seen_ids:
                        continue
                    seen_ids.add(iid)
            all_items.append(item)

    if len(pages_list) >= INFINITE_SCROLL_MAX_PAGES:
        next_cursor = None
    return all_items, next_cursor, len(pages_list)


def make_load_more_item(base_url, next_url, focus_pos, next_page_num=None):
    """Build non-folder bottom sentinel item for infinite scroll."""
    label = L(30014, int(next_page_num)) if next_page_num else L(30060)
    li, _ = make_action_item(label, default_icon(), "bottom", is_folder=False)
    li.setProperty("IsPlayable", "false")
    li.setProperty("uhdnow.load_more_url", next_url)
    li.setProperty("uhdnow.load_more_focus", str(int(focus_pos)))
    action_url = build_plugin_url(
        base_url,
        action="load_more",
        target_url=next_url,
        focus_pos=str(int(focus_pos)),
    )
    return action_url, li, False


# ---------------------------------------------------------------------------
# Artwork helpers
# ---------------------------------------------------------------------------

def _img(client, rel_path, fallback=""):
    if not rel_path or not isinstance(rel_path, str):
        return fallback
    url = client.image_url(rel_path.strip()) if client else rel_path.strip()
    return url or fallback


def set_media_art(li, client, item, fallback_poster="", fallback_fanart=""):
    poster = _img(client, item.get("poster_url"), fallback_poster or default_icon())
    fanart = _img(client, item.get("fanart_url"), fallback_fanart or default_fanart())
    logo = _img(client, item.get("logo_url"), "")
    art = {
        "poster": poster,
        "thumb": poster,
        "icon": poster,
        "fanart": fanart,
    }
    if logo:
        art["clearlogo"] = logo
    li.setArt(art)


def set_episode_art(li, client, episode, series_poster="", series_fanart="", series_logo=""):
    """Keep 16:9 episode thumb strictly separate from 2:3 series poster."""
    ep_thumb = _img(
        client,
        episode.get("thumb_url"),
        series_fanart or series_poster or default_icon(),
    )
    poster = series_poster or _img(client, episode.get("poster_url"), default_icon())
    fanart = series_fanart or _img(client, episode.get("fanart_url"), default_fanart())
    art = {
        "thumb": ep_thumb,
        "icon": ep_thumb,
        "poster": poster,
        "fanart": fanart,
    }
    if series_logo:
        art["clearlogo"] = series_logo
    li.setArt(art)


# ---------------------------------------------------------------------------
# InfoTagVideo mapping (Kodi 21)
# ---------------------------------------------------------------------------

def _apply_common_tags(tag, item, media_type):
    tag.setMediaType(media_type)
    title = item.get("title") or ""
    if title:
        tag.setTitle(title)
    origin_title = item.get("origin_title") or ""
    if origin_title:
        tag.setOriginalTitle(origin_title)
    tagline = item.get("tagline") or ""
    if tagline:
        tag.setTagLine(tagline)
    plot = item.get("description") or item.get("overview") or ""
    if plot:
        tag.setPlot(plot)
    release_date = item.get("release_date") or ""
    if isinstance(release_date, str) and len(release_date) >= 10:
        tag.setPremiered(release_date[:10])
    release_year = item.get("release_year") or 0
    try:
        release_year = int(release_year)
    except (TypeError, ValueError):
        release_year = 0
    if release_year > 0:
        tag.setYear(release_year)
    rating = item.get("rating") or 0
    try:
        rating_val = float(rating)
    except (TypeError, ValueError):
        rating_val = 0.0
    if rating_val > 0:
        # UHD API returns rating as 10-point scale * 10 (e.g. 85 -> 8.5)
        if rating_val > 10.0:
            rating_val = rating_val / 10.0
        tag.setRating(rating_val, 0, "default", True)
    duration = item.get("duration") or 0
    try:
        duration_sec = int(duration)
    except (TypeError, ValueError):
        duration_sec = 0
    if duration_sec > 0:
        tag.setDuration(duration_sec)
    genres = item.get("genres") or []
    if isinstance(genres, list):
        genre_names = [
            g["name"] for g in genres
            if isinstance(g, dict) and g.get("name")
        ]
        if genre_names:
            tag.setGenres(genre_names)
    uids = {}
    if item.get("tmdb_id"):
        uids["tmdb"] = str(item["tmdb_id"])
    if item.get("imdb_id"):
        uids["imdb"] = str(item["imdb_id"])
    if uids:
        default_uid = "tmdb" if "tmdb" in uids else list(uids.keys())[0]
        tag.setUniqueIDs(uids, default_uid)

    user_state = item.get("user_state")
    if isinstance(user_state, dict):
        played = bool(user_state.get("played"))
        tag.setPlaycount(1 if played else 0)
        pos_ms = user_state.get("position_ms") or 0
        try:
            pos_ms = int(pos_ms)
        except (TypeError, ValueError):
            pos_ms = 0
        if (not played) and pos_ms > 0:
            tag.setResumePoint(pos_ms / 1000.0, float(duration_sec))
        last_played = to_kodi_datetime(user_state.get("last_played_at"))
        if last_played:
            tag.setLastPlayed(last_played)


def _media_context_menu(base_url, item_type, item_id, media_id, user_state, is_playable=False):
    menu = []
    if is_playable:
        pick_url = build_plugin_url(
            base_url,
            action="play",
            item_type=item_type,
            item_id=item_id,
            media_id=media_id,
            choose_version="1",
        )
        menu.append((L(30442), "PlayMedia(%s)" % pick_url))

    fav_type = item_type if item_type in ("movie", "tv", "person") else ""
    if fav_type:
        is_fav = bool((user_state or {}).get("favorite"))
        fav_label = L(30702) if is_fav else L(30701)
        fav_url = build_plugin_url(
            base_url,
            action="toggle_favorite",
            item_type=fav_type,
            item_id=item_id,
            target="0" if is_fav else "1",
        )
        menu.append((fav_label, "RunPlugin(%s)" % fav_url))

    if item_type in ("movie", "tv", "season", "episode"):
        is_played = bool((user_state or {}).get("played"))
        played_label = L(30704) if is_played else L(30703)
        played_url = build_plugin_url(
            base_url,
            action="toggle_played",
            item_type=item_type,
            item_id=item_id,
            target="0" if is_played else "1",
        )
        menu.append((played_label, "RunPlugin(%s)" % played_url))

    if media_id and item_type in ("movie", "tv", "episode"):
        credits_url = build_plugin_url(
            base_url,
            action="credits",
            media_id=media_id,
            media_type="movie" if item_type == "movie" else "tv",
        )
        menu.append((L(30705), "Container.Update(%s)" % credits_url))

    menu.append((L(30706), "Container.Refresh"))
    return menu


# ---------------------------------------------------------------------------
# ListItem builders
# ---------------------------------------------------------------------------

def make_action_item(label, art_path=None, special_sort=None, is_folder=True, label2="", plot=""):
    li = xbmcgui.ListItem(label=label, label2=label2)
    icon = art_path or default_icon()
    li.setArt({
        "thumb": icon,
        "icon": icon,
        "poster": icon,
        "fanart": default_fanart(),
    })
    if special_sort in ("top", "bottom"):
        li.setProperty("SpecialSort", special_sort)
    if plot:
        tag = li.getVideoInfoTag()
        tag.setTitle(label)
        tag.setPlot(plot)
    return li, is_folder


def make_media_item(base_url, client, item, rank=None, schedule=None):
    """Build (url, ListItem, isFolder) for a MediaSummary / MovieDetail / TVDetail."""
    item_id = str(item.get("id") or "")
    item_type = item.get("type") or "movie"
    title = item.get("title") or item_id
    display_title = "%02d. %s" % (rank, title) if rank is not None else title

    label2_parts = []
    if rank is not None:
        label2_parts.append("#%d" % rank)
    version_count = item.get("version_count") or 0
    if version_count > 1:
        label2_parts.append(L(30061, int(version_count)))

    li = xbmcgui.ListItem(label=display_title, label2=" · ".join(label2_parts))
    set_media_art(li, client, item)

    tag = li.getVideoInfoTag()
    if item_type == "tv":
        _apply_common_tags(tag, item, "tvshow")
        tag.setTvShowTitle(title)
        if item.get("status"):
            tag.setTvShowStatus(str(item["status"]))
    else:
        _apply_common_tags(tag, item, "movie")

    # Calendar schedule annotation
    if isinstance(schedule, dict) and schedule.get("air_date"):
        air_date = str(schedule["air_date"])
        if schedule.get("estimated"):
            sched_line = L(30028, air_date)
        else:
            sched_line = L(30029, air_date)
            if air_date == shanghai_today_str():
                sched_line = "[%s] %s" % (L(30027), sched_line)
        existing_plot = item.get("description") or ""
        tag.setPlot(("%s\n%s" % (sched_line, existing_plot)).strip())
        li.setLabel2(sched_line)
    elif not item.get("description") and version_count > 1:
        tag.setPlot(L(30061, int(version_count)))

    user_state = item.get("user_state") or {}
    detail_mode = config.get_int("detail_mode", 0)
    if item_type == "tv":
        if detail_mode == 0:
            url = build_plugin_url(base_url, action="show_detail", item_id=item_id, title=title)
            is_folder = False
            li.setProperty("IsPlayable", "false")
        else:
            url = build_plugin_url(base_url, action="tv_seasons", tv_id=item_id, title=title)
            is_folder = True
        li.addContextMenuItems(
            _media_context_menu(base_url, "tv", item_id, item_id, user_state, is_playable=False)
        )
    else:
        if detail_mode == 0:
            url = build_plugin_url(base_url, action="movie_detail", item_id=item_id, title=title)
            is_folder = False
            li.setProperty("IsPlayable", "false")
        else:
            url = build_plugin_url(
                base_url,
                action="play",
                item_type="movie",
                item_id=item_id,
                media_id=item_id,
            )
            is_folder = False
            li.setProperty("IsPlayable", "true")
        li.addContextMenuItems(
            _media_context_menu(base_url, "movie", item_id, item_id, user_state, is_playable=True)
        )
    return url, li, is_folder


def make_season_item(base_url, client, tv_id, season, tv_detail=None):
    """Build (url, ListItem, True) for a SeasonCard using SeasonCard.id (ULID)."""
    season_id = str(season.get("id") or "")
    season_num = int(season.get("season_number") or 0)
    default_title = L(30037) if season_num == 0 else L(30038, season_num)
    title = season.get("title") or default_title
    tv_detail = tv_detail or {}
    tv_poster = _img(client, tv_detail.get("poster_url"), default_icon())
    tv_fanart = _img(client, tv_detail.get("fanart_url"), default_fanart())
    tv_logo = _img(client, tv_detail.get("logo_url"), "")

    poster = _img(client, season.get("poster_url"), tv_poster)
    li = xbmcgui.ListItem(label=title)
    art = {
        "poster": poster,
        "thumb": poster,
        "icon": poster,
        "fanart": tv_fanart,
    }
    if tv_logo:
        art["clearlogo"] = tv_logo
    li.setArt(art)

    tag = li.getVideoInfoTag()
    tag.setMediaType("season")
    tag.setSeason(season_num)
    tag.setTitle(title)
    if tv_detail.get("title"):
        tag.setTvShowTitle(tv_detail["title"])
    plot = season.get("description") or tv_detail.get("description") or ""
    if plot:
        tag.setPlot(plot)

    user_state = season.get("user_state") or {}
    played = bool(user_state.get("played"))
    tag.setPlaycount(1 if played else 0)

    total_eps = season.get("total_episodes")
    if total_eps is not None:
        li.setProperty("TotalEpisodes", str(total_eps))
        if played:
            li.setProperty("WatchedEpisodes", str(total_eps))
            li.setProperty("UnWatchedEpisodes", "0")

    li.addContextMenuItems(
        _media_context_menu(base_url, "season", season_id, tv_id, user_state, is_playable=False)
    )
    url = build_plugin_url(
        base_url,
        action="season_episodes",
        tv_id=tv_id,
        season_id=season_id,
        season_number=season_num,
        page="1",
    )
    return url, li, True


def make_episode_item(base_url, client, tv_id, season_number, episode, tv_detail=None, season_poster=""):
    """Build (url, ListItem, False) for an EpisodeCard."""
    ep_id = str(episode.get("id") or "")
    ep_num = int(episode.get("episode_number") or 0)
    ep_title = episode.get("title") or L(30039, ep_num)
    label = "S%02dE%02d · %s" % (int(season_number), ep_num, ep_title)

    tv_detail = tv_detail or {}
    series_poster = season_poster or _img(client, tv_detail.get("poster_url"), default_icon())
    series_fanart = _img(client, tv_detail.get("fanart_url"), default_fanart())
    series_logo = _img(client, tv_detail.get("logo_url"), "")

    li = xbmcgui.ListItem(label=label)
    li.setProperty("IsPlayable", "true")
    set_episode_art(li, client, episode, series_poster, series_fanart, series_logo)

    tag = li.getVideoInfoTag()
    tag.setMediaType("episode")
    tag.setSeason(int(season_number))
    tag.setEpisode(ep_num)
    tag.setTitle(ep_title)
    if tv_detail.get("title"):
        tag.setTvShowTitle(tv_detail["title"])
    if episode.get("description"):
        tag.setPlot(episode["description"])
    if episode.get("air_date"):
        tag.setFirstAired(str(episode["air_date"])[:10])
    duration_sec = int(episode.get("duration") or 0)
    if duration_sec > 0:
        tag.setDuration(duration_sec)

    user_state = episode.get("user_state") or {}
    played = bool(user_state.get("played"))
    tag.setPlaycount(1 if played else 0)
    pos_ms = int(user_state.get("position_ms") or 0)
    if (not played) and pos_ms > 0:
        tag.setResumePoint(pos_ms / 1000.0, float(duration_sec))
    last_played = to_kodi_datetime(user_state.get("last_played_at"))
    if last_played:
        tag.setLastPlayed(last_played)

    li.addContextMenuItems(
        _media_context_menu(base_url, "episode", ep_id, tv_id, user_state, is_playable=True)
    )
    url = build_plugin_url(
        base_url,
        action="play",
        item_type="episode",
        item_id=ep_id,
        media_id=tv_id,
    )
    return url, li, False


def make_playback_state_item(base_url, client, pb_item, is_next_up=False):
    """Build (url, ListItem, False) for a PlaybackItem from /me/playback-states."""
    item_type = pb_item.get("item_type") or "movie"
    item_id = str(pb_item.get("item_id") or "")
    media_id = str(pb_item.get("media_id") or item_id)
    title = pb_item.get("title") or item_id
    progress_pct = int(pb_item.get("progress_pct") or 0)
    pos_ms = int(pb_item.get("position_ms") or 0)
    duration_sec = int(pb_item.get("duration") or 0)

    if item_type == "episode":
        series_title = pb_item.get("series_title") or ""
        s_num = int(pb_item.get("season_number") or 0)
        e_num = int(pb_item.get("episode_number") or 0)
        core = "%s · S%02dE%02d %s" % (series_title, s_num, e_num, title)
        if is_next_up:
            label = L(30026, core)
        else:
            label = "%s · %d%%" % (core, progress_pct)
    else:
        if is_next_up:
            label = L(30026, title)
        else:
            label = "%s · %d%%" % (title, progress_pct)

    li = xbmcgui.ListItem(label=label)
    li.setProperty("IsPlayable", "true")
    if item_type == "episode":
        set_episode_art(
            li,
            client,
            pb_item,
            series_poster=_img(client, pb_item.get("poster_url"), default_icon()),
            series_fanart=_img(client, pb_item.get("fanart_url"), default_fanart()),
        )
    else:
        set_media_art(li, client, pb_item)

    tag = li.getVideoInfoTag()
    if item_type == "episode":
        tag.setMediaType("episode")
        tag.setTvShowTitle(pb_item.get("series_title") or "")
        tag.setSeason(int(pb_item.get("season_number") or 0))
        tag.setEpisode(int(pb_item.get("episode_number") or 0))
        tag.setTitle(title)
    else:
        tag.setMediaType("movie")
        tag.setTitle(title)
    if duration_sec > 0:
        tag.setDuration(duration_sec)
    tag.setPlaycount(0)
    if (not is_next_up) and pos_ms > 0:
        tag.setResumePoint(pos_ms / 1000.0, float(duration_sec))
    last_played = to_kodi_datetime(pb_item.get("last_played_at"))
    if last_played:
        tag.setLastPlayed(last_played)

    user_state = {"played": False, "favorite": False}
    li.addContextMenuItems(
        _media_context_menu(base_url, item_type, item_id, media_id, user_state, is_playable=True)
    )
    url = build_plugin_url(
        base_url,
        action="play",
        item_type=item_type,
        item_id=item_id,
        media_id=media_id,
    )
    return url, li, False


def make_person_item(base_url, client, person, role=None, character=None):
    """Build (url, ListItem, True) for a Credit or PersonCard."""
    person_id = str(person.get("person_id") or person.get("id") or "")
    name = person.get("name") or person_id
    role_val = role or person.get("role") or ""
    char_val = character if character is not None else (person.get("character") or "")

    suffix = ""
    if role_val == "director":
        suffix = "[%s]" % L(30051)
    elif char_val:
        suffix = L(30056, char_val)
    elif role_val == "actor":
        suffix = "[%s]" % L(30052)

    label = ("%s  %s" % (name, suffix)).strip()
    li = xbmcgui.ListItem(label=label, label2=suffix)
    img = _img(client, person.get("image_url"), default_icon())
    li.setArt({
        "poster": img,
        "thumb": img,
        "icon": img,
        "fanart": default_fanart(),
    })

    is_fav = bool(person.get("favorite"))
    fav_url = build_plugin_url(
        base_url,
        action="toggle_favorite",
        item_type="person",
        item_id=person_id,
        target="0" if is_fav else "1",
    )
    li.addContextMenuItems([
        (L(30058) if is_fav else L(30057), "RunPlugin(%s)" % fav_url),
        (L(30706), "Container.Refresh"),
    ])

    url = build_plugin_url(
        base_url,
        action="person_works",
        person_id=person_id,
        person_name=name,
    )
    return url, li, True


def _content_to_bucket(content):
    if content == "episodes":
        return "episodes"
    if content in ("movies", "tvshows", "seasons", "videos", "files"):
        return "media"
    return ""


def finish_directory(handle, content="videos", items=None, cache_to_disc=False, view_bucket=None):
    """Add items in batch, lock server sort order, end directory, and apply SmartView."""
    if items:
        xbmcplugin.addDirectoryItems(handle, items, len(items))
    xbmcplugin.setContent(handle, content)
    xbmcplugin.addSortMethod(handle, xbmcplugin.SORT_METHOD_UNSORTED)
    xbmcplugin.endOfDirectory(handle, succeeded=True, cacheToDisc=cache_to_disc)
    bucket = view_bucket or _content_to_bucket(content)
    if bucket:
        try:
            from resources.lib.smart_view import SmartViewManager
            SmartViewManager().apply_view(bucket)
        except Exception as exc:
            log("SmartView apply skipped: %s" % exc, xbmc.LOGWARNING)


def extract_items_and_cursor(resp):
    """Normalize dict or list responses from UhdClient into (items, next_cursor)."""
    if isinstance(resp, dict):
        items = resp.get("items")
        if items is None:
            items = resp.get("results") or []
        return list(items), resp.get("next_cursor")
    if isinstance(resp, list):
        return resp, None
    return [], None


def format_bytes(num_bytes):
    """Format byte counts cleanly for traffic/size display."""
    try:
        val = float(num_bytes or 0)
    except (TypeError, ValueError):
        return "0 B"
    if val <= 0:
        return "0 B"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unit == "TB":
            if unit in ("B", "KB"):
                return "%.0f %s" % (val, unit)
            return "%.2f %s" % (val, unit)
        val /= 1024.0
    return "%.2f TB" % val
