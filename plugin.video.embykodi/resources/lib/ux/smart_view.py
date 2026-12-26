# -*- coding: utf-8 -*-
"""SmartViewManager — cross-skin per-content-bucket view memory for Kodi 21.

Solves Kodi's per-URL ViewModes6.db amnesia: once the user picks a preferred
view mode (e.g. InfoWall for movies or WideList for episodes) in ANY folder of
a content bucket, every other folder of that same bucket automatically adopts
it, tracked independently per active Kodi skin.
"""
import os
import time
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Dict, List, Optional, Tuple

try:
    import xbmc
except ImportError:
    xbmc = None

try:
    import xbmcgui
except ImportError:
    xbmcgui = None

try:
    import xbmcvfs
except ImportError:
    xbmcvfs = None

from .. import config, state
from ..constants import ADDON_ID
from ..i18n import L, log

CONTENT_BUCKETS = (
    "home",
    "media",
    "episodes",
)

_LEGACY_MEDIA_BUCKETS = frozenset((
    "movies",
    "tvshows",
    "seasons",
    "search",
    "people",
))

FALLBACK_VIEW_IDS = (50, 51, 52, 53, 54, 55, 500, 501, 502)

SKIN_DEFAULT_VIEWS = {
    "skin.estuary": {
        "home": 52,       # IconWall
        "media": 54,      # InfoWall
        "episodes": 54,   # InfoWall
    },
}

WINDOW_VIDEO_NAV = 10025
DIALOG_NONE = 9999
VIEW_PREFS_FILE = "view_prefs.json"

PROP_BUCKET = "embykodi.current_bucket"
PROP_PATH = "embykodi.current_path"
PROP_APPLY_UNTIL = "embykodi.apply_until"
PROP_PENDING_FOCUS = "embykodi.pending_focus_pos"

COOLDOWN_SECONDS = 1.2
DEBOUNCE_SECONDS = 0.45
MAX_APPLY_RETRIES = 3
LOAD_MORE_COOLDOWN_SECONDS = 2.0


def normalize_bucket(bucket: str) -> str:
    """Map legacy or canonical bucket names to one of ('home', 'media', 'episodes') or ''."""
    key = (bucket or "").strip().lower()
    if key in CONTENT_BUCKETS:
        return key
    if key in _LEGACY_MEDIA_BUCKETS:
        return "media"
    return ""


def resolve_bucket_for_path(folder_path: str, addon_id: str = ADDON_ID) -> str:
    """Resolve canonical SmartView bucket directly from a plugin:// folder URL."""
    path = (folder_path or "").strip()
    prefix = "plugin://%s" % addon_id
    if not path.startswith(prefix):
        return ""
    rest = path[len(prefix):]
    if rest and not rest.startswith(("/", "?")):
        return ""
    parts = urllib.parse.urlsplit(path)
    qs = urllib.parse.parse_qs(parts.query, keep_blank_values=True)
    action = (qs.get("action", [""])[0] or "").strip().lower()
    if not action or action == "home":
        return "home"
    if action in ("episodes", "next_up"):
        return "episodes"
    return "media"


