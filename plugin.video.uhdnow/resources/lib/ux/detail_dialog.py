# -*- coding: utf-8 -*-
"""Unified cinema-style WindowXMLDialog detail pages for UHDNow TV Shows and Movies.

Lifecycle & In-Dialog Version Selection rules:
  1. Clicking "Switch Version" on EITHER MovieDetailDialog or ShowDetailDialog
     NEVER closes the detail dialog. It loads versions on demand via
     `provider.load_versions(target_id, media_type)`, opens
     `xbmcgui.Dialog().select(..., useDetails=True)` directly on top of the
     detail window (even if only 1 version exists), stores the selected
     `asset_id`, updates the version button label, and keeps the detail page open.
  2. Before triggering playback, dialogs store reopen metadata in
     `REOPEN_DETAIL_PROP` (when enabled), set `self.result`, and call
     `self.close()`. The caller invokes `xbmc.Player().play(...)` after
     `doModal()` returns so Kodi never plays video behind an open modal dialog.
"""
import json
import threading
import time
from typing import Any, Dict, List, Optional

try:
    import xbmcgui
except ImportError:
    xbmcgui = None

from resources.lib import config
from resources.lib import state
from resources.lib.constants import REOPEN_DETAIL_PROP
from resources.lib.i18n import L, log
from resources.lib.playback import normalize_resolution_tier
from resources.lib.ux.models import (
    DetailCast,
    DetailEpisode,
    DetailMedia,
    DetailProvider,
    DetailSeason,
    DetailVersion,
)

ACTION_PREVIOUS_MENU = 10
ACTION_NAV_BACK = 92
ACTION_MOVE_LEFT = 1
ACTION_MOVE_RIGHT = 2
ACTION_MOVE_UP = 3
ACTION_MOVE_DOWN = 4

CTRL_SEASONS = 1001
CTRL_EPISODES = 1002
CTRL_CAST = 1003
CTRL_SIMILAR = 1004

BTN_PLAY = 2001
BTN_SHOW_FAV = 2002
BTN_SHOW_WATCHED = 2003
BTN_SHOW_VERSION = 2004

BTN_MOVIE_VERSION = 2002
BTN_MOVIE_FAV = 2003
BTN_MOVIE_WATCHED = 2004


def _set_reopen_state(media_type: str, item_id: str, season_id: str = "") -> None:
    if not config.get_bool("reopen_detail_after_play", True):
        return
    payload = {
        "media_type": media_type,
        "item_id": str(item_id),
        "season_id": str(season_id or ""),
        "ts": time.time(),
    }
    xbmcgui.Window(10000).setProperty(REOPEN_DETAIL_PROP, json.dumps(payload))


def _clear_reopen_state() -> None:
    xbmcgui.Window(10000).clearProperty(REOPEN_DETAIL_PROP)


def _format_meta_line(media: DetailMedia) -> str:
    parts = []  # type: List[str]
    if media.year:
        parts.append(str(media.year))
    if media.rating and media.rating > 0:
        parts.append("★ %.1f" % media.rating)
    if media.mpaa:
        parts.append(media.mpaa)
    if media.runtime_label:
        parts.append(media.runtime_label)
    if media.genres:
        parts.append(" / ".join(media.genres[:4]))
    return "  ·  ".join(parts)


def _make_cast_listitem(person: DetailCast) -> Any:
    li = xbmcgui.ListItem(label=person.name, label2=person.role or person.person_type)
    if person.thumb:
        li.setArt({"thumb": person.thumb, "poster": person.thumb, "icon": person.thumb})
    li.setProperty("person_id", str(person.person_id))
    return li


def _version_quality_key(ver: DetailVersion):
    raw = ver.raw if isinstance(ver.raw, dict) else {}
    res = normalize_resolution_tier(raw)
    if res <= 0:
        try:
            res = int(raw.get("resolution") or raw.get("height") or 0)
        except (TypeError, ValueError):
            res = 0
    try:
        br = int(ver.bitrate or raw.get("bit_rate") or 0)
    except (TypeError, ValueError):
        br = 0
    try:
        sz = int(ver.size_bytes or raw.get("file_size") or 0)
    except (TypeError, ValueError):
        sz = 0
    return (res, br, sz, str(ver.version_id or ""))


