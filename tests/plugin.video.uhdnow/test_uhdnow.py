# -*- coding: utf-8 -*-
"""Comprehensive offline unit tests for plugin.video.uhdnow (no network or Kodi runtime).

Run: python -W default -m unittest discover -s tests/plugin.video.uhdnow -v
"""
import datetime
import gzip
import importlib
import io
import json
import os
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
ADDON_DIR = os.path.join(ROOT, "plugin.video.uhdnow")


# ------------------------------------------------------------------ Kodi stubs
class _FakeHeaders(dict):
    def get(self, key, default=None):
        low = key.lower()
        for k, v in self.items():
            if k.lower() == low:
                return v
        return default


class _FakeResponse(object):
    def __init__(self, data=b"", status=200, headers=None, chunks=None):
        if isinstance(data, str):
            data = data.encode("utf-8")
        self._buf = io.BytesIO(data)
        self._chunks = list(chunks) if chunks is not None else None
        self.status = status
        self.headers = _FakeHeaders(headers or {})
        self.closed = False

    def getcode(self):
        return self.status

    def read(self, n=-1):
        if self._chunks is not None:
            if not self._chunks:
                return b""
            return self._chunks.pop(0)
        return self._buf.read(n)

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
        return False


class _FakeVideoStreamDetail(object):
    def __init__(self, **kwargs):
        self.kwargs = kwargs


class _FakeAudioStreamDetail(object):
    def __init__(self, **kwargs):
        self.kwargs = kwargs


class _FakeSubtitleStreamDetail(object):
    def __init__(self, **kwargs):
        self.kwargs = kwargs


class _FakeVideoInfoTag(object):
    def __init__(self):
        self.media_type = None
        self.title = None
        self.original_title = None
        self.tagline = None
        self.plot = None
        self.premiered = None
        self.year = None
        self.rating = None
        self.duration = None
        self.genres = None
        self.unique_ids = None
        self.unique_ids_default = None
        self.playcount = None
        self.resume_point = None
        self.last_played = None
        self.tvshow_title = None
        self.tvshow_status = None
        self.season = None
        self.episode = None
        self.first_aired = None
        self.video_streams = []
        self.audio_streams = []
        self.subtitle_streams = []

    def setMediaType(self, v):
        self.media_type = v

    def setTitle(self, v):
        self.title = v

    def setOriginalTitle(self, v):
        self.original_title = v

    def setTagLine(self, v):
        self.tagline = v

    def setPlot(self, v):
        self.plot = v

    def setPremiered(self, v):
        self.premiered = v

    def setYear(self, v):
        self.year = v

    def setRating(self, rating, votes=0, rating_type="default", isdefault=False):
        self.rating = rating

    def setDuration(self, v):
        self.duration = v

    def setGenres(self, v):
        self.genres = list(v)

    def setUniqueIDs(self, ids, default_id=""):
        self.unique_ids = dict(ids)
        self.unique_ids_default = default_id

    def setPlaycount(self, v):
        self.playcount = v

    def setResumePoint(self, resume, duration=0.0):
        self.resume_point = (resume, duration)

    def setLastPlayed(self, v):
        self.last_played = v

    def setTvShowTitle(self, v):
        self.tvshow_title = v

    def setTvShowStatus(self, v):
        self.tvshow_status = v

    def setSeason(self, v):
        self.season = v

    def setEpisode(self, v):
        self.episode = v

    def setFirstAired(self, v):
        self.first_aired = v

    def addVideoStream(self, detail):
        self.video_streams.append(detail)

    def addAudioStream(self, detail):
        self.audio_streams.append(detail)

    def addSubtitleStream(self, detail):
        self.subtitle_streams.append(detail)


class _FakeListItem(object):
    def __init__(self, label="", label2="", path=""):
        self.label = label
        self.label2 = label2
        self.path = path
        self.art = {}
        self.properties = {}
        self.context_menu = []
        self.subtitles = []
        self.content_lookup = True
        self._tag = _FakeVideoInfoTag()

    def setLabel2(self, v):
        self.label2 = v

    def getPath(self):
        return self.path

    def setArt(self, art):
        self.art = dict(art)

    def getVideoInfoTag(self):
        return self._tag

    def setProperty(self, k, v):
        self.properties[k] = v

    def setContentLookup(self, v):
        self.content_lookup = bool(v)

    def setSubtitles(self, subs):
        self.subtitles = list(subs)

    def addContextMenuItems(self, items):
        self.context_menu.extend(items)


class KodiStubEnv(object):
    """Isolated in-memory Kodi 21 stub environment for plugin.video.uhdnow."""

    KODI_MODS = ("xbmc", "xbmcgui", "xbmcplugin", "xbmcaddon", "xbmcvfs")
    ADDON_MODS = (
        "resources",
        "resources.lib",
        "resources.lib.constants",
        "resources.lib.errors",
        "resources.lib.i18n",
        "resources.lib.config",
        "resources.lib.state",
        "resources.lib.client",
        "resources.lib.auth",
        "resources.lib.domains",
        "resources.lib.danmu",
        "resources.lib.smart_view",
        "resources.lib.stream_proxy",
        "resources.lib.catalog",
        "resources.lib.playback",
        "resources.lib.ux",
        "resources.lib.ux.models",
        "resources.lib.ux.detail_dialog",
        "service",
        "main",
    )

    def __init__(self, settings=None, strings=None):
        self.profile = tempfile.mkdtemp(prefix="uhdnow-unit-")
        self.temp_dir = os.path.join(self.profile, "temp")
        os.makedirs(self.temp_dir, exist_ok=True)
        self.settings = {
            "api_base": "https://stream.example.invalid",
            "access_domain": "",
            "username": "",
            "password": "",
            "domain_id": "",
            "delivery_domain_id": "",
            "domain_name": "",
            "speed_test_size": "32",
            "library_mode": "0",
            "mode": "normal",
            "page_size": "40",
            "sort_by": "0",
            "sort_desc": "true",
            "detail_mode": "0",
            "reopen_detail_after_play": "true",
            "smart_view_mode": "1",
            "view_mode": "54",
            "root_view_mode": "52",
            "ask_version": "false",
            "prefer_version": "0",
            "prefer_sdr_fallback": "false",
            "auto_ext_sub": "true",
            "prefer_sub_lang": "0",
            "sync_progress": "true",
            "report_interval": "15",
            "danmu_enabled": "false",
            "danmu_auto_match": "true",
            "danmu_merge_sub": "true",
            "timeout": "15",
            "verify_ssl": "true",
            "cache_ttl": "10",
            "debug_log": "false",
        }
        if settings:
            self.settings.update(settings)
        self.strings = dict(strings or {})
        self.skin_dir = "skin.estuary"
        self.current_window_id = 10025
        self.current_dialog_id = 9999
        self.vfs_files = {}

        self.logs = []
        self.builtins = []
        self.notifications = []
        self.dir_batches = []
        self.end_calls = []
        self.resolved_calls = []
        self.set_content_calls = []
        self.window_props = {}
        self.info_labels = {}
        self.cond_vis = {}
        self.dialog_select_result = -1
        self.dialog_select_calls = []
        self.dialog_ok_calls = []
        self.dialog_textviewer_calls = []

        self._saved_modules = {}
        self._saved_sys_path = None

    def install(self):
        self._saved_sys_path = list(sys.path)
        # Ensure plugin.video.uhdnow is first so `resources.lib` resolves here
        sys.path = [p for p in sys.path if p != ADDON_DIR]
        sys.path.insert(0, ADDON_DIR)

        for name in self.KODI_MODS + self.ADDON_MODS:
            self._saved_modules[name] = sys.modules.get(name)
            sys.modules.pop(name, None)

        env = self

        # xbmc
        xbmc = types.ModuleType("xbmc")
        xbmc.LOGDEBUG = 0
        xbmc.LOGINFO = 1
        xbmc.LOGWARNING = 3
        xbmc.LOGERROR = 4
        xbmc.VideoStreamDetail = _FakeVideoStreamDetail
        xbmc.AudioStreamDetail = _FakeAudioStreamDetail
        xbmc.SubtitleStreamDetail = _FakeSubtitleStreamDetail
        xbmc.log = lambda msg, level=1: env.logs.append((msg, level))
        xbmc.executebuiltin = lambda cmd: env.builtins.append(cmd)
        xbmc.getInfoLabel = lambda k: env.info_labels.get(k, "")
        xbmc.getCondVisibility = lambda k: env.cond_vis.get(k, False)
        xbmc.getSkinDir = lambda: env.skin_dir

        class _Monitor(object):
            def __init__(self):
                pass

            def abortRequested(self):
                return False

            def waitForAbort(self, timeout=0):
                return True

            def onSettingsChanged(self):
                pass

        class _Player(object):
            def __init__(self):
                self._playing_file = ""
                self._time = 0.0
                self._total_time = 0.0
                self._is_playing = False

            def isPlayingVideo(self):
                return self._is_playing

            def getPlayingFile(self):
                return self._playing_file

            def getTime(self):
                return self._time

            def getTotalTime(self):
                return self._total_time

        xbmc.Monitor = _Monitor
        xbmc.Player = _Player

        # xbmcgui
        xbmcgui = types.ModuleType("xbmcgui")
        xbmcgui.NOTIFICATION_INFO = "info"
        xbmcgui.NOTIFICATION_WARNING = "warning"
        xbmcgui.NOTIFICATION_ERROR = "error"
        xbmcgui.INPUT_ALPHANUM = 0
        xbmcgui.INPUT_NUMERIC = 1
        xbmcgui.ALPHANUM_HIDE_INPUT = 2
        xbmcgui.ListItem = _FakeListItem
        xbmcgui.getCurrentWindowId = lambda: env.current_window_id
        xbmcgui.getCurrentWindowDialogId = lambda: env.current_dialog_id

        class _Window(object):
            def __init__(self, wid):
                self._wid = wid

            def getProperty(self, k):
                return env.window_props.get((self._wid, k), "")

            def setProperty(self, k, v):
                env.window_props[(self._wid, k)] = str(v)

            def clearProperty(self, k):
                env.window_props.pop((self._wid, k), None)

        class _Dialog(object):
            def notification(self, heading, msg, icon="", time_ms=0):
                env.notifications.append((heading, msg, icon))

            def select(self, heading, items, **kwargs):
                env.dialog_select_calls.append((heading, list(items), kwargs))
                return env.dialog_select_result

            def ok(self, heading, msg):
                env.dialog_ok_calls.append((heading, msg))
                return True

            def textviewer(self, heading, text):
                env.dialog_textviewer_calls.append((heading, text))

            def input(self, heading, **kwargs):
                return ""

            def yesno(self, heading, msg):
                return True

        class _DialogProgress(object):
            def create(self, heading, msg=""):
                pass

            def update(self, pct, msg=""):
                pass

            def iscanceled(self):
                return False

            def close(self):
                pass

        class _FakeControlList(object):
            def __init__(self):
                self.items = []
                self.selected = 0

            def reset(self):
                self.items = []
                self.selected = 0

            def addItems(self, items):
                self.items.extend(items)

            def selectItem(self, idx):
                self.selected = int(idx)

            def getSelectedPosition(self):
                return self.selected

        class _WindowXMLDialog(object):
            def __init__(self, *args, **kwargs):
                self._props = {}
                self._controls = {}
                self._focus_id = 2001
                self.close_calls = 0

            def setProperty(self, k, v):
                self._props[k] = str(v)

            def getProperty(self, k):
                return self._props.get(k, "")

            def getControl(self, cid):
                if cid not in self._controls:
                    self._controls[cid] = _FakeControlList()
                return self._controls[cid]

            def getFocusId(self):
                return self._focus_id

            def doModal(self):
                pass

            def close(self):
                self.close_calls += 1

        xbmcgui.Window = _Window
        xbmcgui.WindowXMLDialog = _WindowXMLDialog
        xbmcgui.Dialog = _Dialog
        xbmcgui.DialogProgress = _DialogProgress

        # xbmcplugin
        xbmcplugin = types.ModuleType("xbmcplugin")
        xbmcplugin.SORT_METHOD_UNSORTED = 40
        xbmcplugin.addSortMethod = lambda handle, method: None
        xbmcplugin.setContent = lambda handle, content: env.set_content_calls.append((handle, content))
        xbmcplugin.addDirectoryItems = lambda h, items, total=0: env.dir_batches.append((h, list(items), total))
        xbmcplugin.endOfDirectory = lambda h, succeeded=True, updateListing=False, cacheToDisc=False: (
            env.end_calls.append((h, succeeded, cacheToDisc))
        )
        xbmcplugin.setResolvedUrl = lambda h, succeeded, li: env.resolved_calls.append((h, succeeded, li))

        # xbmcaddon
        xbmcaddon = types.ModuleType("xbmcaddon")

        class _Addon(object):
            def __init__(self, addon_id="plugin.video.uhdnow"):
                self._id = addon_id

            def getAddonInfo(self, key):
                info = {
                    "id": self._id,
                    "name": "UHDNow",
                    "version": "1.0.0",
                    "profile": env.profile,
                    "path": ADDON_DIR,
                }
                return info.get(key, "")

            def getSetting(self, key):
                return str(env.settings.get(key, ""))

            def getSettingInt(self, key):
                return int(env.settings.get(key, 0))

            def getSettingBool(self, key):
                val = env.settings.get(key, False)
                if isinstance(val, bool):
                    return val
                return str(val).lower() in ("true", "1", "yes")

            def setSetting(self, key, val):
                env.settings[key] = str(val)

            def setSettingInt(self, key, val):
                env.settings[key] = str(int(val))

            def setSettingBool(self, key, val):
                env.settings[key] = "true" if val else "false"

            def getLocalizedString(self, sid):
                return env.strings.get(int(sid), "")

            def openSettings(self):
                pass

        xbmcaddon.Addon = _Addon

        # xbmcvfs
        xbmcvfs = types.ModuleType("xbmcvfs")

        def _translate(path):
            if path.startswith("special://profile/addon_data/"):
                return env.profile
            if path.startswith("special://temp/"):
                sub = path[len("special://temp/"):]
                return os.path.join(env.temp_dir, sub.replace("/", os.sep))
            return path

        class _VfsFile(object):
            def __init__(self, path, mode="r"):
                self._path = path
                self._mode = mode

            def read(self):
                return env.vfs_files.get(self._path, "")

            def close(self):
                pass

        xbmcvfs.translatePath = _translate
        xbmcvfs.exists = lambda p: p in env.vfs_files or os.path.exists(p)
        xbmcvfs.File = _VfsFile

        sys.modules["xbmc"] = xbmc
        sys.modules["xbmcgui"] = xbmcgui
        sys.modules["xbmcplugin"] = xbmcplugin
        sys.modules["xbmcaddon"] = xbmcaddon
        sys.modules["xbmcvfs"] = xbmcvfs
        return self

    def teardown(self):
        if self._saved_sys_path is not None:
            sys.path = self._saved_sys_path
        for name, mod in self._saved_modules.items():
            if mod is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = mod
        shutil.rmtree(self.profile, ignore_errors=True)


