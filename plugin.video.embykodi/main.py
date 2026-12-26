# -*- coding: utf-8 -*-
"""Main plugin router for Emby-Ver.Kodi (feat.Lin).

Designed for `<reuselanguageinvoker>true</reuselanguageinvoker>`: zero mutable
module-level request state; every invocation runs inside an isolated `AppContext`.
"""
import collections
import concurrent.futures
import json
import os
import sys
import threading
import time
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

import xbmc
import xbmcgui
import xbmcplugin

from resources.lib import config, state
from resources.lib.constants import (
    ADDON_ID,
    PLAY_SESSION_PROP,
    REOPEN_DETAIL_PROP,
    TICKS_PER_SECOND,
)
from resources.lib.emby import EmbyClient, clear_cache as clear_emby_cache
from resources.lib.emby.playback import (
    extract_source_resolution_tier,
    select_version_by_resolution_fallback,
)
from resources.lib.errors import AuthError, EmbyError, NetworkError, ServerError
from resources.lib.i18n import L, addon, log
from resources.lib.ux import (
    DetailCast,
    DetailEpisode,
    DetailMedia,
    DetailProvider,
    DetailSeason,
    DetailVersion,
    FilterBar,
    FilterState,
    MovieDetailDialog,
    ShowDetailDialog,
    SmartViewManager,
)

_DETAIL_SEED_MAX = 128
_DETAIL_SEED_CACHE = collections.OrderedDict()  # type: collections.OrderedDict
_DETAIL_SEED_LOCK = threading.Lock()
_MAX_INFINITE_LOADED = 600


def _cache_detail_seed(item_id: str, seed_dict: Dict[str, Any]) -> None:
    if not item_id:
        return
    with _DETAIL_SEED_LOCK:
        _DETAIL_SEED_CACHE[str(item_id)] = seed_dict
        _DETAIL_SEED_CACHE.move_to_end(str(item_id))
        while len(_DETAIL_SEED_CACHE) > _DETAIL_SEED_MAX:
            _DETAIL_SEED_CACHE.popitem(last=False)


def _get_detail_seed(item_id: str, media_type: str, fallback_title: str = "") -> Optional[DetailMedia]:
    with _DETAIL_SEED_LOCK:
        data = _DETAIL_SEED_CACHE.get(str(item_id))
    if not data and not fallback_title:
        return None
    d = data or {}
    return DetailMedia(
        item_id=str(item_id),
        media_type=media_type,
        title=str(d.get("title") or fallback_title or ""),
        year=str(d.get("year") or ""),
        rating=_safe_float(d.get("rating"), 0.0),
        overview=str(d.get("overview") or ""),
        poster=str(d.get("poster") or ""),
        fanart=str(d.get("fanart") or ""),
    )


def tile_art(name: str) -> Dict[str, str]:
    """Return icon/thumb/poster art dict pointing to resources/media/menu_<name>.jpg."""
    addon_path = addon().getAddonInfo("path")
    img = os.path.join(addon_path, "resources", "media", "menu_%s.jpg" % name)
    fanart = os.path.join(addon_path, "fanart.jpg")
    return {
        "icon": img,
        "thumb": img,
        "poster": img,
        "fanart": fanart,
    }


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _ticks_to_sec(ticks: Any) -> int:
    val = _safe_float(ticks, 0.0)
    if val <= 0.0:
        return 0
    return int(round(val / float(TICKS_PER_SECOND)))


def _extract_badges(item: Dict[str, Any]) -> List[str]:
    badges = []  # type: List[str]
    sources = item.get("MediaSources")
    if not isinstance(sources, list) or not sources:
        return badges
    ms = sources[0] if isinstance(sources[0], dict) else {}
    streams = ms.get("MediaStreams") if isinstance(ms.get("MediaStreams"), list) else []
    video = next((s for s in streams if isinstance(s, dict) and s.get("Type") == "Video"), None)
    audio = next((s for s in streams if isinstance(s, dict) and s.get("Type") == "Audio"), None)
    if video:
        w = _safe_int(video.get("Width"))
        h = _safe_int(video.get("Height"))
        if w >= 3800 or h >= 2100:
            badges.append("4K")
        elif w >= 1900 or h >= 1000:
            badges.append("1080p")
        elif w >= 1200 or h >= 700:
            badges.append("720p")
        vr = str(video.get("VideoRangeType") or video.get("VideoRange") or "").upper()
        if "DOVI" in vr:
            badges.append("Dolby Vision")
        elif "HDR10PLUS" in vr:
            badges.append("HDR10+")
        elif "HDR" in vr:
            badges.append("HDR")
        elif "HLG" in vr:
            badges.append("HLG")
        codec = str(video.get("Codec") or "").upper()
        if codec:
            badges.append("HEVC" if codec == "H265" else codec)
    if audio:
        ac = str(audio.get("Codec") or "").upper()
        prof = str(audio.get("Profile") or "").lower()
        ch = _safe_int(audio.get("Channels"))
        if ac == "TRUEHD" and "atmos" in prof:
            badges.append("TrueHD Atmos")
        elif ac == "EAC3" and "atmos" in prof:
            badges.append("DD+ Atmos")
        elif ac:
            layout = "7.1" if ch == 8 else ("5.1" if ch == 6 else ("2.0" if ch == 2 else ""))
            badges.append(("%s %s" % (ac, layout)).strip())
    return badges