_WindowXMLDialogBase = (
    getattr(xbmcgui, "WindowXMLDialog", object) if xbmcgui is not None else object
)


class _BaseDetailDialog(_WindowXMLDialogBase):
    """Shared async-safe lifecycle helpers for Show & Movie detail dialogs."""

    def __init__(self, *args, **kwargs):
        self.provider = kwargs.pop("provider")  # type: DetailProvider
        self.item_id = str(kwargs.pop("item_id"))
        self.seed = kwargs.pop("seed", None)  # type: Optional[DetailMedia]
        super(_BaseDetailDialog, self).__init__(*args)
        self._closed = threading.Event()
        self.media = self.seed  # type: Optional[DetailMedia]
        self.result = None  # type: Optional[Dict[str, Any]]
        self.selected_version_id = ""
        self._last_picker_closed_at = 0.0

    def _is_back_debounced(self) -> bool:
        return (
            self._last_picker_closed_at > 0.0
            and (time.monotonic() - self._last_picker_closed_at) < 0.35
        )

    def close(self) -> None:
        self._closed.set()
        if hasattr(super(_BaseDetailDialog, self), "close"):
            super(_BaseDetailDialog, self).close()

    def _safe_set_prop(self, key: str, value: str) -> None:
        if self._closed.is_set():
            return
        try:
            self.setProperty(key, str(value or ""))
        except Exception:
            pass

    def _safe_populate_list(self, ctrl_id: int, items: List[Any]) -> None:
        if self._closed.is_set():
            return
        try:
            ctrl = self.getControl(ctrl_id)
            ctrl.reset()
            if items:
                ctrl.addItems(items)
        except Exception as exc:
            log("DetailDialog: populate ctrl %d failed: %s" % (ctrl_id, exc))

    def _apply_common_props(self, media: DetailMedia) -> None:
        self._safe_set_prop("title", media.title)
        self._safe_set_prop("poster", media.poster)
        self._safe_set_prop("fanart", media.fanart or media.poster)
        self._safe_set_prop("clearlogo", media.clearlogo)
        self._safe_set_prop("meta_line", _format_meta_line(media))
        self._safe_set_prop("badges_line", "  ".join(media.badges) if media.badges else "")
        self._safe_set_prop("overview", media.overview or L(30912))
        self._safe_set_prop("section_cast", L(30905))
        self._safe_set_prop("section_similar", L(30904))
        self._safe_set_prop("section_seasons", L(30906))
        self._safe_set_prop("section_episodes", L(30907))
        self._safe_set_prop("btn_favorite", L(30909) if media.is_favorite else L(30908))
        self._safe_set_prop("btn_watched", L(30911) if media.is_watched else L(30910))

    def _show_version_picker(
        self,
        versions: List[DetailVersion],
        current_version_id: str = "",
    ) -> Optional[DetailVersion]:
        """Open Dialog.select(useDetails=True) ON TOP of this open detail dialog."""
        if not versions:
            xbmcgui.Dialog().notification("UHDNow", L(30913), xbmcgui.NOTIFICATION_INFO, 2500)
            return None
        items = []
        for ver in versions:
            mark = "★ " if (current_version_id and ver.version_id == current_version_id) else ""
            li = xbmcgui.ListItem(label="%s%s" % (mark, ver.label), label2=ver.sublabel)
            items.append(li)
        idx = xbmcgui.Dialog().select(L(30915), items, useDetails=True)
        self._last_picker_closed_at = time.monotonic()
        if 0 <= idx < len(versions):
            return versions[idx]
        return None

    def _handle_cast_click(self) -> None:
        if not self.media or not self.media.cast:
            return
        try:
            pos = self.getControl(CTRL_CAST).getSelectedPosition()
        except Exception:
            return
        if 0 <= pos < len(self.media.cast):
            person = self.media.cast[pos]
            _clear_reopen_state()
            self.result = {
                "action": "person",
                "person_id": person.person_id,
                "person_name": person.name,
            }
            self.close()