# ------------------------------------------------------------------ Base class
class _UhdNowTestCase(unittest.TestCase):
    EXTRA_SETTINGS = None
    EXTRA_STRINGS = None

    def setUp(self):
        self.env = KodiStubEnv(
            settings=self.EXTRA_SETTINGS,
            strings=self.EXTRA_STRINGS,
        ).install()

    def tearDown(self):
        self.env.teardown()


# ==============================================================================
# 1. constants, config, state
# ==============================================================================
class TestConstantsConfigState(_UhdNowTestCase):
    def test_constants_and_config_helpers(self):
        constants = importlib.import_module("resources.lib.constants")
        config = importlib.import_module("resources.lib.config")

        self.assertEqual(constants.ADDON_ID, "plugin.video.uhdnow")
        self.assertEqual(constants.PLAY_SESSION_PROP, "uhdnow.active_session")
        self.assertEqual(constants.API_PREFIX, "/api/v1/stream")
        self.assertEqual(constants.DANMU_PREFIX, "/api/v1/danmu")
        self.assertEqual(constants.DANMU_BUCKET_CAPACITY, 10)
        self.assertEqual(constants.DANMU_BUCKET_REFILL_SEC, 6.0)
        self.assertEqual(constants.DANMU_STARTUP_BUDGET, 3)

        self.assertEqual(config.normalize_base_url("stream.example.invalid/"), "https://stream.example.invalid")
        self.assertEqual(config.normalize_base_url("http://local:8080///"), "http://local:8080")
        self.assertEqual(config.get_access_domain(), "https://stream.example.invalid")

        self.assertTrue(config.verify_ssl())
        self.assertEqual(config.ssl_url_suffix(), "")
        self.env.settings["verify_ssl"] = "false"
        self.assertFalse(config.verify_ssl())
        self.assertEqual(config.ssl_url_suffix(), "|verifypeer=false")

        self.assertEqual(config.get_mode(), "normal")
        config.set_mode("anime")
        self.assertEqual(config.get_mode(), "anime")
        with self.assertRaises(ValueError):
            config.set_mode("invalid")

    def test_state_atomic_json_search_history_and_sync_queue(self):
        state = importlib.import_module("resources.lib.state")

        # Atomic JSON write/read with no leftover temp files
        state.save_json("sample.json", {"k": "v", "n": 42})
        self.assertEqual(state.load_json("sample.json", {}), {"k": "v", "n": 42})
        leftovers = [f for f in os.listdir(self.env.profile) if f.startswith(".tmp-")]
        self.assertEqual(leftovers, [])

        # Corrupt JSON returns default safely
        with open(os.path.join(self.env.profile, "bad.json"), "w", encoding="utf-8") as fh:
            fh.write("{corrupt")
        self.assertEqual(state.load_json("bad.json", {"fallback": 1}), {"fallback": 1})

        # Token persistence
        state.set_token("raw-tok-123", user_info={"username": "tester"}, auth_mode="code")
        self.assertEqual(state.get_token(), "raw-tok-123")
        self.assertEqual(state.get_user_info().get("username"), "tester")
        state.clear_token()
        self.assertEqual(state.get_token(), "")
        self.assertEqual(state.get_user_info().get("username"), "tester")

        # Search history dedup & order
        state.add_search_history("Dune")
        state.add_search_history("Interstellar")
        state.add_search_history("dune")
        hist = state.get_search_history()
        self.assertEqual(hist, ["dune", "Interstellar"])
        state.clear_search_history()
        self.assertEqual(state.get_search_history(), [])

        # Sync queue enqueue, cap & replace
        for i in range(5):
            state.enqueue_playback_event({"kind": "stopped", "item_id": "m%d" % i, "position_ms": i * 1000})
        q = state.get_playback_queue()
        self.assertEqual(len(q), 5)
        self.assertEqual(q[0]["item_id"], "m0")
        state.save_playback_queue([])
        self.assertEqual(state.get_playback_queue(), [])