def _populate_video_info(li: xbmcgui.ListItem, item: Dict[str, Any], media_type: str = "") -> None:
    """Populate Kodi 21 InfoTagVideo + stream details for skin & widget badges."""
    tag = li.getVideoInfoTag()
    itype = str(item.get("Type") or "")
    if not media_type:
        if itype == "Movie":
            media_type = "movie"
        elif itype == "Series":
            media_type = "tvshow"
        elif itype == "Season":
            media_type = "season"
        elif itype == "Episode":
            media_type = "episode"
        else:
            media_type = "video"

    tag.setMediaType(media_type)
    title = str(item.get("Name") or "")
    if title:
        tag.setTitle(title)
    orig = str(item.get("OriginalTitle") or "")
    if orig:
        tag.setOriginalTitle(orig)
    overview = str(item.get("Overview") or "")
    if overview:
        tag.setPlot(overview)
    year = _safe_int(item.get("ProductionYear"), 0)
    if year > 0:
        tag.setYear(year)
    rating = _safe_float(item.get("CommunityRating"), 0.0)
    if rating > 0.0:
        tag.setRating(rating)
    mpaa = str(item.get("OfficialRating") or "")
    if mpaa:
        tag.setMpaa(mpaa)
    genres = item.get("Genres")
    if isinstance(genres, list) and genres:
        tag.setGenres([str(g) for g in genres if g])
    studios = item.get("Studios")
    if isinstance(studios, list) and studios:
        names = [
            str(s.get("Name")) if isinstance(s, dict) else str(s)
            for s in studios
            if s
        ]
        if names:
            tag.setStudios([n for n in names if n])

    duration_sec = _ticks_to_sec(item.get("RunTimeTicks"))
    if duration_sec > 0:
        tag.setDuration(duration_sec)

    if itype == "Episode":
        series_name = str(item.get("SeriesName") or "")
        if series_name:
            tag.setTvShowTitle(series_name)
        snum = _safe_int(item.get("ParentIndexNumber"), -1)
        enum = _safe_int(item.get("IndexNumber"), -1)
        if snum >= 0:
            tag.setSeason(snum)
        if enum >= 0:
            tag.setEpisode(enum)
    elif itype == "Season":
        snum = _safe_int(item.get("IndexNumber"), -1)
        if snum >= 0:
            tag.setSeason(snum)

    ud = item.get("UserData") if isinstance(item.get("UserData"), dict) else {}
    if ud.get("Played"):
        tag.setPlaycount(1)
    else:
        tag.setPlaycount(0)
    resume_sec = _ticks_to_sec(ud.get("PlaybackPositionTicks"))
    if resume_sec > 0 and duration_sec > 0:
        tag.setResumePoint(float(resume_sec), float(duration_sec))

    # Stream details so Estuary / Arctic Fuse / Nimbus widgets display 4K/HDR/Atmos badges
    sources = item.get("MediaSources")
    if isinstance(sources, list) and sources and isinstance(sources[0], dict):
        streams = sources[0].get("MediaStreams")
        if isinstance(streams, list):
            for st in streams:
                if not isinstance(st, dict):
                    continue
                stype = st.get("Type")
                if stype == "Video":
                    try:
                        vr = str(st.get("VideoRangeType") or st.get("VideoRange") or "").lower()
                        hdr = "dolbyvision" if "dovi" in vr else ("hdr10" if "hdr" in vr else ("hlg" if "hlg" in vr else ""))
                        tag.addVideoStream(
                            xbmc.VideoStreamDetail(
                                width=_safe_int(st.get("Width")),
                                height=_safe_int(st.get("Height")),
                                codec=str(st.get("Codec") or ""),
                                duration=duration_sec,
                                hdrtype=hdr,
                            )
                        )
                    except Exception:
                        pass
                    break
            for st in streams:
                if not isinstance(st, dict):
                    continue
                if st.get("Type") == "Audio":
                    try:
                        tag.addAudioStream(
                            xbmc.AudioStreamDetail(
                                channels=_safe_int(st.get("Channels"), 2),
                                codec=str(st.get("Codec") or ""),
                                language=str(st.get("Language") or ""),
                            )
                        )
                    except Exception:
                        pass
                    break


class EmbyDetailAdapter(DetailProvider):
    """Bridges EmbyClient SDK to backend-agnostic `DetailProvider` for WindowXMLDialogs."""

    def __init__(self, client: EmbyClient):
        self.client = client

    def _person_thumb(self, person: Dict[str, Any]) -> str:
        pid = person.get("Id")
        tag = person.get("PrimaryImageTag")
        if pid and tag:
            return self.client.images.primary(pid, tag=tag, max_width=320)
        return ""

    def _to_episode(self, ep: Dict[str, Any]) -> DetailEpisode:
        art = self.client.images.item_art_dict(ep)
        ud = ep.get("UserData") if isinstance(ep.get("UserData"), dict) else {}
        return DetailEpisode(
            episode_id=str(ep.get("Id") or ""),
            title=str(ep.get("Name") or ""),
            season_number=_safe_int(ep.get("ParentIndexNumber"), 0),
            episode_number=_safe_int(ep.get("IndexNumber"), 0),
            overview=str(ep.get("Overview") or ""),
            thumb=art.get("thumb") or art.get("landscape") or art.get("poster") or "",
            runtime_sec=_ticks_to_sec(ep.get("RunTimeTicks")),
            resume_sec=_ticks_to_sec(ud.get("PlaybackPositionTicks")),
            is_watched=bool(ud.get("Played")),
            rating=_safe_float(ep.get("CommunityRating"), 0.0),
            aired=str(ep.get("PremiereDate") or "")[:10],
            badges=_extract_badges(ep),
            raw=ep,
        )

    def _build_versions(self, item: Dict[str, Any]) -> List[DetailVersion]:
        versions = []  # type: List[DetailVersion]
        sources = item.get("MediaSources")
        if isinstance(sources, list):
            valid_sources = [ms for ms in sources if isinstance(ms, dict)]
            valid_sources.sort(
                key=lambda ms: (
                    extract_source_resolution_tier(ms),
                    _safe_int(ms.get("Bitrate")),
                    _safe_int(ms.get("Size")),
                ),
                reverse=True,
            )
            for ms in valid_sources:
                l1, l2 = self.client.playback.format_media_source_label(ms)
                versions.append(
                    DetailVersion(
                        version_id=str(ms.get("Id") or ""),
                        label=l1,
                        sublabel=l2,
                        badges=_extract_badges({"MediaSources": [ms]}),
                        bitrate=_safe_int(ms.get("Bitrate")),
                        size_bytes=_safe_int(ms.get("Size")),
                        raw=ms,
                    )
                )
        return versions

    def load_versions(self, item_id: str, media_type: str = "movie") -> List[DetailVersion]:
        item = self.client.library.get_item(item_id)
        return self._build_versions(item)

    def load_detail(self, item_id: str, media_type: str) -> DetailMedia:
        next_ep = None
        if media_type == "tvshow":
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                item_fut = pool.submit(self.client.library.get_item, item_id)
                nxt_fut = pool.submit(self.client.library.get_next_up, 1, item_id)
                item = item_fut.result()
                try:
                    nxt_list = nxt_fut.result()
                    if nxt_list:
                        next_ep = self._to_episode(nxt_list[0])
                except EmbyError:
                    next_ep = None
        else:
            item = self.client.library.get_item(item_id)

        art = self.client.images.item_art_dict(item)
        ud = item.get("UserData") if isinstance(item.get("UserData"), dict) else {}

        cast = []  # type: List[DetailCast]
        people = item.get("People")
        if isinstance(people, list):
            for p in people[:24]:
                if not isinstance(p, dict) or not p.get("Name"):
                    continue
                cast.append(
                    DetailCast(
                        person_id=str(p.get("Id") or ""),
                        name=str(p.get("Name") or ""),
                        role=str(p.get("Role") or ""),
                        thumb=self._person_thumb(p),
                        person_type=str(p.get("Type") or "Actor"),
                    )
                )

        versions = self._build_versions(item)

        return DetailMedia(
            item_id=str(item.get("Id") or item_id),
            media_type=media_type,
            title=str(item.get("Name") or ""),
            original_title=str(item.get("OriginalTitle") or ""),
            year=str(item.get("ProductionYear") or ""),
            rating=_safe_float(item.get("CommunityRating"), 0.0),
            mpaa=str(item.get("OfficialRating") or ""),
            overview=str(item.get("Overview") or ""),
            poster=art.get("poster") or art.get("thumb") or "",
            fanart=art.get("fanart") or art.get("landscape") or "",
            clearlogo=art.get("clearlogo") or "",
            runtime_sec=_ticks_to_sec(item.get("RunTimeTicks")),
            resume_sec=_ticks_to_sec(ud.get("PlaybackPositionTicks")),
            is_favorite=bool(ud.get("IsFavorite")),
            is_watched=bool(ud.get("Played")),
            genres=[str(g) for g in (item.get("Genres") or []) if g],
            badges=_extract_badges(item),
            versions=versions,
            cast=cast,
            next_episode=next_ep,
            raw=item,
        )

    def load_seasons(self, series_id: str) -> List[DetailSeason]:
        raw_seasons = self.client.library.get_seasons(series_id)
        out = []  # type: List[DetailSeason]
        for s in raw_seasons:
            art = self.client.images.item_art_dict(s)
            ud = s.get("UserData") if isinstance(s.get("UserData"), dict) else {}
            out.append(
                DetailSeason(
                    season_id=str(s.get("Id") or ""),
                    season_number=_safe_int(s.get("IndexNumber"), 0),
                    title=str(s.get("Name") or ("Season %s" % s.get("IndexNumber", ""))),
                    episode_count=_safe_int(s.get("ChildCount") or s.get("RecursiveItemCount"), 0),
                    unplayed_count=_safe_int(ud.get("UnplayedItemCount"), 0),
                    poster=art.get("poster") or art.get("thumb") or "",
                )
            )
        return out

    def load_episodes(self, series_id: str, season_id: str) -> List[DetailEpisode]:
        res = self.client.library.get_episodes(series_id, season_id=season_id, limit=250)
        return [self._to_episode(ep) for ep in res.get("Items", [])]

    def load_similar(self, item_id: str, limit: int = 12) -> List[DetailMedia]:
        raw_items = self.client.library.get_similar(item_id, limit=limit)
        out = []  # type: List[DetailMedia]
        for it in raw_items:
            art = self.client.images.item_art_dict(it)
            itype = str(it.get("Type") or "")
            out.append(
                DetailMedia(
                    item_id=str(it.get("Id") or ""),
                    media_type="movie" if itype == "Movie" else "tvshow",
                    title=str(it.get("Name") or ""),
                    year=str(it.get("ProductionYear") or ""),
                    poster=art.get("poster") or art.get("thumb") or "",
                    fanart=art.get("fanart") or "",
                )
            )
        return out

    def toggle_favorite(self, item_id: str, current: bool) -> bool:
        target = not current
        self.client.library.mark_favorite(item_id, target)
        return target

    def toggle_watched(self, item_id: str, current: bool) -> bool:
        target = not current
        self.client.library.mark_played(item_id, target)
        return target


