# -*- coding: utf-8 -*-
"""SmartViewManager v2 — cross-skin per-content-bucket view memory for Kodi 21.

Solves Kodi's per-URL ViewModes6.db amnesia across ANY Kodi skin (Estuary,
Arctic Fuse, Nimbus, Confluence, etc.):
  - Consolidates buckets into 3 canonical categories: "home", "media", "episodes".
  - Applies saved views asynchronously in service.py once Container.IsUpdating
    is false (avoiding Kodi 21 focus errors and covering Back navigation).
  - Learns manual view switches after cooldown + debounce and syncs them across
    all folders in the same canonical bucket.
"""
import os
import time
import urllib.parse
import xml.etree.ElementTree as ET

import xbmc
import xbmcgui
import xbmcvfs

from resources.lib import config, state
from resources.lib.constants import ADDON_ID
from resources.lib.i18n import L, log

CONTENT_BUCKETS = (
    "home",
    "media",
    "episodes",
)

_LEGACY_MEDIA_BUCKETS = (
    "media",
    "movies",
    "tvshows",
    "seasons",
    "search",
    "people",
    "collections",
    "videos",
)

FALLBACK_VIEW_IDS = (50, 51, 52, 53, 54, 55, 500, 501, 502)

WINDOW_VIDEO_NAV = 10025
DIALOG_NONE = 9999
VIEW_PREFS_FILE = "view_prefs.json"

PROP_BUCKET = "uhdnow.current_bucket"
PROP_PATH = "uhdnow.current_path"
PROP_APPLY_UNTIL = "uhdnow.apply_until"
PROP_PENDING_FOCUS_POS = "uhdnow.pending_focus_pos"
PROP_PENDING_FOCUS_PATH = "uhdnow.pending_focus_path"

COOLDOWN_SECONDS = 1.2
DEBOUNCE_SECONDS = 0.45
MAX_APPLY_RETRIES = 3
INFINITE_SCROLL_COOLDOWN = 2.0


def normalize_bucket(bucket):
    """Map legacy or canonical bucket names to ('home', 'media', 'episodes') or ''."""
    b = str(bucket or "").strip().lower()
    if b == "home":
        return "home"
    if b == "episodes":
        return "episodes"
    if b in _LEGACY_MEDIA_BUCKETS:
        return "media"
    return ""


def resolve_bucket_for_path(folder_path, addon_id=ADDON_ID):
    """Resolve canonical SmartView bucket directly from a plugin:// folder URL."""
    prefix = "plugin://%s/" % addon_id
    if not folder_path or not isinstance(folder_path, str):
        return ""
    if not folder_path.startswith(prefix):
        return ""
    parsed = urllib.parse.urlsplit(folder_path)
    qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
    action = (qs.get("action") or [""])[0].strip().lower()
    if not action or action == "home":
        return "home"
    if action in ("episodes", "season_episodes"):
        return "episodes"
    return "media"