# ==============================================================================
# 2. client & auth
# ==============================================================================
class TestClientAndAuth(_UhdNowTestCase):
    def test_raw_token_authorization_without_bearer(self):
        client_mod = importlib.import_module("resources.lib.client")
        client = client_mod.UhdClient(
            access_domain="https://stream.example.invalid",
            token="raw_token_xyz",
        )
        captured = {}

        def _fake_open(method, url, headers=None, body=None, timeout=None):
            captured["headers"] = dict(headers or {})
            return _FakeResponse(json.dumps({"ok": True, "data": {"id": "u1"}}))

        with mock.patch.object(client, "open_raw", side_effect=_fake_open):
            res = client.get_me()
        self.assertEqual(res, {"id": "u1"})
        self.assertEqual(captured["headers"]["Authorization"], "raw_token_xyz")
        self.assertFalse(captured["headers"]["Authorization"].startswith("Bearer "))

    def test_401_clears_token_and_403_preserves_token(self):
        client_mod = importlib.import_module("resources.lib.client")
        state = importlib.import_module("resources.lib.state")
        errors = importlib.import_module("resources.lib.errors")

        state.set_token("tok-persist")
        client = client_mod.UhdClient(access_domain="https://stream.example.invalid")

        # 403 MUST preserve token
        err403 = urllib.error.HTTPError(
            "https://stream.example.invalid/api/v1/stream/me/library",
            403, "Forbidden", _FakeHeaders(), io.BytesIO(b'{"msg":"quota exceeded"}'),
        )
        with mock.patch.object(client, "open_raw", side_effect=err403):
            with self.assertRaises(errors.ForbiddenError):
                client.get_me()
        self.assertEqual(state.get_token(), "tok-persist")
        self.assertEqual(client.token, "tok-persist")

        # 401 MUST clear token
        err401 = urllib.error.HTTPError(
            "https://stream.example.invalid/api/v1/stream/me/library",
            401, "Unauthorized", _FakeHeaders(), io.BytesIO(b'{"msg":"expired"}'),
        )
        with mock.patch.object(client, "open_raw", side_effect=err401):
            with self.assertRaises(errors.AuthError):
                client.get_me()
        self.assertEqual(state.get_token(), "")
        self.assertEqual(client.token, "")

    def test_login_code_preserves_leading_zeros_and_never_retries(self):
        client_mod = importlib.import_module("resources.lib.client")
        auth = importlib.import_module("resources.lib.auth")
        errors = importlib.import_module("resources.lib.errors")

        self.assertEqual(auth.sanitize_login_code("0012-3456"), "00123456")
        with self.assertRaises(errors.BadRequestError):
            auth.sanitize_login_code("1234567")

        client = client_mod.UhdClient(access_domain="https://stream.example.invalid")
        err502 = urllib.error.HTTPError(
            "https://stream.example.invalid/api/v1/stream/login/code",
            502, "Bad Gateway", _FakeHeaders(), io.BytesIO(b""),
        )
        with mock.patch.object(client, "open_raw", side_effect=err502) as m_open, \
                mock.patch("time.sleep"):
            with self.assertRaises(errors.NetworkError):
                auth.login_code(client, "00123456")
        # Strictly 1 call, NEVER retried!
        self.assertEqual(m_open.call_count, 1)

        # Successful login_code stores token
        ok_resp = _FakeResponse(json.dumps({"ok": True, "data": {"token": "code-tok-1"}}))
        sent_body = {}

        def _capture_post(method, url, headers=None, body=None, timeout=None):
            sent_body["body"] = body
            return ok_resp

        with mock.patch.object(client, "open_raw", side_effect=_capture_post):
            auth.login_code(client, "0001-2345")
        self.assertEqual(sent_body["body"], {"code": "00012345"})
        self.assertEqual(client.token, "code-tok-1")

    def test_dual_domain_urls_and_verifypeer_false(self):
        client_mod = importlib.import_module("resources.lib.client")
        client = client_mod.UhdClient(
            access_domain="https://stream.example.invalid",
            token="raw_tok",
            verify_ssl=False,
        )
        img = client.image_url("/images/poster/123.jpg")
        self.assertEqual(img, "https://stream.example.invalid/images/poster/123.jpg|verifypeer=false")
        self.assertNotIn("Authorization", img)

        dlv = client.delivery_url("/play/video/a1", delivery_host="https://cdn1.example.invalid")
        self.assertTrue(dlv.startswith("https://cdn1.example.invalid/play/video/a1|"))
        self.assertIn("Authorization=raw_tok", dlv)
        self.assertIn("verifypeer=false", dlv)

    def test_safe_redirect_handler_strips_auth_cross_origin(self):
        client_mod = importlib.import_module("resources.lib.client")
        handler = client_mod.SafeRedirectHandler()

        req = urllib.request.Request(
            "https://stream.example.invalid/api/v1/stream/test",
            headers={"Authorization": "raw_tok", "Cookie": "sid=1", "X-Custom": "keep"},
        )
        # Cross-origin redirect strips Authorization and Cookie
        cross_req = handler.redirect_request(
            req, None, 302, "Found", {}, "https://cdn2.example.invalid/file.mkv"
        )
        hdrs_lower = {k.lower() for k in list(cross_req.headers.keys()) + list(cross_req.unredirected_hdrs.keys())}
        self.assertNotIn("authorization", hdrs_lower)
        self.assertNotIn("cookie", hdrs_lower)
        self.assertIn("x-custom", hdrs_lower)

        # Same-origin redirect keeps Authorization
        same_req = handler.redirect_request(
            req, None, 302, "Found", {}, "https://stream.example.invalid/api/v1/stream/other"
        )
        same_hdrs_lower = {k.lower() for k in list(same_req.headers.keys()) + list(same_req.unredirected_hdrs.keys())}
        self.assertIn("authorization", same_hdrs_lower)

        # Disallowed scheme is blocked
        with self.assertRaises(urllib.error.HTTPError):
            handler.redirect_request(req, None, 302, "Found", {}, "file:///etc/passwd")


# ==============================================================================
# 3. domains
# ==============================================================================
class TestDomains(_UhdNowTestCase):
    def test_resolve_delivery_domain_uses_get_and_refreshes_on_404(self):
        client_mod = importlib.import_module("resources.lib.client")
        domains = importlib.import_module("resources.lib.domains")
        errors = importlib.import_module("resources.lib.errors")

        client = client_mod.UhdClient(
            access_domain="https://stream.example.invalid",
            token="tok",
        )
        calls = []

        def _fake_get(path, **kwargs):
            calls.append(path)
            if path.endswith("/dom_old/resolve"):
                raise errors.NotFoundError("not found", status_code=404)
            if path.endswith("/playback/domains"):
                return [{"id": "dom_new", "name": "Line B", "domain": "https://stream.example.invalid"}]
            if path.endswith("/dom_new/resolve"):
                return {"domain": "https://cdn-b.example.invalid"}
            raise AssertionError("unexpected GET %s" % path)

        with mock.patch.object(client, "get", side_effect=_fake_get):
            delivery = domains.resolve_delivery_domain(client, "dom_old")
        self.assertEqual(delivery, "https://cdn-b.example.invalid")
        self.assertEqual(calls, [
            "/api/v1/stream/playback/domains/dom_old/resolve",
            "/api/v1/stream/playback/domains",
            "/api/v1/stream/playback/domains/dom_new/resolve",
        ])

    def test_five_step_speedtest_and_nonfatal_report(self):
        client_mod = importlib.import_module("resources.lib.client")
        domains = importlib.import_module("resources.lib.domains")

        client = client_mod.UhdClient(
            access_domain="https://stream.example.invalid",
            token="tok",
        )
        dom = {"id": "dom1", "name": "HK Line", "domain": "https://stream.example.invalid"}
        post_calls = []

        def _fake_get(path, **kwargs):
            if path.endswith("/dom1/resolve"):
                return {"domain": "https://cdn-hk.example.invalid"}
            if path.endswith("/speed-test/network-info"):
                return {"display_location": "HK", "isp_name": "ISP", "scope": "global"}
            raise AssertionError("unexpected GET %s" % path)

        def _fake_post(path, body=None, **kwargs):
            post_calls.append((path, body))
            if path.endswith("/speed-test/session"):
                return {"session_id": "sess-1", "report_token": "rtok-1"}
            if path.endswith("/speed-test/report"):
                raise RuntimeError("report server hiccup")
            raise AssertionError("unexpected POST %s" % path)

        payload_chunk = b"x" * 65536
        dl_resp = _FakeResponse(
            chunks=[payload_chunk, payload_chunk, payload_chunk, payload_chunk],
            headers={"Content-Length": str(65536 * 4)},
        )

        # Deterministic monotonic clock advancing 0.1s per call
        t_vals = [100.0 + i * 0.1 for i in range(50)]

        with mock.patch.object(client, "get", side_effect=_fake_get), \
                mock.patch.object(client, "post", side_effect=_fake_post), \
                mock.patch.object(client, "open_raw", return_value=dl_resp) as m_raw, \
                mock.patch("time.monotonic", side_effect=t_vals):
            res = domains.run_domain_speedtest(client, dom, size_mib=32)

        self.assertFalse(res["canceled"])
        self.assertFalse(res["reported"])  # Step 4 failed, yet local result kept!
        self.assertGreater(res["average_mbps"], 0.0)
        self.assertGreater(res["stability"], 0.0)
        self.assertEqual(res["delivery_domain"], "https://cdn-hk.example.invalid")
        # Session uses size_mib; download uses size_mb
        self.assertEqual(post_calls[0][1]["size_mib"], 32)
        self.assertIn("size_mb=32", m_raw.call_args[0][1])
        self.assertIn("session_id=sess-1", m_raw.call_args[0][1])


# ==============================================================================
# 4. danmu
# ==============================================================================
class TestDanmu(_UhdNowTestCase):
    def test_token_bucket_rate_limiter_and_startup_budget(self):
        danmu = importlib.import_module("resources.lib.danmu")
        errors = importlib.import_module("resources.lib.errors")

        now = [1000.0]
        rl = danmu.DanmuRateLimiter(capacity=10, refill_seconds=6.0, clock=lambda: now[0])

        # Consume all 10 tokens
        for _ in range(10):
            self.assertTrue(rl.acquire())
        self.assertFalse(rl.acquire())

        # Advance 6s -> 1 token refilled
        now[0] += 6.0
        self.assertTrue(rl.acquire())
        self.assertFalse(rl.acquire())

        # 429 cooldown blocks until retry_after passes
        rl.record_429(retry_after=12.0)
        self.assertFalse(rl.can_acquire())
        now[0] += 11.0
        self.assertFalse(rl.can_acquire())
        now[0] += 7.0  # past cooldown + 1 refill
        self.assertTrue(rl.can_acquire())

        # Startup budget capped at 3 requests and path-token auth only (no Authorization header)
        captured_reqs = []

        class _FakeOpener(object):
            def open(self, req, timeout=8):
                captured_reqs.append(req)
                return _FakeResponse(b'{"matches":[]}', headers={"Content-Type": "application/json"})

        dc = danmu.DanmuClient(
            access_domain="https://stream.example.invalid",
            token="path_tok_99",
            rate_limiter=danmu.DanmuRateLimiter(capacity=10, refill_seconds=6.0, clock=lambda: now[0]),
            max_requests=3,
        )
        with mock.patch.object(danmu, "build_opener", return_value=_FakeOpener()):
            dc.match("Show S01E01.mkv")
            dc.search_anime("Show")
            dc.get_bangumi("100")
            with self.assertRaises(errors.RateLimitError):
                dc.get_comments("200")

        self.assertEqual(len(captured_reqs), 3)
        for req in captured_reqs:
            self.assertIn("/api/v1/danmu/path_tok_99/", req.full_url)
            hdrs_lower = {k.lower() for k in req.headers.keys()}
            self.assertNotIn("authorization", hdrs_lower)

    def test_danmu_parsing_color_ass_and_srt_merge(self):
        danmu = importlib.import_module("resources.lib.danmu")

        # JSON parsing
        json_payload = json.dumps({
            "comments": [
                {"p": "12.5,1,16711680,u1", "m": "Hello {world}"},
                {"p": "15.0,5,65280,u2", "m": "Top msg"},
                {"p": "20.0,4,255,u3", "m": "Bottom msg"},
            ]
        }).encode("utf-8")
        parsed_json = danmu.parse_danmu_payload(json_payload, "application/json")
        self.assertEqual(len(parsed_json), 3)
        self.assertEqual(parsed_json[0], (12.5, 1, 16711680, "Hello {world}"))

        # Bilibili XML parsing
        xml_payload = (
            '<?xml version="1.0" encoding="UTF-8"?><i>'
            '<d p="5.25,1,25,16777215,1700000000,0,abc,1">Bili Danmu</d>'
            '<d p="8.0,5,25,255,1700000000,0,abc,2">Blue Top</d>'
            '</i>'
        ).encode("utf-8")
        parsed_xml = danmu.parse_danmu_payload(xml_payload, "application/xml")
        self.assertEqual(parsed_xml, [(5.25, 1, 16777215, "Bili Danmu"), (8.0, 5, 255, "Blue Top")])

        # rgb_int_to_ass_bgr (&HBBGGRR&)
        self.assertEqual(danmu.rgb_int_to_ass_bgr(0xFF0000), "&H0000FF&")
        self.assertEqual(danmu.rgb_int_to_ass_bgr(0x00FF00), "&H00FF00&")
        self.assertEqual(danmu.rgb_int_to_ass_bgr(0x0000FF), "&HFF0000&")
        self.assertEqual(danmu.rgb_int_to_ass_bgr(0x112233), "&H332211&")

        # ASS generation
        conv = danmu.DanmuConverter(font_size=38, opacity=75, area=50, speed=10, max_density=1)
        ass_text = conv.convert(parsed_json)
        self.assertIn("[Script Info]", ass_text)
        self.assertIn("PlayResX: 1920", ass_text)
        self.assertIn("\\move(1920,", ass_text)
        self.assertIn("\\c&H0000FF&", ass_text)
        self.assertIn("\\an8\\pos(960,", ass_text)
        self.assertIn("\\an2\\pos(960,", ass_text)
        # Curly braces sanitized so override tags can't break
        self.assertNotIn("{world}", ass_text)

        # SRT -> ASS merge
        srt_text = (
            "1\n"
            "00:00:01,500 --> 00:00:04,000\n"
            "<i>First</i> line\n"
            "Second line\n"
        )
        merger = danmu.SubtitleMerger()
        merged = merger.merge(ass_text, base_sub_text=srt_text, base_sub_format="srt")
        self.assertIn("Style: SubLang,", merged)
        self.assertIn(r"Dialogue: 1,0:00:01.50,0:00:04.00,SubLang,,0,0,0,,{\i1}First{\i0} line\NSecond line", merged)