class ShowDetailDialog(_BaseDetailDialog):
    """Unified TV Series detail window with Season tabs, Episode cards & in-dialog version picker."""

    def __init__(self, *args, **kwargs):
        self.initial_season_id = str(kwargs.pop("season_id", "") or "")
        super(ShowDetailDialog, self).__init__(*args, **kwargs)
        self._seasons = []  # type: List[DetailSeason]
        self._episodes = []  # type: List[DetailEpisode]
        self._episode_cache = {}  # type: Dict[str, List[DetailEpisode]]
        self._episode_versions = {}  # type: Dict[str, str]
        self._episode_versions_cache = {}  # type: Dict[str, List[DetailVersion]]
        self._active_season_idx = -1
        self._season_load_seq = 0

    def onInit(self) -> None:
        if self.seed is not None:
            self._apply_common_props(self.seed)
        self._safe_set_prop("btn_play", L(30901))
        self._safe_set_prop("btn_version", L(30903))
        self._safe_set_prop("status_line", L(30914))
        t = threading.Thread(target=self._load_async, daemon=True)
        t.start()

    def _load_async(self) -> None:
        try:
            media = self.provider.load_detail(self.item_id, "tvshow")
            if self._closed.is_set():
                return
            self.media = media
            self._apply_common_props(media)
            self._update_play_button()

            seasons = media.seasons or self.provider.load_seasons(self.item_id)
            if self._closed.is_set():
                return
            self._seasons = seasons
            season_items = []
            for s in seasons:
                lbl = s.title
                if s.episode_count > 0:
                    lbl = "%s (%d)" % (s.title, s.episode_count)
                li = xbmcgui.ListItem(label=lbl)
                li.setProperty("season_id", str(s.season_id))
                season_items.append(li)
            self._safe_populate_list(CTRL_SEASONS, season_items)

            if media.cast:
                cast_items = [_make_cast_listitem(p) for p in media.cast[:20]]
                self._safe_populate_list(CTRL_CAST, cast_items)

            target_idx = 0
            if self.initial_season_id:
                for idx, s in enumerate(seasons):
                    if str(s.season_id) == self.initial_season_id:
                        target_idx = idx
                        break
            elif media.next_episode is not None:
                for idx, s in enumerate(seasons):
                    if s.season_number == media.next_episode.season_number:
                        target_idx = idx
                        break

            if seasons:
                self._active_season_idx = target_idx
                try:
                    self.getControl(CTRL_SEASONS).selectItem(target_idx)
                except Exception:
                    pass
                self._load_season_episodes(seasons[target_idx].season_id, focus_next=True)

            self._safe_set_prop("status_line", "")
        except Exception as exc:
            log("ShowDetailDialog load error: %s" % exc)
            self._safe_set_prop("status_line", str(exc))

    def _update_play_button(self) -> None:
        if not self.media:
            return
        nxt = self.media.next_episode
        if nxt is not None:
            code = nxt.code_label
            if nxt.resume_sec > 0:
                self._safe_set_prop("btn_play", "%s %s" % (L(30902), code))
            else:
                self._safe_set_prop("btn_play", "%s %s" % (L(30901), code))
        else:
            self._safe_set_prop("btn_play", L(30901))

    def _load_season_episodes(self, season_id: str, focus_next: bool = False) -> None:
        self._season_load_seq += 1
        seq = self._season_load_seq

        cached = self._episode_cache.get(season_id)
        if cached is not None:
            self._render_episodes(cached, focus_next=focus_next)
            return

        self._safe_set_prop("status_line", L(30914))
        try:
            eps = self.provider.load_episodes(self.item_id, season_id)
        except Exception as exc:
            log("ShowDetailDialog episodes error: %s" % exc)
            eps = []
        if self._closed.is_set() or seq != self._season_load_seq:
            return
        self._episode_cache[season_id] = eps
        self._render_episodes(eps, focus_next=focus_next)
        self._safe_set_prop("status_line", "")

    def _render_episodes(self, episodes: List[DetailEpisode], focus_next: bool = False) -> None:
        self._episodes = episodes
        items = []
        focus_idx = 0
        next_id = (
            self.media.next_episode.episode_id
            if (self.media and self.media.next_episode)
            else ""
        )
        for idx, ep in enumerate(episodes):
            prefix = ep.code_label
            label = "%s · %s" % (prefix, ep.title) if prefix else ep.title
            meta_parts = []
            if ep.runtime_label:
                meta_parts.append(ep.runtime_label)
            if ep.rating and ep.rating > 0:
                meta_parts.append("★ %.1f" % ep.rating)
            if ep.is_watched:
                meta_parts.append("✓")
            elif ep.progress_pct > 0:
                meta_parts.append("%d%%" % ep.progress_pct)
            li = xbmcgui.ListItem(label=label, label2="  ·  ".join(meta_parts))
            art_thumb = ep.thumb or (self.media.fanart if self.media else "")
            if art_thumb:
                li.setArt({"thumb": art_thumb, "icon": art_thumb})
            li.setProperty("episode_id", str(ep.episode_id))
            li.setProperty("overview", ep.overview or L(30912))
            li.setProperty("watched_badge", "✓" if ep.is_watched else "")
            li.setProperty(
                "progress_label",
                "%d%%" % ep.progress_pct if (0 < ep.progress_pct < 100) else "",
            )
            items.append(li)
            if focus_next and next_id and str(ep.episode_id) == str(next_id):
                focus_idx = idx
        self._safe_populate_list(CTRL_EPISODES, items)
        if focus_next and items and focus_idx > 0:
            try:
                self.getControl(CTRL_EPISODES).selectItem(focus_idx)
            except Exception:
                pass

    def _resolve_target_episode(self) -> Optional[DetailEpisode]:
        if self._episodes:
            try:
                pos = self.getControl(CTRL_EPISODES).getSelectedPosition()
                if 0 <= pos < len(self._episodes):
                    return self._episodes[pos]
            except Exception:
                pass
        if self.media and self.media.next_episode:
            return self.media.next_episode
        if self._episodes:
            return self._episodes[0]
        return None

    def _pick_episode_version(self) -> None:
        """Pick an episode version IN-DIALOG without closing the detail window."""
        target = self._resolve_target_episode()
        if target is None:
            xbmcgui.Dialog().notification("UHDNow", L(30913), xbmcgui.NOTIFICATION_INFO, 2500)
            return
        ep_id = str(target.episode_id)
        versions = self._episode_versions_cache.get(ep_id)
        if versions is None:
            try:
                versions = self.provider.load_versions(ep_id, "episode") or []
            except Exception as exc:
                log("ShowDetailDialog load_versions error: %s" % exc)
                versions = []
            self._episode_versions_cache[ep_id] = versions

        chosen = self._show_version_picker(
            versions,
            current_version_id=self._episode_versions.get(ep_id, ""),
        )
        if chosen is not None:
            self._episode_versions[ep_id] = chosen.version_id
            self.selected_version_id = chosen.version_id
            tier = normalize_resolution_tier(chosen.raw)
            if tier > 0:
                state.save_series_pref_resolution(self.item_id, tier)
            if chosen.badges:
                self._safe_set_prop("badges_line", "  ".join(chosen.badges))
            self._safe_set_prop("btn_version", chosen.label[:24])

    def _trigger_play_episode(self, ep: DetailEpisode) -> None:
        active_season_id = ""
        if 0 <= self._active_season_idx < len(self._seasons):
            active_season_id = self._seasons[self._active_season_idx].season_id
        _set_reopen_state("tvshow", self.item_id, season_id=active_season_id)
        ep_id = str(ep.episode_id)
        chosen_asset_id = self._episode_versions.get(ep_id, "")
        self.result = {
            "action": "play",
            "item_type": "episode",
            "item_id": ep_id,
            "media_id": self.item_id,
            "series_id": self.item_id,
            "asset_id": chosen_asset_id,
            "title": ep.title,
            "resume_ms": int(ep.resume_sec * 1000) if ep.resume_sec > 0 else 0,
        }
        self.close()

    def onAction(self, action) -> None:
        aid = action.getId()
        if aid in (ACTION_PREVIOUS_MENU, ACTION_NAV_BACK):
            if self._is_back_debounced():
                return
            _clear_reopen_state()
            self.close()
            return
        if aid in (ACTION_MOVE_LEFT, ACTION_MOVE_RIGHT):
            if self.getFocusId() == CTRL_SEASONS and self._seasons:
                try:
                    pos = self.getControl(CTRL_SEASONS).getSelectedPosition()
                except Exception:
                    pos = -1
                if 0 <= pos < len(self._seasons) and pos != self._active_season_idx:
                    self._active_season_idx = pos
                    sid = self._seasons[pos].season_id
                    t = threading.Thread(
                        target=self._load_season_episodes,
                        args=(sid, False),
                        daemon=True,
                    )
                    t.start()

    def onClick(self, controlId: int) -> None:
        if controlId == BTN_PLAY:
            target = None
            if self.media and self.media.next_episode:
                target = self.media.next_episode
            elif self._episodes:
                target = self._episodes[0]
            if target is not None:
                self._trigger_play_episode(target)
        elif controlId == BTN_SHOW_FAV and self.media:
            new_val = self.provider.toggle_favorite(self.item_id, self.media.is_favorite)
            self.media.is_favorite = new_val
            self._safe_set_prop("btn_favorite", L(30909) if new_val else L(30908))
        elif controlId == BTN_SHOW_WATCHED and self.media:
            new_val = self.provider.toggle_watched(self.item_id, self.media.is_watched)
            self.media.is_watched = new_val
            self._safe_set_prop("btn_watched", L(30911) if new_val else L(30910))
        elif controlId == BTN_SHOW_VERSION:
            self._pick_episode_version()
        elif controlId == CTRL_SEASONS and self._seasons:
            try:
                pos = self.getControl(CTRL_SEASONS).getSelectedPosition()
            except Exception:
                return
            if 0 <= pos < len(self._seasons):
                self._active_season_idx = pos
                sid = self._seasons[pos].season_id
                t = threading.Thread(
                    target=self._load_season_episodes,
                    args=(sid, False),
                    daemon=True,
                )
                t.start()
        elif controlId == CTRL_EPISODES and self._episodes:
            try:
                pos = self.getControl(CTRL_EPISODES).getSelectedPosition()
            except Exception:
                return
            if 0 <= pos < len(self._episodes):
                self._trigger_play_episode(self._episodes[pos])
        elif controlId == CTRL_CAST:
            self._handle_cast_click()