class SmartViewManager(object):
    """Per-skin, per-content-bucket view detector, applier, and learner."""

    def __init__(self, addon_id=ADDON_ID):
        self.addon_id = addon_id
        self.plugin_prefix = "plugin://%s/" % addon_id
        self._skin_views_cache = {}
        self._prefs_cache = None
        self._prefs_mtime = 0.0
        self._last_path = ""
        self._apply_target = None
        self._apply_retries = 0
        self._cooldown_until = 0.0
        self._last_seen_view = None
        self._pending_view = None
        self._pending_since = 0.0
        self._last_load_more_url = ""
        self._last_load_more_ts = 0.0

    # ------------------------------------------------------------------
    # Skin view discovery & detection
    # ------------------------------------------------------------------

    def get_skin_id(self):
        try:
            return xbmc.getSkinDir() or "skin.estuary"
        except Exception:
            return "skin.estuary"

    def discover_skin_view_ids(self, skin_id=None):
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
        found = []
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

    def detect_active_view_id(self, skin_id=None):
        """Return currently visible view container ID in MyVideoNav, or None."""
        for vid in self.discover_skin_view_ids(skin_id):
            if xbmc.getCondVisibility("Control.IsVisible(%d)" % vid):
                return vid
        return None

    # ------------------------------------------------------------------
    # Persistence (`view_prefs.json`)
    # ------------------------------------------------------------------

    def _prefs_path(self):
        return os.path.join(config.profile_dir(), VIEW_PREFS_FILE)

    def _load_prefs(self, force=False):
        path = self._prefs_path()
        try:
            mtime = os.path.getmtime(path) if os.path.exists(path) else 0.0
        except OSError:
            mtime = 0.0
        if not force and self._prefs_cache is not None and mtime == self._prefs_mtime:
            return self._prefs_cache
        data = state.load_json(VIEW_PREFS_FILE, default=None)
        if not isinstance(data, dict) or not isinstance(data.get("skins"), dict):
            data = {"schema_version": 2, "skins": {}}
        self._prefs_cache = data
        self._prefs_mtime = mtime
        return data

    def _save_prefs(self, data):
        state.save_json(VIEW_PREFS_FILE, data)
        self._prefs_cache = data
        try:
            self._prefs_mtime = os.path.getmtime(self._prefs_path())
        except OSError:
            self._prefs_mtime = time.time()

    def get_saved_view(self, bucket, skin_id=None):
        canon = normalize_bucket(bucket)
        if not canon:
            return None
        sid = skin_id or self.get_skin_id()
        data = self._load_prefs()
        skin_map = data.get("skins", {}).get(sid, {})
        entry = skin_map.get(canon)
        if isinstance(entry, dict) and isinstance(entry.get("view_id"), int):
            return entry["view_id"]
        # Default Estuary views when no user-learned preference exists yet:
        # home -> 52 (IconWall), media/episodes -> 54 (InfoWall).
        if sid == "skin.estuary":
            fallback = (
                config.get_int("root_view_mode", 52)
                if canon == "home"
                else config.get_int("view_mode", 54)
            )
            if fallback > 0:
                return fallback
        return None

    def set_saved_view(self, bucket, view_id, view_name="", skin_id=None):
        canon = normalize_bucket(bucket)
        if not canon:
            return
        sid = skin_id or self.get_skin_id()
        data = self._load_prefs(force=True)
        skins = data.setdefault("skins", {})
        skin_map = skins.setdefault(sid, {})
        skin_map[canon] = {
            "view_id": int(view_id),
            "view_name": str(view_name or ""),
            "updated_at": int(time.time()),
        }
        self._save_prefs(data)
        log("SmartView: saved (%s, %s) -> %d (%s)" % (sid, canon, view_id, view_name))

    def reset_views(self, current_skin_only=False):
        if current_skin_only:
            sid = self.get_skin_id()
            data = self._load_prefs(force=True)
            data.get("skins", {}).pop(sid, None)
            self._save_prefs(data)
        else:
            self._save_prefs({"schema_version": 2, "skins": {}})
        log("SmartView: reset views (current_skin_only=%s)" % current_skin_only)

    def get_skin_summary(self, skin_id=None):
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
    # Route-side hint (`catalog.py` / `main.py`)
    # ------------------------------------------------------------------

    def _mode(self):
        # 0 = Off / Kodi Native, 1 = Auto Learn & Sync, 2 = Lock Saved Views
        return config.get_int("smart_view_mode", 1)

    def apply_view(self, content_bucket, folder_path=""):
        """Record canonical bucket hint for service.py to apply safely once loaded."""
        canon = normalize_bucket(content_bucket)
        if not canon:
            return
        if self._mode() == 0:
            return

        home = xbmcgui.Window(10000)
        home.setProperty(PROP_BUCKET, canon)
        if folder_path:
            home.setProperty(PROP_PATH, folder_path)

    # ------------------------------------------------------------------
    # Service-side apply + passive learning (`service.py`)
    # ------------------------------------------------------------------

    def _reset_observe(self):
        self._apply_target = None
        self._apply_retries = 0
        self._last_seen_view = None
        self._pending_view = None
        self._pending_since = 0.0
        self._last_load_more_url = ""
        self._last_load_more_ts = 0.0

    def on_settings_changed(self):
        self._skin_views_cache.clear()
        self._last_path = ""
        self._cooldown_until = 0.0
        self._reset_observe()

    def poll_and_learn(self):
        """Monitor tick: auto-apply saved view on folder change AND learn manual switches."""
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
        if not folder_path.startswith(self.plugin_prefix):
            self._last_path = ""
            self._reset_observe()
            return
        if xbmc.getCondVisibility("Container.IsUpdating"):
            return

        home = xbmcgui.Window(10000)
        bucket = resolve_bucket_for_path(folder_path, addon_id=self.addon_id)
        if not bucket:
            bucket = normalize_bucket(home.getProperty(PROP_BUCKET) or "")
        if not bucket:
            return

        now = time.monotonic()
        skin_id = self.get_skin_id()
        active_vid = self.detect_active_view_id(skin_id)

        # Path changed -> apply saved/default view if different from current view.
        if folder_path != self._last_path:
            self._last_path = folder_path
            self._pending_view = None
            self._pending_since = 0.0
            self._apply_retries = 0
            home.setProperty(PROP_BUCKET, bucket)
            home.setProperty(PROP_PATH, folder_path)

            target_id = self.get_saved_view(bucket, skin_id)
            if target_id is not None and active_vid != target_id:
                self._apply_target = target_id
                self._apply_retries = 1
                xbmc.executebuiltin("Container.SetViewMode(%d)" % target_id)
                self._cooldown_until = now + COOLDOWN_SECONDS
                home.setProperty(PROP_APPLY_UNTIL, "%.3f" % self._cooldown_until)
                self._last_seen_view = target_id
                return

            self._apply_target = None
            self._last_seen_view = active_vid
            return

        # Same path: finish pending apply retries if needed.
        if self._apply_target is not None:
            if active_vid == self._apply_target:
                self._apply_target = None
                self._apply_retries = 0
                self._last_seen_view = active_vid
                self._cooldown_until = max(self._cooldown_until, now + COOLDOWN_SECONDS)
                home.setProperty(PROP_APPLY_UNTIL, "%.3f" % self._cooldown_until)
                return
            if self._apply_retries < MAX_APPLY_RETRIES:
                self._apply_retries += 1
                xbmc.executebuiltin("Container.SetViewMode(%d)" % self._apply_target)
                self._cooldown_until = now + COOLDOWN_SECONDS
                home.setProperty(PROP_APPLY_UNTIL, "%.3f" % self._cooldown_until)
                return
            # Exhausted retries; accept whatever view skin settled on and enter cooldown.
            self._apply_target = None
            self._apply_retries = 0
            self._last_seen_view = active_vid
            self._cooldown_until = now + COOLDOWN_SECONDS
            home.setProperty(PROP_APPLY_UNTIL, "%.3f" % self._cooldown_until)
            return

        # Gate 3: Respect post-apply cooldown so we never learn our own SetViewMode.
        try:
            prop_until = float(home.getProperty(PROP_APPLY_UNTIL) or "0")
        except ValueError:
            prop_until = 0.0
        if now < max(self._cooldown_until, prop_until):
            if active_vid is not None:
                self._last_seen_view = active_vid
            self._pending_view = None
            return

        # Mode 2 = Lock Saved Views (apply only, do not learn manual switches).
        if mode != 1:
            return

        if active_vid is None:
            return

        if self._last_seen_view is None:
            self._last_seen_view = active_vid
            return

        if active_vid == self._last_seen_view:
            # Stable reading: check if we have a pending change ready to commit.
            if self._pending_view == active_vid and (now - self._pending_since) >= DEBOUNCE_SECONDS:
                saved_vid = self.get_saved_view(bucket, skin_id)
                if saved_vid != active_vid:
                    view_name = xbmc.getInfoLabel("Container.Viewmode") or ""
                    self.set_saved_view(bucket, active_vid, view_name=view_name, skin_id=skin_id)
                self._pending_view = None
            return

        # Active view changed on the same folder -> start debounce timer.
        self._last_seen_view = active_vid
        self._pending_view = active_vid
        self._pending_since = now

    def poll_infinite_scroll(self):
        """Monitor tick: restore post-load focus and auto-trigger infinite scroll sentinel."""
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

        # 1. Restore focus to the first newly loaded item after Container.Update(..., replace)
        pending_pos_raw = (home.getProperty(PROP_PENDING_FOCUS_POS) or "").strip()
        if pending_pos_raw:
            try:
                pending_pos = int(pending_pos_raw)
            except ValueError:
                home.clearProperty(PROP_PENDING_FOCUS_POS)
                home.clearProperty(PROP_PENDING_FOCUS_PATH)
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
                        home.clearProperty(PROP_PENDING_FOCUS_POS)
                        home.clearProperty(PROP_PENDING_FOCUS_PATH)
                        return

        # 2. Auto-trigger next cumulative page when user scrolls onto the bottom sentinel
        load_more_url = (xbmc.getInfoLabel("ListItem.Property(uhdnow.load_more_url)") or "").strip()
        if not load_more_url:
            return
        now = time.monotonic()
        if (
            load_more_url == self._last_load_more_url
            and (now - self._last_load_more_ts) < INFINITE_SCROLL_COOLDOWN
        ):
            return

        self._last_load_more_url = load_more_url
        self._last_load_more_ts = now

        focus_pos = (xbmc.getInfoLabel("ListItem.Property(uhdnow.load_more_focus)") or "").strip()
        if focus_pos:
            home.setProperty(PROP_PENDING_FOCUS_POS, focus_pos)
            home.setProperty(PROP_PENDING_FOCUS_PATH, load_more_url)
        xbmc.executebuiltin('Container.Update("%s", replace)' % load_more_url)

    # ------------------------------------------------------------------
    # Interactive helpers for settings actions
    # ------------------------------------------------------------------

    def show_summary_dialog(self):
        skin_id = self.get_skin_id()
        rows = self.get_skin_summary(skin_id)
        if not rows:
            xbmcgui.Dialog().ok(L(30345), L(30349, skin_id))
            return
        lines = [L(30350, skin_id), ""]
        for bucket, vid, vname in rows:
            label = "%s (%d)" % (vname, vid) if vname else str(vid)
            lines.append("• %s: %s" % (bucket, label))
        xbmcgui.Dialog().textviewer(L(30345), "\n".join(lines))

    def prompt_reset_dialog(self):
        choice = xbmcgui.Dialog().select(
            L(30347),
            [L(30351, self.get_skin_id()), L(30352)],
        )
        if choice == 0:
            self.reset_views(current_skin_only=True)
            xbmcgui.Dialog().notification("UHDNow", L(30353), xbmcgui.NOTIFICATION_INFO, 2500)
        elif choice == 1:
            self.reset_views(current_skin_only=False)
            xbmcgui.Dialog().notification("UHDNow", L(30353), xbmcgui.NOTIFICATION_INFO, 2500)