# ==============================================================================
# 5. catalog
# ==============================================================================
class TestCatalog(_UhdNowTestCase):
    def test_rating_duration_resume_ulid_season_shanghai_and_context_menu(self):
        catalog = importlib.import_module("resources.lib.catalog")
        client_mod = importlib.import_module("resources.lib.client")
        client = client_mod.UhdClient(access_domain="https://stream.example.invalid", token="tok")

        movie = {
            "id": "mov_01",
            "type": "movie",
            "title": "Test Film",
            "rating": 85,  # 85 -> 8.5
            "duration": 7200,  # seconds
            "release_year": 2024,
            "user_state": {"played": False, "position_ms": 90500, "favorite": True},
        }
        url, li, is_folder = catalog.make_media_item("plugin://plugin.video.uhdnow/", client, movie)
        self.assertFalse(is_folder)
        # Default detail_mode == 0 routes movies to movie_detail (IsPlayable=false)
        self.assertIn("action=movie_detail", url)
        self.assertEqual(li.properties.get("IsPlayable"), "false")

        tv_item = {"id": "tv_01", "type": "tv", "title": "Test Show"}
        tv_url, tv_li, tv_is_folder = catalog.make_media_item("plugin://plugin.video.uhdnow/", client, tv_item)
        self.assertFalse(tv_is_folder)
        self.assertIn("action=show_detail", tv_url)
        self.assertEqual(tv_li.properties.get("IsPlayable"), "false")

        # Classic folder mode (detail_mode == 1) routes movie -> play and tv -> tv_seasons
        self.env.settings["detail_mode"] = "1"
        url_classic, li_classic, is_folder_classic = catalog.make_media_item("plugin://plugin.video.uhdnow/", client, movie)
        self.assertFalse(is_folder_classic)
        self.assertIn("action=play", url_classic)
        self.assertEqual(li_classic.properties.get("IsPlayable"), "true")
        tv_url_c, _tv_li_c, tv_folder_c = catalog.make_media_item("plugin://plugin.video.uhdnow/", client, tv_item)
        self.assertTrue(tv_folder_c)
        self.assertIn("action=tv_seasons", tv_url_c)
        self.env.settings["detail_mode"] = "0"
        tag = li.getVideoInfoTag()
        self.assertAlmostEqual(tag.rating, 8.5, places=2)
        self.assertEqual(tag.duration, 7200)
        self.assertEqual(tag.resume_point, (90.5, 7200.0))
        self.assertEqual(tag.playcount, 0)

        # Context menu contains version picker, unfavorite, mark watched, credits, refresh
        cmds = [cmd for _lbl, cmd in li.context_menu]
        self.assertTrue(any("choose_version=1" in c for c in cmds))
        self.assertTrue(any("action=toggle_favorite" in c and "target=0" in c for c in cmds))
        self.assertTrue(any("action=toggle_played" in c and "target=1" in c for c in cmds))
        self.assertTrue(any("action=credits" in c for c in cmds))
        self.assertIn("Container.Refresh", cmds)

        # Season item uses SeasonCard.id (ULID), NOT season_number, as season_id
        season = {"id": "01JSEASONULID0000000000001", "season_number": 2, "title": "Season 2"}
        s_url, _s_li, s_folder = catalog.make_season_item("plugin://plugin.video.uhdnow/", client, "tv_1", season)
        self.assertTrue(s_folder)
        qs = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(s_url).query))
        self.assertEqual(qs["season_id"], "01JSEASONULID0000000000001")
        self.assertEqual(qs["season_number"], "2")

        # Shanghai timezone is UTC+8
        self.assertEqual(catalog.SHANGHAI_TZ.utcoffset(None), datetime.timedelta(hours=8))
        wd = catalog.shanghai_today_weekday()
        self.assertIn(wd, range(1, 8))

    def test_finish_directory_applies_smart_view(self):
        catalog = importlib.import_module("resources.lib.catalog")
        smart_view = importlib.import_module("resources.lib.smart_view")

        catalog.finish_directory(1, content="movies", items=[], view_bucket="movies")
        # SmartView v2 normalizes "movies" -> "media" and defers SetViewMode to service poll_and_learn
        self.assertEqual(self.env.window_props.get((10000, smart_view.PROP_BUCKET)), "media")
        self.assertNotIn("Container.SetViewMode(54)", self.env.builtins)


# ==============================================================================
# 6. playback
# ==============================================================================
class TestPlayback(_UhdNowTestCase):
    def test_two_line_picker_formatting_and_selection(self):
        playback = importlib.import_module("resources.lib.playback")

        v_4k = {
            "asset_id": "a_4k",
            "resolution": 2160,
            "encoding": "hevc",
            "bit_depth": 10,
            "dolby_vision": {"profile": 8, "rpu_present": True, "bl_compat_id": 1},
            "audio_tracks": [{"codec_name": "truehd", "profile": "TrueHD Atmos", "channels": 8, "language": "eng", "is_default": True}],
            "subtitle_tracks": [{"language": "chi"}, {"language": "eng"}],
            "file_size": int(45.5 * (1024 ** 3)),
            "bit_rate": 62000000,
            "container": "mkv",
            "display_name": "Movie.2024.2160p.REMUX.mkv",
        }
        v_1080 = {
            "asset_id": "a_1080",
            "resolution": 1080,
            "encoding": "h264",
            "video_range": "SDR",
            "file_size": int(8.0 * (1024 ** 3)),
            "bit_rate": 12000000,
            "container": "mkv",
            "display_name": "Movie.2024.1080p.WEB.mkv",
        }
        line1, line2 = playback.format_version_lines(v_4k)
        self.assertIn("4K", line1)
        self.assertIn("DV P8/HDR10", line1)
        self.assertIn("HEVC 10bit", line1)
        self.assertIn("TrueHD Atmos 7.1 eng", line1)
        self.assertIn("45.5 GB", line1)
        self.assertIn("MKV", line1)
        self.assertIn("Movie.2024.2160p.REMUX.mkv", line2)
        self.assertIn("62.0 Mbps", line2)
        self.assertIn("SUB×2", line2)

        # Interactive picker passes useDetails=True and returns chosen asset
        self.env.dialog_select_result = 1
        picked = playback.choose_version([v_1080, v_4k], ask=True)
        self.assertEqual(picked["asset_id"], "a_1080")  # sorted 4K first -> idx 1 is 1080p
        self.assertTrue(self.env.dialog_select_calls[0][2].get("useDetails"))

        # Auto-select with prefer_sdr_fallback=True chooses SDR 1080p over DV 4K
        self.env.settings["ask_version"] = "false"
        self.env.settings["prefer_sdr_fallback"] = "true"
        auto_picked = playback.choose_version([v_4k, v_1080], ask=False)
        self.assertEqual(auto_picked["asset_id"], "a_1080")

    def test_route_play_stages_session_prop_before_set_resolved_url(self):
        playback = importlib.import_module("resources.lib.playback")
        client_mod = importlib.import_module("resources.lib.client")
        constants = importlib.import_module("resources.lib.constants")
        state = importlib.import_module("resources.lib.state")
        domains = importlib.import_module("resources.lib.domains")

        state.set_token("play_tok")
        self.env.settings["ask_version"] = "false"
        client = client_mod.UhdClient(access_domain="https://stream.example.invalid", token="play_tok")
        client.get_movie_assets = mock.Mock(return_value={
            "videos": [{
                "asset_id": "asset_99",
                "play_url": "/play/video/asset_99?sig=abc",
                "resolution": 2160,
                "duration": 5400,
                "display_name": "Film.mkv",
            }],
            "subtitles": [],
        })

        prop_at_resolve = {}
        orig_set_resolved = sys.modules["xbmcplugin"].setResolvedUrl

        def _spy_set_resolved(h, ok, li):
            prop_at_resolve["raw"] = self.env.window_props.get((10000, constants.PLAY_SESSION_PROP), "")
            return orig_set_resolved(h, ok, li)

        sys.modules["xbmcplugin"].setResolvedUrl = _spy_set_resolved
        with mock.patch.object(domains, "get_active_delivery_host", return_value="https://cdn1.example.invalid"):
            playback.route_play(7, client, {"item_type": "movie", "item_id": "mov_99", "title": "Film"})

        self.assertEqual(len(self.env.resolved_calls), 1)
        self.assertTrue(self.env.resolved_calls[0][1])
        self.assertTrue(prop_at_resolve["raw"], "PLAY_SESSION_PROP must be set BEFORE setResolvedUrl")
        payload = json.loads(prop_at_resolve["raw"])
        self.assertEqual(payload["asset_id"], "asset_99")
        self.assertEqual(payload["stream_fingerprint"], "https://cdn1.example.invalid/play/video/asset_99")