class SmartViewManager(object):
    """Per-skin, per-content-bucket view detector, applier, and learner."""

    def __init__(self, addon_id: str = ADDON_ID):
        self.addon_id = addon_id
        self.plugin_prefix = "plugin://%s/" % addon_id
        self._skin_views_cache = {}  # type: Dict[str, List[int]]
        self._prefs_cache = None  # type: Optional[Dict]
        self._prefs_mtime = 0.0
        self._last_path = ""
        self._last_seen_view = None  # type: Optional[int]
        self._pending_view = None  # type: Optional[int]
        self._pending_since = 0.0
        self._applying_path = ""
        self._apply_target = None  # type: Optional[int]
        self._apply_attempts = 0
        self._cooldown_until = 0.0
        self._last_load_more_url = ""
        self._last_load_more_at = 0.0

    # ------------------------------------------------------------------
    # Skin view discovery & detection
    # ------------------------------------------------------------------

    def get_skin_id(self) -> str:
        try:
            return xbmc.getSkinDir() or "skin.estuary"
        except Exception:
            return "skin.estuary"

    def discover_skin_view_ids(self, skin_id: Optional[str] = None) -> List[int]:
        """Parse active skin's MyVideoNav.xml `<views>` tag with fallback."""
        sid = skin_id or self.get_skin_id()
        cached = self._skin_views_cache.get(sid)
        if cached is not None:
            return cached

        candidates = (
            "special://skin/xml/MyVideoNav.xml",
            "special://skin/1080i/MyVideoNav.xml",
            "special://skin/720p/MyVideoNav.xml",
        )
        found = []  # type: List[int]
        for vfs_path in candidates:
            real_path = xbmcvfs.translatePath(vfs_path)
            if not xbmcvfs.exists(real_path):
                continue
            try:
                fh = xbmcvfs.File(real_path, "r")
                try:
                    xml_text = fh.read()
                finally:
                    fh.close()
                if not xml_text:
                    continue
                root = ET.fromstring(xml_text)
                views_el = root.find("views")
                if views_el is not None and views_el.text:
                    parsed = []
                    for part in views_el.text.split(","):
                        part = part.strip()
                        if part.isdigit():
                            vid = int(part)
                            if vid not in parsed:
                                parsed.append(vid)
                    if parsed:
                        found = parsed
                        break
            except Exception as exc:
                log("SmartView: failed to parse %s: %s" % (vfs_path, exc))

        if not found:
            found = list(FALLBACK_VIEW_IDS)

        self._skin_views_cache[sid] = found
        return found

    def detect_active_view_id(self, skin_id: Optional[str] = None) -> Optional[int]:
        """Return currently visible view container ID in MyVideoNav, or None."""
        for vid in self.discover_skin_view_ids(skin_id):
            if xbmc.getCondVisibility("Control.IsVisible(%d)" % vid):
                return vid
        return None

    # ------------------------------------------------------------------
    # Persistence (`view_prefs.json`)
    # ------------------------------------------------------------------

    def _prefs_path(self) -> str:
        return os.path.join(config.profile_dir(), VIEW_PREFS_FILE)

    def _load_prefs(self, force: bool = False) -> Dict:
        path = self._prefs_path()
        try:
            mtime = os.path.getmtime(path) if os.path.exists(path) else 0.0
        except OSError:
            mtime = 0.0
        if not force and self._prefs_cache is not None and mtime == self._prefs_mtime:
            return self._prefs_cache
        data = state.load_json(self._prefs_path(), default=None)
        if not isinstance(data, dict) or not isinstance(data.get("skins"), dict):
            data = {"schema_version": 1, "skins": {}}
        self._prefs_cache = data
        self._prefs_mtime = mtime
        return data

    def _save_prefs(self, data: Dict) -> None:
        state.save_json(self._prefs_path(), data)
        self._prefs_cache = data
        try:
            self._prefs_mtime = os.path.getmtime(self._prefs_path())
        except OSError:
            self._prefs_mtime = time.time()

    def get_default_view(self, bucket: str, skin_id: Optional[str] = None) -> Optional[int]:
        """Return built-in default view ID for `(skin_id, bucket)` when no user preference exists."""
        norm = normalize_bucket(bucket)
        if not norm:
            return None
        sid = skin_id or self.get_skin_id()
        return SKIN_DEFAULT_VIEWS.get(sid, {}).get(norm)

    def get_saved_view(self, bucket: str, skin_id: Optional[str] = None) -> Optional[int]:
        norm = normalize_bucket(bucket)
        if not norm:
            return None
        sid = skin_id or self.get_skin_id()
        data = self._load_prefs()
        skin_map = data.get("skins", {}).get(sid, {})
        entry = skin_map.get(norm)
        if isinstance(entry, dict) and isinstance(entry.get("view_id"), int):
            return entry["view_id"]
        if norm == "media":
            for legacy in ("movies", "tvshows", "seasons", "search", "people"):
                leg_entry = skin_map.get(legacy)
                if isinstance(leg_entry, dict) and isinstance(leg_entry.get("view_id"), int):
                    return leg_entry["view_id"]
        return None

    def set_saved_view(self, bucket: str, view_id: int, view_name: str = "",
                       skin_id: Optional[str] = None) -> None:
        norm = normalize_bucket(bucket)
        if not norm:
            return
        sid = skin_id or self.get_skin_id()
        data = self._load_prefs(force=True)
        skins = data.setdefault("skins", {})
        skin_map = skins.setdefault(sid, {})
        skin_map[norm] = {
            "view_id": int(view_id),
            "view_name": str(view_name or ""),
            "updated_at": int(time.time()),
        }
        self._save_prefs(data)
        log("SmartView: saved (%s, %s) -> %d (%s)" % (sid, norm, view_id, view_name))

    def reset_views(self, current_skin_only: bool = False) -> None:
        if current_skin_only:
            sid = self.get_skin_id()
            data = self._load_prefs(force=True)
            data.get("skins", {}).pop(sid, None)
            self._save_prefs(data)
        else:
            self._save_prefs({"schema_version": 1, "skins": {}})
        log("SmartView: reset views (current_skin_only=%s)" % current_skin_only)

    def get_skin_summary(self, skin_id: Optional[str] = None) -> List[Tuple[str, int, str]]:
        sid = skin_id or self.get_skin_id()
        data = self._load_prefs(force=True)
        skin_map = data.get("skins", {}).get(sid, {})
        rows = []
        for bucket in CONTENT_BUCKETS:
            entry = skin_map.get(bucket)
            if isinstance(entry, dict) and isinstance(entry.get("view_id"), int):
                rows.append((bucket, entry["view_id"], entry.get("view_name", "")))
        return rows

    # ------------------------------------------------------------------
    # Route-side hint (`main.py`)
    # ------------------------------------------------------------------

    def _mode(self) -> int:
        # 0 = Off / Kodi Native, 1 = Auto Learn & Sync, 2 = Lock Presets
        return config.get_int("smart_view_mode", 1)

    def apply_view(self, content_bucket: str, folder_path: str = "") -> None:
        """Record active bucket hint for service.py without calling SetViewMode synchronously."""
        norm = normalize_bucket(content_bucket)
        if not norm:
            return
        mode = self._mode()
        if mode == 0:
            return

        home = xbmcgui.Window(10000)
        home.setProperty(PROP_BUCKET, norm)
        if folder_path:
            home.setProperty(PROP_PATH, folder_path)

    # ------------------------------------------------------------------
    # Service-side auto-apply + passive learning (`service.py`)
    # ------------------------------------------------------------------

    def _reset_observe(self) -> None:
        self._last_seen_view = None
        self._pending_view = None
        self._pending_since = 0.0
        self._applying_path = ""
        self._apply_target = None
        self._apply_attempts = 0

    def poll_and_learn(self) -> None:
        """Lightweight monitor tick to apply saved/default views on path change and learn user switches."""
        mode = self._mode()
        if mode == 0:
            self._last_path = ""
            self._reset_observe()
            return

        # Gate 1: Must be in MyVideoNav with no modal dialog open.
        if xbmcgui.getCurrentWindowId() != WINDOW_VIDEO_NAV:
            self._last_path = ""
            self._reset_observe()
            return
        if xbmcgui.getCurrentWindowDialogId() != DIALOG_NONE:
            self._pending_view = None
            return

        # Gate 2: Must belong to this plugin and have finished loading.
        folder_path = xbmc.getInfoLabel("Container.FolderPath") or ""
        bucket = resolve_bucket_for_path(folder_path, addon_id=self.addon_id)
        if not bucket:
            self._last_path = ""
            self._reset_observe()
            return
        if xbmc.getCondVisibility("Container.IsUpdating"):
            return

        skin_id = self.get_skin_id()
        active_vid = self.detect_active_view_id(skin_id)
        if active_vid is None:
            return

        now = time.monotonic()

        # Path changed (including Back navigation from Kodi directory cache) -> apply target view.
        if folder_path != self._last_path:
            self._last_path = folder_path
            self._last_seen_view = active_vid
            self._pending_view = None
            self._pending_since = 0.0

            saved_id = self.get_saved_view(bucket, skin_id)
            target_id = saved_id if saved_id is not None else self.get_default_view(bucket, skin_id)
            if target_id is not None and active_vid != target_id:
                self._applying_path = folder_path
                self._apply_target = target_id
                self._apply_attempts = 1
                self._cooldown_until = now + COOLDOWN_SECONDS
                xbmc.executebuiltin("Container.SetViewMode(%d)" % target_id)
            else:
                self._applying_path = ""
                self._apply_target = None
                self._apply_attempts = 0
            return

        # Continue retrying pending SetViewMode up to MAX_APPLY_RETRIES ticks until it takes effect.
        if self._applying_path == folder_path and self._apply_target is not None:
            if active_vid == self._apply_target:
                self._applying_path = ""
                self._apply_target = None
                self._apply_attempts = 0
                self._last_seen_view = active_vid
                self._pending_view = None
                self._cooldown_until = now + COOLDOWN_SECONDS
                return
            if self._apply_attempts < MAX_APPLY_RETRIES:
                self._apply_attempts += 1
                self._cooldown_until = now + COOLDOWN_SECONDS
                xbmc.executebuiltin("Container.SetViewMode(%d)" % self._apply_target)
                return
            # Give up after max retries
            self._applying_path = ""
            self._apply_target = None
            self._apply_attempts = 0
            self._last_seen_view = active_vid
            self._pending_view = None
            self._cooldown_until = now + COOLDOWN_SECONDS
            return

        # Only learn manual view changes in mode 1 (Auto Learn & Sync).
        if mode != 1:
            return

        # Gate 3: Respect post-apply cooldown so we never learn our own SetViewMode.
        home = xbmcgui.Window(10000)
        try:
            prop_until = float(home.getProperty(PROP_APPLY_UNTIL) or "0")
        except ValueError:
            prop_until = 0.0
        if now < max(self._cooldown_until, prop_until):
            self._last_seen_view = active_vid
            self._pending_view = None
            return

        if self._last_seen_view is None:
            self._last_seen_view = active_vid
            return

        saved_vid = self.get_saved_view(bucket, skin_id)
        if active_vid == self._last_seen_view:
            # Stable reading: check if we have a pending change ready to commit.
            if self._pending_view == active_vid and (now - self._pending_since) >= DEBOUNCE_SECONDS:
                if saved_vid != active_vid:
                    view_name = xbmc.getInfoLabel("Container.Viewmode") or ""
                    self.set_saved_view(bucket, active_vid, view_name=view_name, skin_id=skin_id)
                self._pending_view = None
            return

        # Active view changed on the same folder -> start debounce timer.
        self._last_seen_view = active_vid
        self._pending_view = active_vid
        self._pending_since = now

    def poll_infinite_scroll(self) -> None:
        """Restore focus after cumulative load-more and auto-trigger bottom sentinel."""
        if xbmcgui.getCurrentWindowId() != WINDOW_VIDEO_NAV:
            return
        if xbmcgui.getCurrentWindowDialogId() != DIALOG_NONE:
            return

        folder_path = xbmc.getInfoLabel("Container.FolderPath") or ""
        if not folder_path.startswith(self.plugin_prefix):
            return
        if xbmc.getCondVisibility("Container.IsUpdating"):
            return

        home = xbmcgui.Window(10000)
        pending_raw = (home.getProperty(PROP_PENDING_FOCUS) or "").strip()
        if pending_raw:
            try:
                pending_pos = int(pending_raw)
            except ValueError:
                home.clearProperty(PROP_PENDING_FOCUS)
                pending_pos = -1
            if pending_pos >= 0:
                try:
                    num_items = int(xbmc.getInfoLabel("Container.NumItems") or "0")
                except ValueError:
                    num_items = 0
                if num_items > pending_pos:
                    active_vid = self.detect_active_view_id()
                    if active_vid is not None:
                        xbmc.executebuiltin("Control.SetFocus(%d, %d)" % (active_vid, pending_pos))
                        home.clearProperty(PROP_PENDING_FOCUS)
                        return

        load_more_url = (xbmc.getInfoLabel("ListItem.Property(embykodi.load_more_url)") or "").strip()
        if not load_more_url:
            return

        now = time.monotonic()
        if (
            load_more_url == self._last_load_more_url
            and (now - self._last_load_more_at) < LOAD_MORE_COOLDOWN_SECONDS
        ):
            return

        self._last_load_more_url = load_more_url
        self._last_load_more_at = now
        focus_pos = (xbmc.getInfoLabel("ListItem.Property(embykodi.load_more_focus)") or "").strip()
        if focus_pos:
            home.setProperty(PROP_PENDING_FOCUS, focus_pos)
        xbmc.executebuiltin('Container.Update("%s", replace)' % load_more_url)

    # ------------------------------------------------------------------
    # Interactive helpers for settings actions
    # ------------------------------------------------------------------

    def show_summary_dialog(self) -> None:
        skin_id = self.get_skin_id()
        rows = self.get_skin_summary(skin_id)
        if not rows:
            xbmcgui.Dialog().ok(L(30222), L(30525, skin_id))
            return
        lines = [L(30526, skin_id), ""]
        for bucket, vid, vname in rows:
            label = "%s (%d)" % (vname, vid) if vname else str(vid)
            lines.append("• %s: %s" % (bucket, label))
        xbmcgui.Dialog().textviewer(L(30222), "\n".join(lines))

    def prompt_reset_dialog(self) -> None:
        choice = xbmcgui.Dialog().select(
            L(30224),
            [L(30527, self.get_skin_id()), L(30528)],
        )
        if choice == 0:
            self.reset_views(current_skin_only=True)
            xbmcgui.Dialog().notification(L(30001), L(30529), xbmcgui.NOTIFICATION_INFO, 2500)
        elif choice == 1:
            self.reset_views(current_skin_only=False)
            xbmcgui.Dialog().notification(L(30001), L(30529), xbmcgui.NOTIFICATION_INFO, 2500)