class MovieDetailDialog(_BaseDetailDialog):
    """Unified Movie detail window with badges, in-dialog versions, cast & similar."""

    def __init__(self, *args, **kwargs):
        super(MovieDetailDialog, self).__init__(*args, **kwargs)
        self._similar = []  # type: List[DetailMedia]
        self._versions_loaded = False

    def onInit(self) -> None:
        if self.seed is not None:
            self._apply_common_props(self.seed)
        self._safe_set_prop("btn_play", L(30901))
        self._safe_set_prop("btn_version", L(30903))
        self._safe_set_prop("status_line", L(30914))
        t = threading.Thread(target=self._load_async, daemon=True)
        t.start()

    def _load_async(self) -> None:
        try:
            media = self.provider.load_detail(self.item_id, "movie")
            if self._closed.is_set():
                return
            self.media = media
            self._apply_common_props(media)
            if media.resume_sec > 0:
                mins = max(1, int(media.resume_sec // 60))
                self._safe_set_prop("btn_play", "%s (%dm)" % (L(30902), mins))
            else:
                self._safe_set_prop("btn_play", L(30901))

            if media.versions:
                media.versions = sorted(media.versions, key=_version_quality_key, reverse=True)
                self._versions_loaded = True
                self.selected_version_id = media.versions[0].version_id
                if media.versions[0].badges:
                    self._safe_set_prop("badges_line", "  ".join(media.versions[0].badges))
                if len(media.versions) > 1:
                    self._safe_set_prop("btn_version", "%s (%d)" % (L(30903), len(media.versions)))
                else:
                    self._safe_set_prop("btn_version", L(30903))

            if media.cast:
                self._safe_populate_list(
                    CTRL_CAST, [_make_cast_listitem(p) for p in media.cast[:20]]
                )

            similar = media.similar or self.provider.load_similar(self.item_id, limit=12)
            if self._closed.is_set():
                return
            self._similar = similar
            sim_items = []
            for m in similar:
                li = xbmcgui.ListItem(label=m.title, label2=m.year)
                if m.poster:
                    li.setArt({"thumb": m.poster, "poster": m.poster, "icon": m.poster})
                li.setProperty("item_id", str(m.item_id))
                li.setProperty("media_type", m.media_type)
                sim_items.append(li)
            self._safe_populate_list(CTRL_SIMILAR, sim_items)
            self._safe_set_prop("status_line", "")
        except Exception as exc:
            log("MovieDetailDialog load error: %s" % exc)
            self._safe_set_prop("status_line", str(exc))

    def _pick_movie_version(self) -> None:
        """Pick a movie version IN-DIALOG without closing the detail window."""
        versions = list(self.media.versions) if (self.media and self.media.versions) else []
        if not self._versions_loaded or not versions:
            try:
                versions = self.provider.load_versions(self.item_id, "movie") or []
                versions = sorted(versions, key=_version_quality_key, reverse=True)
                self._versions_loaded = True
                if self.media is not None:
                    self.media.versions = versions
            except Exception as exc:
                log("MovieDetailDialog load_versions error: %s" % exc)
                versions = []

        chosen = self._show_version_picker(versions, current_version_id=self.selected_version_id)
        if chosen is not None:
            self.selected_version_id = chosen.version_id
            if chosen.badges:
                self._safe_set_prop("badges_line", "  ".join(chosen.badges))
            self._safe_set_prop("btn_version", chosen.label[:24])

    def onAction(self, action) -> None:
        if action.getId() in (ACTION_PREVIOUS_MENU, ACTION_NAV_BACK):
            if self._is_back_debounced():
                return
            _clear_reopen_state()
            self.close()

    def onClick(self, controlId: int) -> None:
        if controlId == BTN_PLAY:
            _set_reopen_state("movie", self.item_id)
            self.result = {
                "action": "play",
                "item_type": "movie",
                "item_id": self.item_id,
                "media_id": self.item_id,
                "asset_id": self.selected_version_id,
                "title": self.media.title if self.media else "",
                "resume_ms": int(self.media.resume_sec * 1000) if (self.media and self.media.resume_sec > 0) else 0,
            }
            self.close()
        elif controlId == BTN_MOVIE_VERSION:
            self._pick_movie_version()
        elif controlId == BTN_MOVIE_FAV and self.media:
            new_val = self.provider.toggle_favorite(self.item_id, self.media.is_favorite)
            self.media.is_favorite = new_val
            self._safe_set_prop("btn_favorite", L(30909) if new_val else L(30908))
        elif controlId == BTN_MOVIE_WATCHED and self.media:
            new_val = self.provider.toggle_watched(self.item_id, self.media.is_watched)
            self.media.is_watched = new_val
            self._safe_set_prop("btn_watched", L(30911) if new_val else L(30910))
        elif controlId == CTRL_CAST:
            self._handle_cast_click()
        elif controlId == CTRL_SIMILAR and self._similar:
            try:
                pos = self.getControl(CTRL_SIMILAR).getSelectedPosition()
            except Exception:
                return
            if 0 <= pos < len(self._similar):
                chosen = self._similar[pos]
                _clear_reopen_state()
                self.result = {
                    "action": "movie_detail" if chosen.media_type == "movie" else "show_detail",
                    "item_id": str(chosen.item_id),
                }
                self.close()