# ==============================================================================
# 7. service
# ==============================================================================
class TestService(_UhdNowTestCase):
    def test_coalescing_report_queue(self):
        service = importlib.import_module("service")
        q = service.CoalescingReportQueue()

        # Multiple progress events coalesce to latest
        q.push_progress(service.ReportEvent("progress", "s1", "movie", "m1", "a1", 10000))
        q.push_progress(service.ReportEvent("progress", "s1", "movie", "m1", "a1", 25000))
        ev = q.pop(timeout=0.05)
        self.assertEqual(ev.kind, "progress")
        self.assertEqual(ev.position_ms, 25000)

        # Terminal event clears pending progress of same session and delivers FIFO
        q.push_progress(service.ReportEvent("progress", "s2", "movie", "m2", "a2", 30000))
        q.push_terminal(service.ReportEvent("stopped", "s2", "movie", "m2", "a2", 35000))
        q.push_terminal(service.ReportEvent("finished", "s3", "episode", "e3", "a3", 60000))

        t1 = q.pop(timeout=0.05)
        t2 = q.pop(timeout=0.05)
        self.assertEqual((t1.kind, t1.position_ms), ("stopped", 35000))
        self.assertEqual((t2.kind, t2.position_ms), ("finished", 60000))
        self.assertIsNone(q.pop(timeout=0.01))

    def test_player_fingerprint_anti_crosstalk_and_ms_reporting(self):
        service = importlib.import_module("service")
        constants = importlib.import_module("resources.lib.constants")

        self.assertEqual(
            service.normalize_stream_fingerprint("https://cdn1.example.invalid/play/video/a1?sig=1|Authorization=tok"),
            "https://cdn1.example.invalid/play/video/a1",
        )
        self.assertEqual(service.clamp_position_ms(-50), 0)
        self.assertEqual(service.clamp_position_ms(999999999999), service.MAX_POSITION_MS)

        q = service.CoalescingReportQueue()
        player = service.UHDPlayer(q)

        # Unrelated stream must NOT claim session
        self.env.window_props[(10000, constants.PLAY_SESSION_PROP)] = json.dumps({
            "session_nonce": "n1",
            "item_type": "movie",
            "item_id": "m1",
            "asset_id": "a1",
            "duration_sec": 3600,
            "stream_fingerprint": "https://cdn1.example.invalid/play/video/a1",
            "created_at": 1e12,
        })
        player._playing_file = "https://other.example.invalid/unrelated.mkv"
        player.onAVStarted()
        self.assertIsNone(player._session)
        self.assertIn((10000, constants.PLAY_SESSION_PROP), self.env.window_props)

        # Matching stream claims session, reports progress/stopped/finished in ms
        player._playing_file = "https://cdn1.example.invalid/play/video/a1?sig=2|Authorization=tok"
        player._time = 123.456
        player._total_time = 3600.0
        player._is_playing = True
        player.onAVStarted()
        self.assertIsNotNone(player._session)
        self.assertNotIn((10000, constants.PLAY_SESSION_PROP), self.env.window_props)

        player.onPlayBackPaused()
        ev_prog = q.pop(timeout=0.05)
        self.assertEqual(ev_prog.kind, "progress")
        self.assertEqual(ev_prog.position_ms, 123456)

        player._time = 3590.0
        player.onPlayBackEnded()
        ev_fin = q.pop(timeout=0.05)
        self.assertEqual(ev_fin.kind, "finished")
        self.assertEqual(ev_fin.position_ms, 3600000)


# ==============================================================================
# 8. smart_view
# ==============================================================================
class TestSmartView(_UhdNowTestCase):
    def test_xml_views_parsing_and_fallback(self):
        smart_view = importlib.import_module("resources.lib.smart_view")
        mgr = smart_view.SmartViewManager()

        # Custom skin MyVideoNav.xml with <views>
        self.env.skin_dir = "skin.arctic.fuse"
        self.env.vfs_files["special://skin/xml/MyVideoNav.xml"] = (
            "<window><views>50, 501, 502, 501, bad, 55</views></window>"
        )
        ids = mgr.discover_skin_view_ids()
        self.assertEqual(ids, [50, 501, 502, 55])

        # Control.IsVisible detection
        self.env.cond_vis["Control.IsVisible(502)"] = True
        self.assertEqual(mgr.detect_active_view_id(), 502)

        # Skin without XML falls back to FALLBACK_VIEW_IDS
        self.env.skin_dir = "skin.nimbus"
        self.env.vfs_files.clear()
        self.assertEqual(mgr.discover_skin_view_ids(), list(smart_view.FALLBACK_VIEW_IDS))

    def test_cooldown_debounce_learn_apply_and_reset(self):
        smart_view = importlib.import_module("resources.lib.smart_view")
        mgr = smart_view.SmartViewManager()

        self.env.skin_dir = "skin.arctic.fuse"
        self.env.vfs_files["special://skin/xml/MyVideoNav.xml"] = (
            "<window><views>50,51,501</views></window>"
        )
        self.env.info_labels["Container.FolderPath"] = "plugin://plugin.video.uhdnow/?action=movies"
        self.env.info_labels["Container.Viewmode"] = "Poster Wall"

        t = [100.0]
        with mock.patch("time.monotonic", side_effect=lambda: t[0]):
            # Route-side apply_view records normalized bucket hint ("media")
            mgr.apply_view("movies")
            self.assertEqual(self.env.window_props[(10000, smart_view.PROP_BUCKET)], "media")

            # First tick on new path establishes baseline view 50 (no saved view on arctic.fuse yet)
            self.env.cond_vis = {"Control.IsVisible(50)": True}
            t[0] = 100.5
            mgr.poll_and_learn()
            self.assertIsNone(mgr.get_saved_view("media"))

            # User switches from 50 -> 501 on same folder
            t[0] = 102.0
            self.env.cond_vis = {"Control.IsVisible(501)": True}
            mgr.poll_and_learn()  # starts debounce timer
            self.assertIsNone(mgr.get_saved_view("media"))

            # Before debounce elapses (0.2s < 0.45s) -> still not saved
            t[0] = 102.2
            mgr.poll_and_learn()
            self.assertIsNone(mgr.get_saved_view("media"))

            # After debounce elapses (0.6s >= 0.45s) -> saved under canonical "media"!
            t[0] = 102.6
            mgr.poll_and_learn()
            self.assertEqual(mgr.get_saved_view("media"), 501)
            self.assertEqual(mgr.get_saved_view("movies"), 501)
            self.assertEqual(mgr.get_saved_view("tvshows"), 501)

            # Navigating to another media folder (action=tv) auto-applies 501 via poll_and_learn!
            self.env.builtins.clear()
            self.env.info_labels["Container.FolderPath"] = "plugin://plugin.video.uhdnow/?action=tv"
            self.env.cond_vis = {"Control.IsVisible(50)": True}
            t[0] = 103.0
            mgr.poll_and_learn()
            self.assertIn("Container.SetViewMode(501)", self.env.builtins)

            # During cooldown after auto-apply, view delta is NOT learned
            self.env.cond_vis = {"Control.IsVisible(501)": True}
            t[0] = 103.4
            mgr.poll_and_learn()
            self.assertEqual(mgr.get_saved_view("media"), 501)

        # Skin isolation: another skin does not inherit Arctic Fuse's 501
        self.env.skin_dir = "skin.nimbus"
        self.assertIsNone(mgr.get_saved_view("media"))

        # Reset current skin only preserves other skins
        mgr.set_saved_view("movies", 55, view_name="Wide")
        self.assertEqual(mgr.get_saved_view("media"), 55)
        mgr.reset_views(current_skin_only=True)
        self.assertIsNone(mgr.get_saved_view("media"))
        self.assertEqual(mgr.get_saved_view("media", skin_id="skin.arctic.fuse"), 501)

        # Mode 0 disables SmartView completely
        self.env.skin_dir = "skin.arctic.fuse"
        self.env.settings["smart_view_mode"] = "0"
        self.env.builtins.clear()
        self.env.info_labels["Container.FolderPath"] = "plugin://plugin.video.uhdnow/?action=hot"
        self.env.cond_vis = {"Control.IsVisible(50)": True}
        mgr.poll_and_learn()
        self.assertEqual(self.env.builtins, [])

    def test_smart_view_v2_bucket_normalization_path_resolution_and_retry(self):
        smart_view = importlib.import_module("resources.lib.smart_view")

        # Bucket normalization
        self.assertEqual(smart_view.normalize_bucket("home"), "home")
        self.assertEqual(smart_view.normalize_bucket("episodes"), "episodes")
        for legacy in ("media", "movies", "tvshows", "seasons", "search", "people", "collections", "videos"):
            self.assertEqual(smart_view.normalize_bucket(legacy), "media")
        self.assertEqual(smart_view.normalize_bucket("unknown"), "")

        # Path resolution
        self.assertEqual(smart_view.resolve_bucket_for_path("plugin://plugin.video.uhdnow/"), "home")
        self.assertEqual(smart_view.resolve_bucket_for_path("plugin://plugin.video.uhdnow/?action=home"), "home")
        self.assertEqual(smart_view.resolve_bucket_for_path("plugin://plugin.video.uhdnow/?action=episodes"), "episodes")
        self.assertEqual(smart_view.resolve_bucket_for_path("plugin://plugin.video.uhdnow/?action=season_episodes&tv_id=1"), "episodes")
        for act in ("movies", "tv", "hot", "genres", "search_hub", "favorites_hub", "calendar_days", "collection_items", "account_hub"):
            self.assertEqual(
                smart_view.resolve_bucket_for_path("plugin://plugin.video.uhdnow/?action=%s" % act),
                "media",
            )
        self.assertEqual(smart_view.resolve_bucket_for_path("plugin://plugin.video.other/?action=movies"), "")

        # Auto-apply retry up to 3 ticks if skin lags behind, and Back navigation re-applies
        mgr = smart_view.SmartViewManager()
        self.env.skin_dir = "skin.estuary"
        self.env.vfs_files["special://skin/xml/MyVideoNav.xml"] = "<window><views>50,52,54,55</views></window>"
        t = [200.0]
        with mock.patch("time.monotonic", side_effect=lambda: t[0]):
            self.env.info_labels["Container.FolderPath"] = "plugin://plugin.video.uhdnow/?action=movies"
            self.env.cond_vis = {"Control.IsVisible(50)": True}
            mgr.poll_and_learn()  # attempt 1 -> SetViewMode(54)
            t[0] = 200.4
            mgr.poll_and_learn()  # still 50 -> attempt 2 -> SetViewMode(54)
            t[0] = 200.8
            self.env.cond_vis = {"Control.IsVisible(54)": True}
            mgr.poll_and_learn()  # now 54 -> settled!
            self.assertEqual(self.env.builtins.count("Container.SetViewMode(54)"), 2)

            # Back navigation to home -> auto-applies 52 (IconWall)
            self.env.builtins.clear()
            self.env.info_labels["Container.FolderPath"] = "plugin://plugin.video.uhdnow/"
            self.env.cond_vis = {"Control.IsVisible(50)": True}
            t[0] = 202.5
            mgr.poll_and_learn()
            self.assertEqual(self.env.builtins, ["Container.SetViewMode(52)"])

    def test_estuary_default_view_modes_iconwall_and_infowall(self):
        smart_view = importlib.import_module("resources.lib.smart_view")
        mgr = smart_view.SmartViewManager()
        self.env.skin_dir = "skin.estuary"

        # Home defaults to 52 (IconWall)
        self.assertEqual(mgr.get_saved_view("home"), 52)
        # Media libraries default to 54 (InfoWall)
        for bucket in ("movies", "tvshows", "seasons", "episodes", "search", "people", "collections"):
            self.assertEqual(mgr.get_saved_view(bucket), 54, "bucket=%s" % bucket)

        # User-learned override supersedes default
        mgr.set_saved_view("home", 55, view_name="WideList")
        self.assertEqual(mgr.get_saved_view("home"), 55)