class AppContext(object):
    """Per-invocation router context safe under Kodi reuselanguageinvoker."""

    def __init__(self, base_url: str, handle: int, query_string: str):
        self.base_url = base_url
        self.handle = handle
        raw_params = urllib.parse.parse_qs(query_string.lstrip("?"), keep_blank_values=True)
        self.params = {k: v[0] for k, v in raw_params.items() if v}
        self.is_widget = self.params.get("widget", "") in ("1", "true", "yes")
        self.smart_view = SmartViewManager(ADDON_ID)
        self._client = None  # type: Optional[EmbyClient]

    def build_url(self, **kwargs) -> str:
        clean = {k: str(v) for k, v in kwargs.items() if v is not None and v != ""}
        return "%s?%s" % (self.base_url, urllib.parse.urlencode(clean))

    def _current_plugin_url(self) -> str:
        if not self.params:
            return self.base_url
        return "%s?%s" % (self.base_url, urllib.parse.urlencode(self.params))

    def finish_directory(self, content: str, bucket: str, succeeded: bool = True,
                         cache_to_disc: bool = False) -> None:
        if self.handle >= 0:
            xbmcplugin.setContent(self.handle, content)
            xbmcplugin.endOfDirectory(
                self.handle,
                succeeded=succeeded,
                updateListing=False,
                cacheToDisc=cache_to_disc,
            )
        if succeeded and not self.is_widget:
            self.smart_view.apply_view(bucket, folder_path=self._current_plugin_url())

    def get_client(self, interactive: bool = True) -> Optional[EmbyClient]:
        if self._client is not None:
            return self._client

        client = EmbyClient.from_active_state()
        if not client.server_url:
            if not interactive:
                return None
            if self._run_server_setup_wizard():
                client = EmbyClient.from_active_state()
            else:
                return None

        if client.token and client.user_id:
            self._client = client
            return client

        # Try authenticating from settings credentials
        username = config.get_str("username", "").strip()
        password = config.get_str("password", "")
        if not username and interactive:
            kb = xbmcgui.Dialog().input(L(30112), type=xbmcgui.INPUT_ALPHANUM)
            if not kb:
                return None
            username = kb.strip()
            password = xbmcgui.Dialog().input(
                L(30114),
                type=xbmcgui.INPUT_ALPHANUM,
                option=xbmcgui.ALPHANUM_HIDE_INPUT,
            )

        if not username:
            return None

        try:
            auth_res = client.auth.authenticate_by_name(username, password)
            info = {}
            try:
                info = client.auth.get_public_info()
            except EmbyError:
                pass
            state.save_server(
                {
                    "url": client.server_url,
                    "name": info.get("ServerName") or client.server_url,
                    "server_id": auth_res.get("ServerId") or info.get("Id") or "",
                    "username": username,
                    "user_id": client.user_id,
                    "token": client.token,
                    "verify_ssl": config.get_verify_ssl(),
                    "timeout": config.get_timeout(),
                },
                make_active=True,
            )
            self._client = client
            return client
        except AuthError as exc:
            if interactive:
                xbmcgui.Dialog().ok(L(30001), L(30901, str(exc)))
            return None
        except EmbyError as exc:
            if interactive:
                xbmcgui.Dialog().ok(L(30001), L(30902, str(exc)))
            return None

    # ------------------------------------------------------------------
    # Item builders
    # ------------------------------------------------------------------

    def _add_dir_item(self, label: str, url: str, art: Optional[Dict[str, str]] = None,
                      special_sort: str = "", plot: str = "") -> None:
        li = xbmcgui.ListItem(label=label)
        if art:
            li.setArt(art)
        if plot:
            li.getVideoInfoTag().setPlot(plot)
        if special_sort:
            li.setProperty("SpecialSort", special_sort)
        xbmcplugin.addDirectoryItem(self.handle, url, li, isFolder=True)

    def _add_action_item(self, label: str, url: str, art: Optional[Dict[str, str]] = None,
                         special_sort: str = "", plot: str = "") -> None:
        li = xbmcgui.ListItem(label=label)
        if art:
            li.setArt(art)
        if plot:
            li.getVideoInfoTag().setPlot(plot)
        if special_sort:
            li.setProperty("SpecialSort", special_sort)
        xbmcplugin.addDirectoryItem(self.handle, url, li, isFolder=False)

    def _add_media_item(self, client: EmbyClient, item: Dict[str, Any]) -> None:
        item_id = str(item.get("Id") or "")
        if not item_id:
            return
        itype = str(item.get("Type") or "")
        name = str(item.get("Name") or "")
        if itype == "Episode":
            snum = _safe_int(item.get("ParentIndexNumber"), 0)
            enum = _safe_int(item.get("IndexNumber"), 0)
            series = str(item.get("SeriesName") or "")
            code = "S%02dE%02d" % (snum, enum) if (snum or enum) else ""
            if series and code:
                label = "%s · %s %s" % (series, code, name)
            elif code:
                label = "%s · %s" % (code, name)
            else:
                label = name
        else:
            label = name

        li = xbmcgui.ListItem(label=label)
        art = client.images.item_art_dict(item, list_mode=True)
        if art:
            li.setArt(art)
        _populate_video_info(li, item)

        if itype in ("Series", "Movie"):
            _cache_detail_seed(
                item_id,
                {
                    "title": name,
                    "year": str(item.get("ProductionYear") or ""),
                    "rating": _safe_float(item.get("CommunityRating"), 0.0),
                    "overview": str(item.get("Overview") or ""),
                    "poster": art.get("poster") or art.get("thumb") or "",
                    "fanart": art.get("fanart") or art.get("poster") or "",
                },
            )

        ud = item.get("UserData") if isinstance(item.get("UserData"), dict) else {}
        is_fav = bool(ud.get("IsFavorite"))
        is_played = bool(ud.get("Played"))

        ctx = []  # type: List[Tuple[str, str]]
        if itype in ("Movie", "Episode", "Video", "MusicVideo"):
            ctx.append((
                L(30314),
                "PlayMedia(%s)" % self.build_url(action="play", item_id=item_id, force_pick="1"),
            ))
        if itype in ("Movie", "Series"):
            ctx.append((
                L(30513),
                "Container.Update(%s)" % self.build_url(action="similar", item_id=item_id),
            ))
        if itype == "Episode" and item.get("SeriesId"):
            ctx.append((
                L(30315),
                "RunPlugin(%s)" % self.build_url(action="show_detail", item_id=item.get("SeriesId")),
            ))
        ctx.append((
            L(30312) if is_fav else L(30311),
            "RunPlugin(%s)" % self.build_url(
                action="toggle_favorite", item_id=item_id, state="0" if is_fav else "1"
            ),
        ))
        ctx.append((
            L(30310) if is_played else L(30309),
            "RunPlugin(%s)" % self.build_url(
                action="toggle_watched", item_id=item_id, state="0" if is_played else "1"
            ),
        ))
        if ctx:
            li.addContextMenuItems(ctx)

        detail_mode = config.get_int("detail_mode", 0)

        if itype == "Series":
            if detail_mode == 0 and not self.is_widget:
                url = self.build_url(action="show_detail", item_id=item_id)
                xbmcplugin.addDirectoryItem(self.handle, url, li, isFolder=False)
            else:
                url = self.build_url(action="seasons", series_id=item_id)
                xbmcplugin.addDirectoryItem(self.handle, url, li, isFolder=True)
        elif itype == "Season":
            url = self.build_url(
                action="episodes",
                series_id=item.get("SeriesId") or "",
                season_id=item_id,
            )
            xbmcplugin.addDirectoryItem(self.handle, url, li, isFolder=True)
        elif itype in ("BoxSet", "Folder", "CollectionFolder"):
            url = self.build_url(action="library", parent_id=item_id, title=name)
            xbmcplugin.addDirectoryItem(self.handle, url, li, isFolder=True)
        elif itype == "Movie" and detail_mode == 0 and not self.is_widget:
            url = self.build_url(action="movie_detail", item_id=item_id)
            xbmcplugin.addDirectoryItem(self.handle, url, li, isFolder=False)
        else:
            li.setProperty("IsPlayable", "true")
            url = self.build_url(action="play", item_id=item_id)
            xbmcplugin.addDirectoryItem(self.handle, url, li, isFolder=False)

    # ------------------------------------------------------------------
    # Routes
    # ------------------------------------------------------------------

    def route_home(self) -> None:
        client = self.get_client(interactive=not self.is_widget)
        if client is None:
            self._add_action_item(
                L(30307),
                self.build_url(action="servers"),
                art=tile_art("servers"),
            )
            self.finish_directory("files", "home")
            return

        self._add_dir_item(L(30301), self.build_url(action="continue"), art=tile_art("continue"))
        self._add_dir_item(L(30302), self.build_url(action="next_up"), art=tile_art("nextup"))
        self._add_dir_item(L(30303), self.build_url(action="latest"), art=tile_art("latest"))
        self._add_dir_item(L(30304), self.build_url(action="favorites"), art=tile_art("favorites"))

        try:
            views = client.library.get_user_views()
        except EmbyError as exc:
            log("Failed to fetch user views: %s" % exc)
            views = []

        home_fanart = os.path.join(addon().getAddonInfo("path"), "fanart.jpg")
        for view in views:
            vid = str(view.get("Id") or "")
            vname = str(view.get("Name") or "")
            ctype = str(view.get("CollectionType") or "").lower()
            if not vid:
                continue
            vtags = view.get("ImageTags") if isinstance(view.get("ImageTags"), dict) else {}
            if vtags.get("Primary"):
                vimg = client.images.primary(vid, tag=vtags.get("Primary"), max_width=360)
                art = {
                    "icon": vimg,
                    "thumb": vimg,
                    "poster": vimg,
                    "fanart": home_fanart,
                }
            else:
                art = tile_art("libraries")
            self._add_dir_item(
                vname,
                self.build_url(action="library", parent_id=vid, collection_type=ctype, title=vname),
                art=art,
            )

        self._add_dir_item(L(30306), self.build_url(action="search"), art=tile_art("search"))
        self._add_action_item(L(30307), self.build_url(action="servers"), art=tile_art("servers"))
        self._add_action_item(
            L(30308),
            self.build_url(action="open_settings"),
            art=tile_art("settings"),
        )
        self.finish_directory("files", "home")

    def route_continue(self) -> None:
        client = self.get_client(interactive=not self.is_widget)
        if not client:
            self.finish_directory("videos", "media", succeeded=False)
            return
        limit = _safe_int(self.params.get("limit"), config.get_page_size())
        items = client.library.get_resume(limit=limit)
        for it in items:
            self._add_media_item(client, it)
        self.finish_directory("videos", "media")

    def route_next_up(self) -> None:
        client = self.get_client(interactive=not self.is_widget)
        if not client:
            self.finish_directory("episodes", "episodes", succeeded=False)
            return
        limit = _safe_int(self.params.get("limit"), config.get_page_size())
        items = client.library.get_next_up(limit=limit)
        for it in items:
            self._add_media_item(client, it)
        self.finish_directory("episodes", "episodes")

    def route_latest(self) -> None:
        client = self.get_client(interactive=not self.is_widget)
        if not client:
            self.finish_directory("videos", "media", succeeded=False)
            return
        limit = _safe_int(self.params.get("limit"), config.get_page_size())
        parent_id = self.params.get("parent_id") or None
        itype = self.params.get("type") or None
        items = client.library.get_latest(parent_id=parent_id, limit=limit, include_item_types=itype)
        for it in items:
            self._add_media_item(client, it)
        content = "tvshows" if itype == "Series" else ("movies" if itype == "Movie" else "videos")
        self.finish_directory(content, "media")

    def route_favorites(self) -> None:
        client = self.get_client(interactive=not self.is_widget)
        if not client:
            self.finish_directory("videos", "media", succeeded=False)
            return
        limit = _safe_int(self.params.get("limit"), config.get_page_size())
        res = client.library.get_items(
            filters="IsFavorite",
            include_item_types="Movie,Series,Episode",
            recursive=True,
            sort_by="SortName",
            sort_order="Ascending",
            limit=limit,
        )
        for it in res.get("Items", []):
            self._add_media_item(client, it)
        self.finish_directory("videos", "media")

    def route_library(self) -> None:
        client = self.get_client(interactive=not self.is_widget)
        if not client:
            self.finish_directory("videos", "media", succeeded=False)
            return

        parent_id = self.params.get("parent_id", "")
        ctype = self.params.get("collection_type", "").lower()
        page_size = max(1, _safe_int(self.params.get("limit"), config.get_page_size()))
        if self.is_widget:
            loaded = page_size
        else:
            loaded = _safe_int(self.params.get("loaded"), page_size)
            loaded = max(page_size, min(_MAX_INFINITE_LOADED, loaded))

        fstate = FilterState.from_params(
            self.params,
            default_sort_idx=config.get_int("sort_by", 0),
            default_desc=config.get_bool("sort_desc", True),
        )

        include_types = None
        content = "videos"
        bucket = "media"
        if ctype == "movies":
            include_types = "Movie"
            content = "movies"
        elif ctype == "tvshows":
            include_types = "Series"
            content = "tvshows"

        # Top Filter & Sort Bar (skipped in widget=1 mode for clean skin widgets!)
        if not self.is_widget:
            filter_url = self.build_url(
                action="filter",
                parent_id=parent_id,
                collection_type=ctype,
                **fstate.to_params()
            )
            li = xbmcgui.ListItem(label=fstate.summary_label())
            li.setProperty("SpecialSort", "top")
            li.setArt(tile_art("libraries"))
            xbmcplugin.addDirectoryItem(self.handle, filter_url, li, isFolder=False)

        emby_q = fstate.to_emby_query()
        all_items = []  # type: List[Dict[str, Any]]
        seen_ids = set()
        total = 0
        offset = 0
        while offset < loaded:
            chunk_limit = min(page_size, loaded - offset)
            res = client.library.get_items(
                parent_id=parent_id or None,
                include_item_types=include_types,
                recursive=True,
                sort_by=emby_q.get("SortBy", "DateCreated"),
                sort_order=emby_q.get("SortOrder", "Descending"),
                filters=emby_q.get("Filters"),
                genres=emby_q.get("Genres"),
                years=emby_q.get("Years"),
                name_starts_with=emby_q.get("NameStartsWith"),
                name_less_than=emby_q.get("NameLessThan"),
                start_index=offset,
                limit=chunk_limit,
            )
            batch = res.get("Items", [])
            if offset == 0:
                total = _safe_int(res.get("TotalRecordCount"), len(batch))
            else:
                total = max(total, _safe_int(res.get("TotalRecordCount"), 0))
            if not batch:
                break
            for it in batch:
                iid = str(it.get("Id") or "")
                if iid:
                    if iid in seen_ids:
                        continue
                    seen_ids.add(iid)
                all_items.append(it)
            offset += len(batch)
            if len(batch) < chunk_limit:
                break

        # Apply client-side A-Z filter if requested
        if fstate.starts_with:
            az = fstate.starts_with.upper()
            if az == "#":
                all_items = [
                    it for it in all_items
                    if not (str(it.get("Name") or "")[:1].isalpha())
                ]
            else:
                all_items = [
                    it for it in all_items
                    if str(it.get("Name") or "").upper().startswith(az)
                ]

        for it in all_items:
            self._add_media_item(client, it)

        # Infinite scroll bottom sentinel (never an isFolder=True next-page directory)
        if not self.is_widget and len(all_items) > 0 and len(all_items) < total and len(all_items) < _MAX_INFINITE_LOADED:
            next_loaded = min(_MAX_INFINITE_LOADED, len(all_items) + page_size)
            next_url = self.build_url(
                action="library",
                parent_id=parent_id,
                collection_type=ctype,
                loaded=str(next_loaded),
                **fstate.to_params()
            )
            # 0-based focus index of first newly loaded item (index 0 is top FilterBar)
            focus_index = len(all_items) + 1
            action_url = self.build_url(
                action="load_more",
                target_url=next_url,
                focus_pos=str(focus_index),
            )
            li_more = xbmcgui.ListItem(
                label=L(30320, len(all_items) + 1, min(total, len(all_items) + page_size), total)
            )
            li_more.setProperty("SpecialSort", "bottom")
            li_more.setProperty("embykodi.load_more_url", next_url)
            li_more.setProperty("embykodi.load_more_focus", str(focus_index))
            xbmcplugin.addDirectoryItem(self.handle, action_url, li_more, isFolder=False)

        self.finish_directory(content, bucket)

    def route_load_more(self) -> None:
        target_url = self.params.get("target_url", "")
        focus_pos = self.params.get("focus_pos", "")
        if not target_url:
            return
        if focus_pos != "":
            xbmcgui.Window(10000).setProperty("embykodi.pending_focus_pos", str(focus_pos))
        xbmc.executebuiltin('Container.Update("%s", replace)' % target_url)

    def route_filter(self) -> None:
        client = self.get_client(interactive=True)
        if not client:
            return
        parent_id = self.params.get("parent_id", "")
        ctype = self.params.get("collection_type", "")
        current = FilterState.from_params(
            self.params,
            default_sort_idx=config.get_int("sort_by", 0),
            default_desc=config.get_bool("sort_desc", True),
        )
        genres = []
        years = []
        try:
            raw_g = client.library.get_genres(parent_id=parent_id or None)
            genres = [str(g.get("Name")) for g in raw_g if isinstance(g, dict) and g.get("Name")]
        except EmbyError:
            pass
        try:
            years = [str(y) for y in client.library.get_years(parent_id=parent_id or None)]
        except EmbyError:
            pass

        updated = FilterBar.open_dialog(current, genres=genres, years=years)
        if updated is None:
            return

        target_url = self.build_url(
            action="library",
            parent_id=parent_id,
            collection_type=ctype,
            **updated.to_params()
        )
        xbmc.executebuiltin('Container.Update("%s", replace)' % target_url)

    def route_seasons(self) -> None:
        client = self.get_client(interactive=not self.is_widget)
        if not client:
            self.finish_directory("seasons", "media", succeeded=False)
            return
        series_id = self.params.get("series_id", "")
        seasons = client.library.get_seasons(series_id)

        # Single-season auto-skip when detail_mode == 1
        detail_mode = config.get_int("detail_mode", 0)
        regular = [s for s in seasons if _safe_int(s.get("IndexNumber"), 0) > 0]
        if detail_mode == 1 and len(regular) == 1 and not self.is_widget:
            self.params["season_id"] = str(regular[0].get("Id") or "")
            self.route_episodes()
            return

        for s in seasons:
            self._add_media_item(client, s)
        self.finish_directory("seasons", "media")

    def route_episodes(self) -> None:
        client = self.get_client(interactive=not self.is_widget)
        if not client:
            self.finish_directory("episodes", "episodes", succeeded=False)
            return
        series_id = self.params.get("series_id", "")
        season_id = self.params.get("season_id") or None
        res = client.library.get_episodes(series_id, season_id=season_id, limit=250)
        for ep in res.get("Items", []):
            self._add_media_item(client, ep)
        self.finish_directory("episodes", "episodes")

    def route_show_detail(self) -> None:
        client = self.get_client(interactive=True)
        if not client:
            return
        item_id = self.params.get("item_id", "")
        season_id = self.params.get("season_id", "")
        if not item_id:
            return
        provider = EmbyDetailAdapter(client)
        seed = _get_detail_seed(item_id, "tvshow", fallback_title=self.params.get("title", ""))
        dlg = ShowDetailDialog(
            "EmbyShowDetail.xml",
            addon().getAddonInfo("path"),
            "Default",
            "1080i",
            provider=provider,
            item_id=item_id,
            season_id=season_id,
            seed=seed,
        )
        dlg.doModal()
        res = dlg.result
        del dlg
        if res:
            self._handle_dialog_result(client, res)

    def route_movie_detail(self) -> None:
        client = self.get_client(interactive=True)
        if not client:
            return
        item_id = self.params.get("item_id", "")
        if not item_id:
            return
        provider = EmbyDetailAdapter(client)
        seed = _get_detail_seed(item_id, "movie", fallback_title=self.params.get("title", ""))
        dlg = MovieDetailDialog(
            "EmbyMovieDetail.xml",
            addon().getAddonInfo("path"),
            "Default",
            "1080i",
            provider=provider,
            item_id=item_id,
            seed=seed,
        )
        dlg.doModal()
        res = dlg.result
        del dlg
        if res:
            self._handle_dialog_result(client, res)

    def _handle_dialog_result(self, client: EmbyClient, res: Dict[str, Any]) -> None:
        act = res.get("action")
        if act == "play":
            self._play_item(
                client,
                item_id=str(res.get("item_id") or ""),
                media_source_id=str(res.get("media_source_id") or "") or None,
                force_pick=bool(res.get("force_pick")),
                direct_player=True,
            )
        elif act == "person":
            url = self.build_url(
                action="person",
                person_id=res.get("person_id", ""),
                title=res.get("person_name", ""),
            )
            xbmc.executebuiltin('Container.Update("%s")' % url)
        elif act == "movie_detail":
            self.params["item_id"] = str(res.get("item_id") or "")
            self.route_movie_detail()
        elif act == "show_detail":
            self.params["item_id"] = str(res.get("item_id") or "")
            self.params.pop("season_id", None)
            self.route_show_detail()

    def route_person(self) -> None:
        client = self.get_client(interactive=not self.is_widget)
        if not client:
            self.finish_directory("videos", "media", succeeded=False)
            return
        pid = self.params.get("person_id", "")
        res = client.library.get_items(
            person_ids=pid,
            include_item_types="Movie,Series",
            recursive=True,
            sort_by="PremiereDate",
            sort_order="Descending",
            limit=config.get_page_size(),
        )
        for it in res.get("Items", []):
            self._add_media_item(client, it)
        self.finish_directory("videos", "media")

    def route_similar(self) -> None:
        client = self.get_client(interactive=not self.is_widget)
        if not client:
            self.finish_directory("videos", "media", succeeded=False)
            return
        item_id = self.params.get("item_id", "")
        items = client.library.get_similar(item_id, limit=24)
        for it in items:
            self._add_media_item(client, it)
        self.finish_directory("videos", "media")

    def route_search(self) -> None:
        self._add_dir_item(
            "[B]%s[/B]" % L(30325),
            self.build_url(action="search_query", prompt="1"),
            art=tile_art("search"),
            special_sort="top",
        )
        history = state.get_search_history(limit=20)
        for term in history:
            self._add_dir_item(
                term,
                self.build_url(action="search_query", q=term),
                art=tile_art("search"),
            )
        if history:
            self._add_action_item(
                L(30326),
                self.build_url(action="search_clear"),
                special_sort="bottom",
            )
        self.finish_directory("files", "media")

    def route_search_query(self) -> None:
        client = self.get_client(interactive=True)
        if not client:
            self.finish_directory("videos", "media", succeeded=False)
            return
        term = self.params.get("q", "").strip()
        if not term:
            term = (xbmcgui.Dialog().input(L(30325), type=xbmcgui.INPUT_ALPHANUM) or "").strip()
        if not term:
            self.finish_directory("videos", "media", succeeded=False)
            return
        state.add_search_history(term)
        results = client.library.search_hints(term, limit=config.get_page_size())
        for it in results:
            # SearchHints may use ItemId instead of Id
            if "Id" not in it and it.get("ItemId"):
                it = dict(it)
                it["Id"] = it["ItemId"]
            self._add_media_item(client, it)
        self.finish_directory("videos", "media")

    def route_search_clear(self) -> None:
        state.clear_search_history()
        xbmcgui.Dialog().notification(L(30001), L(30327), xbmcgui.NOTIFICATION_INFO, 2000)
        xbmc.executebuiltin("Container.Refresh")

    # ------------------------------------------------------------------
    # Playback
    # ------------------------------------------------------------------

    def route_play(self) -> None:
        client = self.get_client(interactive=True)
        if not client:
            if self.handle >= 0:
                xbmcplugin.setResolvedUrl(self.handle, False, xbmcgui.ListItem())
            return
        item_id = self.params.get("item_id", "")
        msid = self.params.get("media_source_id") or None
        force_pick = self.params.get("force_pick", "") in ("1", "true")
        self._play_item(
            client,
            item_id=item_id,
            media_source_id=msid,
            force_pick=force_pick,
            direct_player=(self.handle < 0),
        )

    def _play_item(
        self,
        client: EmbyClient,
        item_id: str,
        media_source_id: Optional[str] = None,
        force_pick: bool = False,
        direct_player: bool = False,
    ) -> None:
        if not item_id:
            if not direct_player and self.handle >= 0:
                xbmcplugin.setResolvedUrl(self.handle, False, xbmcgui.ListItem())
            return

        try:
            item = client.library.get_item(item_id)
        except EmbyError as exc:
            xbmcgui.Dialog().notification(L(30001), str(exc), xbmcgui.NOTIFICATION_ERROR, 3500)
            if not direct_player and self.handle >= 0:
                xbmcplugin.setResolvedUrl(self.handle, False, xbmcgui.ListItem())
            return

        sources = item.get("MediaSources") if isinstance(item.get("MediaSources"), list) else []
        ask_version = config.get_bool("ask_version", False)
        is_episode = str(item.get("Type") or "") == "Episode"
        series_id = str(item.get("SeriesId") or "")
        chosen_source = None

        if not media_source_id and sources:
            if force_pick:
                def _picker(valid_sources, labels):
                    opts = [xbmcgui.ListItem(label=l1, label2=l2) for l1, l2 in labels]
                    idx = xbmcgui.Dialog().select(L(30314), opts, useDetails=True)
                    return idx if idx >= 0 else None

                chosen_source = client.playback.select_media_source(
                    sources, auto_pick=False, picker_fn=_picker
                )
                if chosen_source is None:
                    if not direct_player and self.handle >= 0:
                        xbmcplugin.setResolvedUrl(self.handle, False, xbmcgui.ListItem())
                    return
                media_source_id = str(chosen_source.get("Id") or "") or None
            elif direct_player:
                pref_res = state.get_series_pref_resolution(series_id) if is_episode else 0
                chosen_source = select_version_by_resolution_fallback(
                    sources, preferred_resolution=pref_res
                )
                if chosen_source is not None:
                    media_source_id = str(chosen_source.get("Id") or "") or None
            elif is_episode and len(sources) > 1:
                pref_res = state.get_series_pref_resolution(series_id)
                if pref_res > 0:
                    chosen_source = select_version_by_resolution_fallback(
                        sources, preferred_resolution=pref_res
                    )
                    if chosen_source is not None:
                        media_source_id = str(chosen_source.get("Id") or "") or None
                elif ask_version:
                    def _picker(valid_sources, labels):
                        opts = [xbmcgui.ListItem(label=l1, label2=l2) for l1, l2 in labels]
                        idx = xbmcgui.Dialog().select(L(30314), opts, useDetails=True)
                        return idx if idx >= 0 else None

                    chosen_source = client.playback.select_media_source(
                        sources, auto_pick=False, picker_fn=_picker
                    )
                    if chosen_source is None:
                        if not direct_player and self.handle >= 0:
                            xbmcplugin.setResolvedUrl(self.handle, False, xbmcgui.ListItem())
                        return
                    media_source_id = str(chosen_source.get("Id") or "") or None
                else:
                    chosen_source = select_version_by_resolution_fallback(
                        sources, preferred_resolution=0
                    )
                    if chosen_source is not None:
                        media_source_id = str(chosen_source.get("Id") or "") or None
            elif ask_version and len(sources) > 1:
                def _picker(valid_sources, labels):
                    opts = [xbmcgui.ListItem(label=l1, label2=l2) for l1, l2 in labels]
                    idx = xbmcgui.Dialog().select(L(30314), opts, useDetails=True)
                    return idx if idx >= 0 else None

                chosen_source = client.playback.select_media_source(
                    sources, auto_pick=False, picker_fn=_picker
                )
                if chosen_source is None:
                    if not direct_player and self.handle >= 0:
                        xbmcplugin.setResolvedUrl(self.handle, False, xbmcgui.ListItem())
                    return
                media_source_id = str(chosen_source.get("Id") or "") or None
            else:
                chosen_source = select_version_by_resolution_fallback(
                    sources, preferred_resolution=0
                )
                if chosen_source is not None:
                    media_source_id = str(chosen_source.get("Id") or "") or None

        if is_episode and sources:
            if chosen_source is None:
                if media_source_id:
                    chosen_source = next(
                        (s for s in sources if isinstance(s, dict) and str(s.get("Id")) == str(media_source_id)),
                        None,
                    )
                if chosen_source is None:
                    chosen_source = next((s for s in sources if isinstance(s, dict)), None)
            if chosen_source is not None:
                res_tier = extract_source_resolution_tier(chosen_source)
                if res_tier > 0:
                    state.save_series_pref_resolution(series_id, res_tier)

        try:
            stream = client.playback.resolve_stream(
                item_id=item_id,
                media_source_id=media_source_id,
                item=item,
            )
        except EmbyError as exc:
            xbmcgui.Dialog().notification(L(30001), str(exc), xbmcgui.NOTIFICATION_ERROR, 3500)
            if not direct_player and self.handle >= 0:
                xbmcplugin.setResolvedUrl(self.handle, False, xbmcgui.ListItem())
            return

        play_url = stream["url"]
        li = xbmcgui.ListItem(label=str(item.get("Name") or ""), path=play_url)
        art = client.images.item_art_dict(item)
        if art:
            li.setArt(art)
        _populate_video_info(li, item)

        if config.get_bool("auto_load_external_sub", True) and stream.get("subtitles"):
            li.setSubtitles(stream["subtitles"])

        # Publish handshake session for service.py
        handshake = {
            "token_ts": time.time(),
            "server": client.server_url,
            "item_id": str(item_id),
            "media_source_id": str(stream.get("media_source_id") or ""),
            "play_session_id": str(stream.get("play_session_id") or ""),
            "play_method": str(stream.get("play_method") or "DirectPlay"),
            "expected_url": play_url,
            "duration_sec": float(stream.get("duration_sec") or 0.0),
            "resume_sec": float(stream.get("resume_sec") or 0.0),
            "intro_range": list(stream["intro_range"]) if stream.get("intro_range") else None,
        }
        xbmcgui.Window(10000).setProperty(PLAY_SESSION_PROP, json.dumps(handshake))

        if direct_player or self.handle < 0:
            xbmc.Player().play(play_url, li)
        else:
            xbmcplugin.setResolvedUrl(self.handle, True, li)

    # ------------------------------------------------------------------
    # Multi-server & settings actions
    # ------------------------------------------------------------------

    def _run_server_setup_wizard(self) -> bool:
        dlg = xbmcgui.Dialog()
        url = dlg.input(L(30110), defaultt=config.get_str("server", ""))
        if not url:
            return False
        url = config.normalize_server_url(url)
        username = dlg.input(L(30112), defaultt=config.get_str("username", ""))
        if not username:
            return False
        password = dlg.input(
            L(30114),
            type=xbmcgui.INPUT_ALPHANUM,
            option=xbmcgui.ALPHANUM_HIDE_INPUT,
        )
        client = EmbyClient(
            server_url=url,
            device_id=config.get_device_id(),
            verify_ssl=config.get_verify_ssl(),
            timeout=config.get_timeout(),
        )
        try:
            auth_res = client.auth.authenticate_by_name(username, password)
            info = {}
            try:
                info = client.auth.get_public_info()
            except EmbyError:
                pass
            state.save_server(
                {
                    "url": client.server_url,
                    "name": info.get("ServerName") or client.server_url,
                    "server_id": auth_res.get("ServerId") or info.get("Id") or "",
                    "username": username,
                    "user_id": client.user_id,
                    "token": client.token,
                    "verify_ssl": config.get_verify_ssl(),
                    "timeout": config.get_timeout(),
                },
                make_active=True,
            )
            config.set_str("server", client.server_url)
            config.set_str("username", username)
            dlg.notification(
                L(30001),
                L(30903, info.get("ServerName") or client.server_url, info.get("Version") or ""),
                xbmcgui.NOTIFICATION_INFO,
                3000,
            )
            return True
        except EmbyError as exc:
            dlg.ok(L(30001), L(30902, str(exc)))
            return False

    def route_servers(self) -> None:
        dlg = xbmcgui.Dialog()
        servers = state.list_servers()
        active = state.get_active_server()
        active_id = active.get("id") if active else ""

        options = [L(30330)]
        for srv in servers:
            mark = "★ " if srv.get("id") == active_id else "   "
            label = "%s%s (%s)" % (
                mark,
                srv.get("name") or srv.get("url") or "",
                srv.get("username") or "",
            )
            options.append(label)
        if servers:
            options.append(L(30331))

        idx = dlg.select(L(30307), options)
        if idx < 0:
            return
        if idx == 0:
            if self._run_server_setup_wizard():
                xbmc.executebuiltin("Container.Refresh")
            return
        if servers and idx == len(options) - 1:
            del_labels = [
                "%s (%s)" % (s.get("name") or s.get("url"), s.get("username") or "")
                for s in servers
            ]
            del_idx = dlg.select(L(30331), del_labels)
            if 0 <= del_idx < len(servers):
                state.delete_server(servers[del_idx].get("id"))
                dlg.notification(L(30001), L(30332), xbmcgui.NOTIFICATION_INFO, 2500)
                xbmc.executebuiltin("Container.Refresh")
            return

        chosen = servers[idx - 1]
        state.set_active_server(chosen.get("id"))
        config.set_str("server", chosen.get("url") or "")
        config.set_str("username", chosen.get("username") or "")
        dlg.notification(
            L(30001),
            L(30333, chosen.get("name") or chosen.get("url") or ""),
            xbmcgui.NOTIFICATION_INFO,
            2500,
        )
        xbmc.executebuiltin("Container.Refresh")

    def route_test_connection(self) -> None:
        dlg = xbmcgui.Dialog()
        client = self.get_client(interactive=True)
        if not client:
            return
        try:
            info = client.auth.get_public_info()
            valid = client.auth.validate_session()
            if valid:
                dlg.ok(
                    L(30120),
                    L(30903, info.get("ServerName") or client.server_url, info.get("Version") or ""),
                )
            else:
                dlg.ok(L(30120), L(30901, "401"))
        except NetworkError as exc:
            dlg.ok(L(30120), L(30905, str(exc)))
        except EmbyError as exc:
            dlg.ok(L(30120), L(30902, str(exc)))

    def route_clear_cache(self) -> None:
        clear_emby_cache()
        state.clear_active_token()
        state.clear_search_history()
        xbmcgui.Window(10000).clearProperty(REOPEN_DETAIL_PROP)
        xbmcgui.Dialog().notification(L(30001), L(30906), xbmcgui.NOTIFICATION_INFO, 2500)

    def route_toggle_favorite(self) -> None:
        client = self.get_client(interactive=True)
        if not client:
            return
        item_id = self.params.get("item_id", "")
        target = self.params.get("state", "1") == "1"
        if item_id:
            try:
                client.library.mark_favorite(item_id, target)
                xbmc.executebuiltin("Container.Refresh")
            except EmbyError as exc:
                xbmcgui.Dialog().notification(L(30001), str(exc), xbmcgui.NOTIFICATION_ERROR, 3000)

    def route_toggle_watched(self) -> None:
        client = self.get_client(interactive=True)
        if not client:
            return
        item_id = self.params.get("item_id", "")
        target = self.params.get("state", "1") == "1"
        if item_id:
            try:
                client.library.mark_played(item_id, target)
                xbmc.executebuiltin("Container.Refresh")
            except EmbyError as exc:
                xbmcgui.Dialog().notification(L(30001), str(exc), xbmcgui.NOTIFICATION_ERROR, 3000)

    def dispatch(self) -> None:
        action = self.params.get("action", "") or "home"
        routes = {
            "home": self.route_home,
            "continue": self.route_continue,
            "next_up": self.route_next_up,
            "latest": self.route_latest,
            "favorites": self.route_favorites,
            "library": self.route_library,
            "load_more": self.route_load_more,
            "filter": self.route_filter,
            "seasons": self.route_seasons,
            "episodes": self.route_episodes,
            "show_detail": self.route_show_detail,
            "movie_detail": self.route_movie_detail,
            "person": self.route_person,
            "similar": self.route_similar,
            "search": self.route_search,
            "search_query": self.route_search_query,
            "search_clear": self.route_search_clear,
            "play": self.route_play,
            "servers": self.route_servers,
            "test_connection": self.route_test_connection,
            "clear_cache": self.route_clear_cache,
            "toggle_favorite": self.route_toggle_favorite,
            "toggle_watched": self.route_toggle_watched,
            "smart_view_info": self.smart_view.show_summary_dialog,
            "smart_view_reset": self.smart_view.prompt_reset_dialog,
            "open_settings": lambda: addon().openSettings(),
        }
        handler = routes.get(action, self.route_home)
        try:
            handler()
        except AuthError as exc:
            state.clear_active_token()
            log("AuthError in route %s: %s" % (action, exc))
            if not self.is_widget:
                xbmcgui.Dialog().notification(L(30001), L(30901, str(exc)), xbmcgui.NOTIFICATION_ERROR, 3500)
            if self.handle >= 0:
                if action == "play":
                    xbmcplugin.setResolvedUrl(self.handle, False, xbmcgui.ListItem())
                else:
                    xbmcplugin.endOfDirectory(self.handle, succeeded=False)
        except EmbyError as exc:
            log("EmbyError in route %s: %s" % (action, exc))
            if not self.is_widget:
                xbmcgui.Dialog().notification(L(30001), L(30902, str(exc)), xbmcgui.NOTIFICATION_ERROR, 3500)
            if self.handle >= 0:
                if action == "play":
                    xbmcplugin.setResolvedUrl(self.handle, False, xbmcgui.ListItem())
                else:
                    xbmcplugin.endOfDirectory(self.handle, succeeded=False)


def main() -> None:
    base_url = sys.argv[0] if len(sys.argv) > 0 else ("plugin://%s/" % ADDON_ID)
    handle = int(sys.argv[1]) if len(sys.argv) > 1 else -1
    query = sys.argv[2] if len(sys.argv) > 2 else ""
    ctx = AppContext(base_url, handle, query)
    ctx.dispatch()


if __name__ == "__main__":
    main()