# ==============================================================================
# 9. Detail Dialogs, In-Dialog Version Selection, Stream URL Hardening & Reopen
# ==============================================================================
class TestDetailDialogsAndHardening(_UhdNowTestCase):
    def test_build_kodi_stream_url_curl_hardening(self):
        playback = importlib.import_module("resources.lib.playback")

        url_ssl, fp = playback.build_kodi_stream_url(
            "https://cdn1.example.invalid",
            "/play/video/a1?sig=xyz",
            "tok123",
            True,
        )
        self.assertEqual(fp, "https://cdn1.example.invalid/play/video/a1")
        self.assertIn("|", url_ssl)
        pipe = url_ssl.split("|", 1)[1]
        self.assertIn("Authorization=tok123", pipe)
        self.assertIn("User-Agent=UHDNow-Kodi%2F1.0", pipe)
        self.assertIn("connection-timeout=30", pipe)
        self.assertIn("seekable=1", pipe)
        self.assertNotIn("verifypeer=false", pipe)

        url_nossl, _ = playback.build_kodi_stream_url(
            "https://cdn1.example.invalid",
            "/play/video/a1",
            "tok123",
            False,
        )
        self.assertIn("verifypeer=false", url_nossl.split("|", 1)[1])

    def test_detail_skin_xml_and_assets_exist(self):
        import xml.etree.ElementTree as ET

        skin_dir = os.path.join(ADDON_DIR, "resources", "skins", "Default")
        for xml_name, required_ids in (
            ("UhdShowDetail.xml", {"2001", "2002", "2003", "2004", "1001", "1002", "1003"}),
            ("UhdMovieDetail.xml", {"2001", "2002", "2003", "2004", "1003", "1004"}),
        ):
            xml_path = os.path.join(skin_dir, "1080i", xml_name)
            self.assertTrue(os.path.isfile(xml_path), "missing %s" % xml_path)
            root = ET.parse(xml_path).getroot()
            ids = {c.get("id") for c in root.iter("control") if c.get("id")}
            self.assertTrue(required_ids.issubset(ids), "%s missing %s" % (xml_name, required_ids - ids))

        for png_name in ("panel_dark.png", "panel_card.png", "panel_focus.png", "white.png"):
            self.assertTrue(os.path.isfile(os.path.join(skin_dir, "media", png_name)))

    def test_movie_detail_in_dialog_version_picker_does_not_close(self):
        models = importlib.import_module("resources.lib.ux.models")
        dd = importlib.import_module("resources.lib.ux.detail_dialog")
        constants = importlib.import_module("resources.lib.constants")

        v1 = models.DetailVersion(version_id="asset_4k", label="4K · DV · HEVC", sublabel="Movie.4K.mkv", badges=["4K", "DV"])
        v2 = models.DetailVersion(version_id="asset_1080", label="1080p · SDR · H.264", sublabel="Movie.1080p.mkv", badges=["1080p", "SDR"])

        class _StubProvider(models.DetailProvider):
            def __init__(self):
                self.load_versions_calls = []

            def load_detail(self, item_id, media_type):
                return models.DetailMedia(item_id=item_id, media_type="movie", title="Dune")

            def load_versions(self, target_id, media_type):
                self.load_versions_calls.append((target_id, media_type))
                return [v1, v2]

        prov = _StubProvider()
        dlg = dd.MovieDetailDialog("UhdMovieDetail.xml", ADDON_DIR, "Default", "1080i", provider=prov, item_id="mov_1")
        dlg.media = prov.load_detail("mov_1", "movie")

        # User clicks Switch Version (2002) and picks index 1 (1080p)
        self.env.dialog_select_result = 1
        dlg.onClick(dd.BTN_MOVIE_VERSION)

        # Dialog MUST remain open!
        self.assertFalse(dlg._closed.is_set())
        self.assertEqual(dlg.close_calls, 0)
        self.assertIsNone(dlg.result)
        self.assertEqual(prov.load_versions_calls, [("mov_1", "movie")])
        self.assertEqual(len(self.env.dialog_select_calls), 1)
        self.assertTrue(self.env.dialog_select_calls[0][2].get("useDetails"))
        self.assertEqual(dlg.selected_version_id, "asset_1080")
        self.assertEqual(dlg.getProperty("btn_version"), "1080p · SDR · H.264")

        # Now user clicks Play -> closes with selected asset_id and sets REOPEN_DETAIL_PROP
        dlg.onClick(dd.BTN_PLAY)
        self.assertTrue(dlg._closed.is_set())
        self.assertEqual(dlg.result["action"], "play")
        self.assertEqual(dlg.result["asset_id"], "asset_1080")
        reopen = json.loads(self.env.window_props[(10000, constants.REOPEN_DETAIL_PROP)])
        self.assertEqual(reopen["media_type"], "movie")
        self.assertEqual(reopen["item_id"], "mov_1")

    def test_show_detail_in_dialog_version_picker_does_not_close_and_single_version_shows(self):
        models = importlib.import_module("resources.lib.ux.models")
        dd = importlib.import_module("resources.lib.ux.detail_dialog")

        ep1 = models.DetailEpisode(episode_id="ep_01", title="Pilot", season_number=1, episode_number=1)
        only_ver = models.DetailVersion(version_id="ep_asset_4k", label="4K · HDR10", sublabel="S01E01.mkv", badges=["4K", "HDR10"])

        class _StubProvider(models.DetailProvider):
            def __init__(self):
                self.load_versions_calls = []

            def load_detail(self, item_id, media_type):
                return models.DetailMedia(item_id=item_id, media_type="tvshow", title="Show", next_episode=ep1)

            def load_versions(self, target_id, media_type):
                self.load_versions_calls.append((target_id, media_type))
                return [only_ver]

        prov = _StubProvider()
        dlg = dd.ShowDetailDialog("UhdShowDetail.xml", ADDON_DIR, "Default", "1080i", provider=prov, item_id="tv_1")
        dlg.media = prov.load_detail("tv_1", "tvshow")
        dlg._episodes = [ep1]

        # Even with 1 version, picker is shown ON TOP of open dialog and NEVER closes it
        self.env.dialog_select_result = 0
        dlg.onClick(dd.BTN_SHOW_VERSION)

        self.assertFalse(dlg._closed.is_set())
        self.assertEqual(dlg.close_calls, 0)
        self.assertIsNone(dlg.result)
        self.assertEqual(prov.load_versions_calls, [("ep_01", "episode")])
        self.assertEqual(len(self.env.dialog_select_calls), 1)
        self.assertEqual(dlg._episode_versions.get("ep_01"), "ep_asset_4k")
        self.assertEqual(dlg.getProperty("btn_version"), "4K · HDR10")

        # Clicking Play passes the selected episode asset_id
        dlg.onClick(dd.BTN_PLAY)
        self.assertTrue(dlg._closed.is_set())
        self.assertEqual(dlg.result["action"], "play")
        self.assertEqual(dlg.result["item_type"], "episode")
        self.assertEqual(dlg.result["item_id"], "ep_01")
        self.assertEqual(dlg.result["asset_id"], "ep_asset_4k")

    def test_service_reopens_detail_after_playback_stop(self):
        service = importlib.import_module("service")
        constants = importlib.import_module("resources.lib.constants")

        q = service.CoalescingReportQueue()
        player = service.UHDPlayer(q)
        self.env.window_props[(10000, constants.PLAY_SESSION_PROP)] = json.dumps({
            "session_nonce": "n99",
            "item_type": "movie",
            "item_id": "mov_99",
            "asset_id": "a99",
            "duration_sec": 3600,
            "stream_fingerprint": "https://cdn1.example.invalid/play/video/a99",
            "created_at": 1e12,
        })
        self.env.window_props[(10000, constants.REOPEN_DETAIL_PROP)] = json.dumps({
            "media_type": "movie",
            "item_id": "mov_99",
            "season_id": "",
            "ts": 1e12,
        })
        player._playing_file = "https://cdn1.example.invalid/play/video/a99|Authorization=tok"
        player.onAVStarted()
        player.onPlayBackStopped()

        self.assertNotIn((10000, constants.REOPEN_DETAIL_PROP), self.env.window_props)
        self.assertTrue(
            any("action=movie_detail" in cmd and "item_id=mov_99" in cmd for cmd in self.env.builtins)
        )


# ==============================================================================
# 10. Local HTTP/1.1 Stream Proxy, Focus XML & Next-Episode Version Selection
# ==============================================================================
class TestStreamProxyAndNextEpisode(_UhdNowTestCase):
    def test_stream_proxy_head_range_and_auto_resume_on_drop(self):
        import http.client
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading

        stream_proxy = importlib.import_module("resources.lib.stream_proxy")
        playback = importlib.import_module("resources.lib.playback")
        service = importlib.import_module("service")
        constants = importlib.import_module("resources.lib.constants")

        payload = bytes(bytearray((i * 31) % 256 for i in range(180000)))
        drop_state = {"get_count": 0, "auth_headers": []}

        class _FlakyUpstreamHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                drop_state["auth_headers"].append(self.headers.get("Authorization") or "")
                rng = self.headers.get("Range") or ""
                if rng == "bytes=0-0":
                    self.send_response(206)
                    self.send_header("Content-Type", "video/x-matroska")
                    self.send_header("Content-Range", "bytes 0-0/%d" % len(payload))
                    self.send_header("Content-Length", "1")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(payload[:1])
                    return

                # Parse bytes=start-end
                spec = rng.replace("bytes=", "")
                s_str, e_str = spec.split("-", 1)
                start = int(s_str) if s_str else 0
                end = int(e_str) if e_str else (len(payload) - 1)
                end = min(end, len(payload) - 1)
                chunk = payload[start:end + 1]

                drop_state["get_count"] += 1
                self.send_response(206)
                self.send_header("Content-Type", "video/x-matroska")
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, len(payload)))
                self.send_header("Content-Length", str(len(chunk)))
                self.send_header("Connection", "close")
                self.end_headers()

                if drop_state["get_count"] == 1 and len(chunk) > 20000:
                    # Simulate Cloudflare early TCP cut after 20,000 bytes!
                    self.wfile.write(chunk[:20000])
                    self.wfile.flush()
                    return

                self.wfile.write(chunk)
                self.wfile.flush()

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), _FlakyUpstreamHandler)
        upstream.daemon_threads = True
        up_port = upstream.server_address[1]
        up_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        up_thread.start()

        proxy = stream_proxy.StreamProxyServer()
        try:
            port = proxy.start()
            self.assertGreater(port, 0)
            self.assertEqual(self.env.window_props[(10000, constants.PROXY_PORT_PROP)], str(port))
            self.assertEqual(self.env.window_props[(10000, constants.PROXY_SECRET_PROP)], proxy.secret)

            # Wrap via playback helper
            kodi_url, fp, sid = playback.wrap_with_local_proxy(
                "http://127.0.0.1:%d" % up_port,
                "/play/video/asset_flaky",
                "tok_abc",
                True,
                asset_id="asset_flaky",
            )
            self.assertEqual(fp, "http://127.0.0.1:%d/play/video/asset_flaky" % up_port)
            self.assertTrue(kodi_url.startswith("http://127.0.0.1:%d/stream/%s?s=" % (port, sid)))

            # Wrong secret -> 403
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("HEAD", "/stream/%s?s=wrong" % sid)
            r403 = conn.getresponse()
            r403.read()
            conn.close()
            self.assertEqual(r403.status, 403)

            # Valid HEAD
            parsed_proxy = urllib.parse.urlsplit(kodi_url)
            target = "%s?%s" % (parsed_proxy.path, parsed_proxy.query)
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("HEAD", target)
            r_head = conn.getresponse()
            r_head.read()
            conn.close()
            self.assertEqual(r_head.status, 200)
            self.assertEqual(r_head.getheader("Accept-Ranges"), "bytes")
            self.assertEqual(r_head.getheader("Content-Length"), str(len(payload)))
            self.assertEqual(r_head.getheader("Content-Type"), "video/x-matroska")

            # Range GET that triggers simulated upstream drop at 20,000 bytes and seamlessly resumes!
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            conn.request("GET", target, headers={"Range": "bytes=1000-140999"})
            r_get = conn.getresponse()
            received = r_get.read()
            conn.close()
            self.assertEqual(r_get.status, 206)
            self.assertEqual(r_get.getheader("Content-Range"), "bytes 1000-140999/%d" % len(payload))
            self.assertEqual(len(received), 140000)
            self.assertEqual(received, payload[1000:141000])
            self.assertGreaterEqual(drop_state["get_count"], 2)
            self.assertTrue(all(h == "tok_abc" for h in drop_state["auth_headers"]))

            # UHDPlayer._claim_and_verify matches proxy URL via proxy_stream_id
            q = service.CoalescingReportQueue()
            player = service.UHDPlayer(q)
            self.env.window_props[(10000, constants.PLAY_SESSION_PROP)] = json.dumps({
                "session_nonce": "np1",
                "item_type": "movie",
                "item_id": "m1",
                "asset_id": "asset_flaky",
                "duration_sec": 3600,
                "stream_fingerprint": fp,
                "proxy_stream_id": sid,
                "created_at": 1e12,
            })
            player._playing_file = kodi_url
            player.onAVStarted()
            self.assertIsNotNone(player._session)
            self.assertEqual(player._session["asset_id"], "asset_flaky")
        finally:
            proxy.stop()
            upstream.shutdown()
            upstream.server_close()

        self.assertNotIn((10000, constants.PROXY_PORT_PROP), self.env.window_props)
        self.assertNotIn((10000, constants.PROXY_SECRET_PROP), self.env.window_props)

    def test_next_episode_resolution_matched_and_highest_bitrate_fallback(self):
        playback = importlib.import_module("resources.lib.playback")
        state = importlib.import_module("resources.lib.state")
        models = importlib.import_module("resources.lib.ux.models")
        dd = importlib.import_module("resources.lib.ux.detail_dialog")

        self.assertEqual(playback.normalize_resolution_tier({"resolution": 2160}), 2160)
        self.assertEqual(playback.normalize_resolution_tier({"height": 1080}), 1080)
        self.assertEqual(playback.normalize_resolution_tier({"resolution": 4320}), 4320)
        self.assertEqual(playback.normalize_resolution_tier({"height": 720}), 720)

        v_4k_hi = {"asset_id": "4k_hi", "resolution": 2160, "bit_rate": 60000000, "file_size": 40000}
        v_1080_lo = {"asset_id": "1080_lo", "resolution": 1080, "bit_rate": 8000000, "file_size": 8000}
        v_1080_hi = {"asset_id": "1080_hi", "resolution": 1080, "bit_rate": 16000000, "file_size": 15000}
        v_720 = {"asset_id": "720_hi", "resolution": 720, "bit_rate": 5000000, "file_size": 4000}

        # Preferred 1080p -> picks 1080p with HIGHEST bitrate (1080_hi), NOT 4K!
        picked = playback.select_next_episode_version([v_4k_hi, v_1080_lo, v_1080_hi, v_720], preferred_resolution=1080)
        self.assertEqual(picked["asset_id"], "1080_hi")

        # Preferred 1440p unavailable -> falls back to highest resolution + highest bitrate (4k_hi)
        fallback = playback.select_next_episode_version([v_4k_hi, v_1080_lo, v_1080_hi, v_720], preferred_resolution=1440)
        self.assertEqual(fallback["asset_id"], "4k_hi")

        # Preferred 2160p unavailable -> falls back to 1080_hi
        fallback2 = playback.select_next_episode_version([v_1080_lo, v_1080_hi, v_720], preferred_resolution=2160)
        self.assertEqual(fallback2["asset_id"], "1080_hi")

        # choose_version uses select_next_episode_version automatically when preferred_resolution > 0 and ask=False
        self.env.settings["ask_version"] = "true"
        auto_ep = playback.choose_version([v_4k_hi, v_1080_lo, v_1080_hi], ask=False, preferred_resolution=1080)
        self.assertEqual(auto_ep["asset_id"], "1080_hi")
        self.assertEqual(len(self.env.dialog_select_calls), 0)

        # Series preference persistence + ShowDetailDialog records picked resolution tier
        ep1 = models.DetailEpisode(episode_id="ep_01", title="Ep 1", season_number=1, episode_number=1)
        ver_1080 = models.DetailVersion(
            version_id="1080_hi",
            label="1080p · SDR",
            sublabel="S01E01.1080p.mkv",
            raw=v_1080_hi,
        )

        class _Prov(models.DetailProvider):
            def load_detail(self, item_id, media_type):
                return models.DetailMedia(item_id=item_id, media_type="tvshow", title="Show", next_episode=ep1)

            def load_versions(self, target_id, media_type):
                return [ver_1080]

        dlg = dd.ShowDetailDialog("UhdShowDetail.xml", ADDON_DIR, "Default", "1080i", provider=_Prov(), item_id="series_77")
        dlg.media = dlg.provider.load_detail("series_77", "tvshow")
        dlg._episodes = [ep1]
        self.env.dialog_select_result = 0
        dlg.onClick(dd.BTN_SHOW_VERSION)
        self.assertEqual(state.get_series_pref_resolution("series_77"), 1080)
        # Global fallback also updated
        self.assertEqual(state.get_series_pref_resolution("other_series"), 1080)

    def test_detail_xml_focusedlayout_gated_by_has_focus(self):
        skin_dir = os.path.join(ADDON_DIR, "resources", "skins", "Default", "1080i")
        with open(os.path.join(skin_dir, "UhdShowDetail.xml"), "r", encoding="utf-8") as fh:
            show_xml = fh.read()
        for cid in ("1001", "1002", "1003"):
            self.assertIn("<visible>Control.HasFocus(%s)</visible>" % cid, show_xml)
            self.assertIn("<visible>!Control.HasFocus(%s)</visible>" % cid, show_xml)

        with open(os.path.join(skin_dir, "UhdMovieDetail.xml"), "r", encoding="utf-8") as fh:
            movie_xml = fh.read()
        for cid in ("1003", "1004"):
            self.assertIn("<visible>Control.HasFocus(%s)</visible>" % cid, movie_xml)
            self.assertIn("<visible>!Control.HasFocus(%s)</visible>" % cid, movie_xml)


# ==============================================================================
# 11. Infinite Scroll, Version Picker Back Debounce & Default Highest Version
# ==============================================================================
class TestInfiniteScrollAndUxUpgrades(_UhdNowTestCase):
    def test_cumulative_infinite_scroll_reuses_cache_and_has_no_folder_next_page(self):
        main_mod = importlib.import_module("main")
        catalog = importlib.import_module("resources.lib.catalog")
        state = importlib.import_module("resources.lib.state")
        state.set_token("tok_inf")

        fetch_cursors = []

        class _FakeClient(object):
            def image_url(self, p):
                return "https://stream.example.invalid/%s" % p

            def list_movies(self, mode=None, sort_by=None, sort_order=None, limit=40, cursor=None):
                fetch_cursors.append(cursor)
                if cursor is None:
                    return {
                        "items": [
                            {"id": "m1", "type": "movie", "title": "Movie 1"},
                            {"id": "m2", "type": "movie", "title": "Movie 2"},
                        ],
                        "next_cursor": "cur_p2",
                    }
                if cursor == "cur_p2":
                    return {
                        "items": [
                            {"id": "m2", "type": "movie", "title": "Movie 2 Dup"},
                            {"id": "m3", "type": "movie", "title": "Movie 3"},
                            {"id": "m4", "type": "movie", "title": "Movie 4"},
                        ],
                        "next_cursor": "cur_p3",
                    }
                return {"items": [], "next_cursor": None}

        fake_client = _FakeClient()
        base_url = "plugin://plugin.video.uhdnow/"

        with mock.patch.object(main_mod, "_make_client", return_value=fake_client), \
                mock.patch.object(main_mod, "_ensure_ready", return_value=True):
            # Page 1
            main_mod.route_movies(1, base_url, {"mode": "normal", "pages": "1"})
            self.assertEqual(fetch_cursors, [None])
            batch1 = self.env.dir_batches[-1][1]
            # 1 top sort item + 2 media items + 1 sentinel = 4 items
            self.assertEqual(len(batch1), 4)
            # NO isFolder=True next-page item anywhere!
            self.assertFalse(any(is_f for _u, _li, is_f in batch1))

            sent_url, sent_li, sent_is_folder = batch1[-1]
            self.assertFalse(sent_is_folder)
            self.assertIn("action=load_more", sent_url)
            self.assertEqual(sent_li.properties.get("SpecialSort"), "bottom")
            load_more_url = sent_li.properties.get("uhdnow.load_more_url", "")
            self.assertIn("pages=2", load_more_url)
            # Focus pos accounts for 1 top sort item + 2 media items = index 3
            self.assertEqual(sent_li.properties.get("uhdnow.load_more_focus"), "3")

            # Page 2 reuses cached page 1 and fetches ONLY cur_p2!
            main_mod.route_movies(2, base_url, {"mode": "normal", "pages": "2"})
            self.assertEqual(fetch_cursors, [None, "cur_p2"])
            batch2 = self.env.dir_batches[-1][1]
            # 1 top sort item + 4 unique media items (m1, m2, m3, m4) + 1 sentinel = 6 items
            self.assertEqual(len(batch2), 6)
            self.assertFalse(any(is_f for _u, _li, is_f in batch2))
            sent2_li = batch2[-1][1]
            self.assertIn("pages=3", sent2_li.properties.get("uhdnow.load_more_url", ""))
            self.assertEqual(sent2_li.properties.get("uhdnow.load_more_focus"), "5")

            # action="load_more" sets pending focus props and calls Container.Update(..., replace)
            self.env.builtins.clear()
            main_mod.route_load_more({"target_url": load_more_url, "focus_pos": "3"})
            self.assertEqual(self.env.window_props.get((10000, "uhdnow.pending_focus_pos")), "3")
            self.assertEqual(self.env.window_props.get((10000, "uhdnow.pending_focus_path")), load_more_url)
            self.assertIn('Container.Update("%s", replace)' % load_more_url, self.env.builtins)

        catalog.clear_listing_page_cache()

    def test_poll_infinite_scroll_auto_triggers_and_restores_focus(self):
        smart_view = importlib.import_module("resources.lib.smart_view")
        mgr = smart_view.SmartViewManager()

        self.env.skin_dir = "skin.estuary"
        self.env.vfs_files["special://skin/xml/MyVideoNav.xml"] = "<window><views>50,52,54</views></window>"
        self.env.info_labels["Container.FolderPath"] = "plugin://plugin.video.uhdnow/?action=movies&mode=normal"
        self.env.cond_vis = {"Control.IsVisible(54)": True, "Container.IsUpdating": False}

        next_url = "plugin://plugin.video.uhdnow/?action=movies&mode=normal&pages=2"
        self.env.info_labels["ListItem.Property(uhdnow.load_more_url)"] = next_url
        self.env.info_labels["ListItem.Property(uhdnow.load_more_focus)"] = "41"

        t = [500.0]
        with mock.patch("time.monotonic", side_effect=lambda: t[0]):
            # 1. Scrolling onto sentinel triggers Container.Update(..., replace) and saves pending focus
            mgr.poll_infinite_scroll()
            self.assertEqual(self.env.builtins, ['Container.Update("%s", replace)' % next_url])
            self.assertEqual(self.env.window_props.get((10000, smart_view.PROP_PENDING_FOCUS_POS)), "41")

            # 2. Within 2.0s cooldown, same sentinel URL is NOT re-triggered
            self.env.builtins.clear()
            t[0] = 500.5
            mgr.poll_infinite_scroll()
            self.assertEqual(self.env.builtins, [])

            # 3. After Container.Update finishes with 82 items, focus is restored to index 41 and cleared
            self.env.info_labels["Container.FolderPath"] = next_url
            self.env.info_labels["Container.NumItems"] = "82"
            self.env.info_labels["ListItem.Property(uhdnow.load_more_url)"] = ""
            t[0] = 501.0
            mgr.poll_infinite_scroll()
            self.assertEqual(self.env.builtins, ["Control.SetFocus(54, 41)"])
            self.assertNotIn((10000, smart_view.PROP_PENDING_FOCUS_POS), self.env.window_props)
            self.assertNotIn((10000, smart_view.PROP_PENDING_FOCUS_PATH), self.env.window_props)

    def test_detail_dialog_back_action_debounced_after_version_picker(self):
        models = importlib.import_module("resources.lib.ux.models")
        dd = importlib.import_module("resources.lib.ux.detail_dialog")

        class _FakeAction(object):
            def __init__(self, aid):
                self._aid = aid

            def getId(self):
                return self._aid

        ep1 = models.DetailEpisode(episode_id="ep_1", title="Pilot", season_number=1, episode_number=1)
        ver1 = models.DetailVersion(version_id="v1", label="4K · HDR", sublabel="ep1.mkv")

        class _Prov(models.DetailProvider):
            def load_detail(self, item_id, media_type):
                if media_type == "tvshow":
                    return models.DetailMedia(item_id=item_id, media_type="tvshow", title="Show", next_episode=ep1)
                return models.DetailMedia(item_id=item_id, media_type="movie", title="Movie", versions=[ver1])

            def load_versions(self, target_id, media_type):
                return [ver1]

        t = [1000.0]
        with mock.patch("time.monotonic", side_effect=lambda: t[0]):
            # ShowDetailDialog: user opens picker, presses Back (select returns -1), leaked Back arrives 0.1s later
            show_dlg = dd.ShowDetailDialog("UhdShowDetail.xml", ADDON_DIR, "Default", "1080i", provider=_Prov(), item_id="tv_1")
            show_dlg.media = show_dlg.provider.load_detail("tv_1", "tvshow")
            show_dlg._episodes = [ep1]
            self.env.dialog_select_result = -1
            show_dlg.onClick(dd.BTN_SHOW_VERSION)
            self.assertFalse(show_dlg._closed.is_set())

            t[0] = 1000.10
            show_dlg.onAction(_FakeAction(dd.ACTION_NAV_BACK))
            self.assertFalse(show_dlg._closed.is_set(), "Leaked Back right after picker must NOT close ShowDetailDialog")

            # Real Back after 0.5s closes normally
            t[0] = 1000.50
            show_dlg.onAction(_FakeAction(dd.ACTION_NAV_BACK))
            self.assertTrue(show_dlg._closed.is_set())

            # MovieDetailDialog: same Back-debounce protection
            t[0] = 2000.0
            mov_dlg = dd.MovieDetailDialog("UhdMovieDetail.xml", ADDON_DIR, "Default", "1080i", provider=_Prov(), item_id="mov_1")
            mov_dlg.media = mov_dlg.provider.load_detail("mov_1", "movie")
            mov_dlg._versions_loaded = True
            self.env.dialog_select_result = -1
            mov_dlg.onClick(dd.BTN_MOVIE_VERSION)

            t[0] = 2000.20
            mov_dlg.onAction(_FakeAction(dd.ACTION_PREVIOUS_MENU))
            self.assertFalse(mov_dlg._closed.is_set(), "Leaked Back right after picker must NOT close MovieDetailDialog")

            t[0] = 2000.60
            mov_dlg.onAction(_FakeAction(dd.ACTION_PREVIOUS_MENU))
            self.assertTrue(mov_dlg._closed.is_set())

    def test_default_highest_version_auto_selected_without_prompting(self):
        import xml.etree.ElementTree as ET

        playback = importlib.import_module("resources.lib.playback")
        models = importlib.import_module("resources.lib.ux.models")
        dd = importlib.import_module("resources.lib.ux.detail_dialog")
        domains = importlib.import_module("resources.lib.domains")
        state = importlib.import_module("resources.lib.state")
        state.set_token("tok_ver")

        # 1. settings.xml defaults ask_version to false
        settings_path = os.path.join(ADDON_DIR, "resources", "settings.xml")
        root = ET.parse(settings_path).getroot()
        ask_el = None
        for el in root.iter("setting"):
            if el.get("id") == "ask_version":
                ask_el = el
                break
        self.assertIsNotNone(ask_el)
        self.assertEqual(ask_el.find("default").text, "false")

        v_720 = {"asset_id": "a_720", "resolution": 720, "bit_rate": 4000000, "file_size": 2000, "play_url": "/play/video/a_720"}
        v_4k_hi = {"asset_id": "a_4k_hi", "resolution": 2160, "bit_rate": 60000000, "file_size": 45000, "play_url": "/play/video/a_4k_hi"}
        v_4k_lo = {"asset_id": "a_4k_lo", "resolution": 2160, "bit_rate": 25000000, "file_size": 20000, "play_url": "/play/video/a_4k_lo"}

        # 2. choose_version picks highest without prompting by default
        picked = playback.choose_version([v_720, v_4k_lo, v_4k_hi], ask=False)
        self.assertEqual(picked["asset_id"], "a_4k_hi")
        self.assertEqual(len(self.env.dialog_select_calls), 0)

        # 3. play_direct NEVER prompts even if ask_version setting is true
        self.env.settings["ask_version"] = "true"
        client = mock.Mock()
        client.access_domain = "https://stream.example.invalid"
        client.get_movie_assets.return_value = {"videos": [v_720, v_4k_lo, v_4k_hi], "subtitles": []}
        client.get_episode_assets.return_value = {"videos": [v_720, v_4k_lo, v_4k_hi], "subtitles": []}

        with mock.patch.object(domains, "get_active_delivery_host", return_value="https://cdn1.example.invalid"), \
                mock.patch.object(sys.modules["xbmc"].Player, "play", create=True) as m_play:
            ok_m = playback.play_direct(client, "movie", "mov_1", media_id="mov_1", asset_id="", ask=False)
            self.assertTrue(ok_m)
            self.assertEqual(len(self.env.dialog_select_calls), 0)
            self.assertIn("a_4k_hi", m_play.call_args[0][0])

            ok_e = playback.play_direct(client, "episode", "ep_1", media_id="tv_1", asset_id="", ask=False, series_id="tv_1")
            self.assertTrue(ok_e)
            self.assertEqual(len(self.env.dialog_select_calls), 0)
            self.assertIn("a_4k_hi", m_play.call_args[0][0])

        # 4. MovieDetailDialog._load_async sorts versions highest-first and pre-selects highest
        dv_720 = models.DetailVersion(version_id="a_720", label="720p", bitrate=4000000, size_bytes=2000, raw=v_720)
        dv_4k_hi = models.DetailVersion(version_id="a_4k_hi", label="4K Hi", bitrate=60000000, size_bytes=45000, raw=v_4k_hi)
        dv_4k_lo = models.DetailVersion(version_id="a_4k_lo", label="4K Lo", bitrate=25000000, size_bytes=20000, raw=v_4k_lo)

        class _UnsortedProv(models.DetailProvider):
            def load_detail(self, item_id, media_type):
                return models.DetailMedia(
                    item_id=item_id,
                    media_type="movie",
                    title="Dune",
                    versions=[dv_720, dv_4k_lo, dv_4k_hi],
                )

        dlg = dd.MovieDetailDialog("UhdMovieDetail.xml", ADDON_DIR, "Default", "1080i", provider=_UnsortedProv(), item_id="mov_1")
        dlg._load_async()
        self.assertEqual([v.version_id for v in dlg.media.versions], ["a_4k_hi", "a_4k_lo", "a_720"])
        self.assertEqual(dlg.selected_version_id, "a_4k_hi")


if __name__ == "__main__":
    unittest.main()
