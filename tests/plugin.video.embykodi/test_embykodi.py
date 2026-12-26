# -*- coding: utf-8 -*-
"""Comprehensive offline unit tests for plugin.video.embykodi (no network or Kodi needed).

Run: python -W default -m unittest discover -s tests/plugin.video.embykodi -v
"""
import gzip
import io
import json
import os
import shutil
import ssl
import sys
import tempfile
import time
import types
import unittest
from unittest import mock
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
ADDON_DIR = os.path.join(ROOT, "plugin.video.embykodi")
if ADDON_DIR not in sys.path:
    sys.path.insert(0, ADDON_DIR)


# ---------------------------------------------------------------------------
# Lightweight in-memory Kodi 21 Stubs
# ---------------------------------------------------------------------------

class _FakeResponse(object):
    def __init__(self, data, status=200, headers=None):
        self._data = data
        self.status = status
        self.headers = headers or {}

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return False


class _FakeVideoInfoTag(object):
    def __init__(self):
        self.media_type = None
        self.title = None
        self.original_title = None
        self.plot = None
        self.year = None
        self.rating = None
        self.mpaa = None
        self.genres = None
        self.studios = None
        self.duration = None
        self.tvshow_title = None
        self.season = None
        self.episode = None
        self.playcount = None
        self.resume_point = None
        self.video_streams = []
        self.audio_streams = []

    def setMediaType(self, v):
        self.media_type = v

    def setTitle(self, v):
        self.title = v

    def setOriginalTitle(self, v):
        self.original_title = v

    def setPlot(self, v):
        self.plot = v

    def setYear(self, v):
        self.year = v

    def setRating(self, v):
        self.rating = v

    def setMpaa(self, v):
        self.mpaa = v

    def setGenres(self, v):
        self.genres = list(v)

    def setStudios(self, v):
        self.studios = list(v)

    def setDuration(self, v):
        self.duration = v

    def setTvShowTitle(self, v):
        self.tvshow_title = v

    def setSeason(self, v):
        self.season = v

    def setEpisode(self, v):
        self.episode = v

    def setPlaycount(self, v):
        self.playcount = v

    def setResumePoint(self, resume, duration):
        self.resume_point = (resume, duration)

    def addVideoStream(self, detail):
        self.video_streams.append(detail)

    def addAudioStream(self, detail):
        self.audio_streams.append(detail)


class _FakeListItem(object):
    def __init__(self, label="", label2="", path=""):
        self.label = label
        self.label2 = label2
        self.path = path
        self.art = {}
        self.properties = {}
        self.context_menu = []
        self.subtitles = []
        self._tag = _FakeVideoInfoTag()

    def setArt(self, art):
        self.art = dict(art)

    def getVideoInfoTag(self):
        return self._tag

    def setProperty(self, k, v):
        self.properties[k] = str(v)

    def getProperty(self, k):
        return self.properties.get(k, "")

    def setSubtitles(self, subs):
        self.subtitles = list(subs)

    def addContextMenuItems(self, items):
        self.context_menu.extend(items)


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
        self.selected = idx

    def getSelectedPosition(self):
        return self.selected


class _FakeAction(object):
    def __init__(self, action_id):
        self._id = action_id

    def getId(self):
        return self._id


class KodiStubEnv(object):
    """Installs isolated Kodi stub modules and temporary profile directory."""

    KODI_MODS = ("xbmc", "xbmcgui", "xbmcplugin", "xbmcaddon", "xbmcvfs")
    ADDON_PREFIXES = ("resources", "main", "service")

    def __init__(self, settings=None, strings=None):
        self.profile_dir = tempfile.mkdtemp(prefix="embykodi-unit-")
        self.skin_dir = "skin.estuary"
        self.settings = {
            "server": "",
            "username": "",
            "password": "",
            "device_id": "test-device-1",
            "detail_mode": "0",
            "reopen_detail_after_play": "true",
            "smart_view_mode": "1",
            "page_size": "50",
            "image_quality": "80",
            "sort_by": "0",
            "sort_desc": "true",
            "ask_version": "false",
            "enable_transcoding": "false",
            "max_bitrate_mbps": "0",
            "auto_load_external_sub": "true",
            "intro_skip_mode": "1",
            "timeout": "15",
            "verify_ssl": "true",
            "debug_log": "false",
        }
        if settings:
            self.settings.update(settings)
        self.strings = dict(strings or {})
        self.window_props = {}
        self.builtins = []
        self.notifications = []
        self.dir_items = []
        self.end_of_dir_calls = []
        self.set_content_calls = []
        self.resolved_urls = []
        self.player_play_calls = []
        self.cond_visibility = {}
        self.info_labels = {}
        self.current_window_id = 10025
        self.current_dialog_id = 9999
        self.vfs_files = {}
        self.dialog_select_queue = []
        self.dialog_input_queue = []
        self.dialog_ok_calls = []
        self.settings_opened = 0
        self._saved_modules = {}
        self._saved_env = None

    def __enter__(self):
        self._saved_env = os.environ.get("EMBYKODI_PROFILE_DIR")
        os.environ["EMBYKODI_PROFILE_DIR"] = self.profile_dir

        for name in list(sys.modules.keys()):
            if name in self.KODI_MODS or name in self.ADDON_PREFIXES or name.startswith("resources."):
                self._saved_modules[name] = sys.modules.pop(name)

        env = self

        # --- xbmc ---
        xbmc = types.ModuleType("xbmc")
        xbmc.LOGDEBUG = 0
        xbmc.LOGINFO = 1
        xbmc.LOGWARNING = 2
        xbmc.LOGERROR = 3
        xbmc.LOGFATAL = 4
        xbmc.log = lambda msg, level=1: None
        xbmc.getSkinDir = lambda: env.skin_dir
        xbmc.executebuiltin = lambda cmd: env.builtins.append(cmd)
        xbmc.getCondVisibility = lambda cond: bool(env.cond_visibility.get(cond, False))
        xbmc.getInfoLabel = lambda lbl: env.info_labels.get(lbl, "")

        class _VideoStreamDetail(object):
            def __init__(self, **kw):
                self.kw = kw

        class _AudioStreamDetail(object):
            def __init__(self, **kw):
                self.kw = kw

        class _Monitor(object):
            def __init__(self):
                self._abort = False

            def abortRequested(self):
                return self._abort

            def waitForAbort(self, timeout=0.5):
                return self._abort

        class _Player(object):
            def __init__(self):
                self._playing_video = True
                self._playing_file = ""
                self._time = 0.0
                self.seeks = []

            def play(self, item="", listitem=None, windowed=False, startpos=-1):
                env.player_play_calls.append((item, listitem))

            def isPlayingVideo(self):
                return self._playing_video

            def getPlayingFile(self):
                return self._playing_file

            def getTime(self):
                return self._time

            def seekTime(self, sec):
                self.seeks.append(sec)
                self._time = sec

        xbmc.VideoStreamDetail = _VideoStreamDetail
        xbmc.AudioStreamDetail = _AudioStreamDetail
        xbmc.Monitor = _Monitor
        xbmc.Player = _Player

        # --- xbmcgui ---
        xbmcgui = types.ModuleType("xbmcgui")
        xbmcgui.NOTIFICATION_INFO = "info"
        xbmcgui.NOTIFICATION_WARNING = "warning"
        xbmcgui.NOTIFICATION_ERROR = "error"
        xbmcgui.INPUT_ALPHANUM = 0
        xbmcgui.ALPHANUM_HIDE_INPUT = 1
        xbmcgui.ListItem = _FakeListItem
        xbmcgui.getCurrentWindowId = lambda: env.current_window_id
        xbmcgui.getCurrentWindowDialogId = lambda: env.current_dialog_id

        class _Window(object):
            def __init__(self, wid):
                self.wid = wid

            def setProperty(self, k, v):
                env.window_props[(self.wid, k)] = str(v)

            def getProperty(self, k):
                return env.window_props.get((self.wid, k), "")

            def clearProperty(self, k):
                env.window_props.pop((self.wid, k), None)

        class _WindowXMLDialog(object):
            def __init__(self, *args, **kwargs):
                self._props = {}
                self._controls = {
                    1001: _FakeControlList(),
                    1002: _FakeControlList(),
                    1003: _FakeControlList(),
                    1004: _FakeControlList(),
                }
                self._focus_id = 2001
                self.closed_called = False
                self.do_modal_called = False

            def setProperty(self, k, v):
                self._props[k] = str(v)

            def getProperty(self, k):
                return self._props.get(k, "")

            def getControl(self, cid):
                return self._controls[cid]

            def getFocusId(self):
                return self._focus_id

            def close(self):
                self.closed_called = True

            def doModal(self):
                self.do_modal_called = True

        class _Dialog(object):
            def ok(self, heading, message):
                env.dialog_ok_calls.append((heading, message))
                return True

            def notification(self, heading, message, icon="", time_ms=0):
                env.notifications.append((heading, message, icon))

            def select(self, heading, opts, useDetails=False):
                if env.dialog_select_queue:
                    return env.dialog_select_queue.pop(0)
                return -1

            def input(self, heading, defaultt="", type=0, option=0):
                if env.dialog_input_queue:
                    return env.dialog_input_queue.pop(0)
                return ""

            def textviewer(self, heading, text):
                env.dialog_ok_calls.append((heading, text))

        xbmcgui.Window = _Window
        xbmcgui.WindowXMLDialog = _WindowXMLDialog
        xbmcgui.Dialog = _Dialog

        # --- xbmcplugin ---
        xbmcplugin = types.ModuleType("xbmcplugin")

        def _add_dir_item(handle, url, listitem, isFolder=False):
            env.dir_items.append((handle, url, listitem, isFolder))
            return True

        def _end_of_dir(handle, succeeded=True, updateListing=False, cacheToDisc=True):
            env.end_of_dir_calls.append((handle, succeeded, updateListing, cacheToDisc))

        def _set_content(handle, content):
            env.set_content_calls.append((handle, content))

        def _set_resolved(handle, succeeded, listitem):
            env.resolved_urls.append((handle, succeeded, listitem))

        xbmcplugin.addDirectoryItem = _add_dir_item
        xbmcplugin.endOfDirectory = _end_of_dir
        xbmcplugin.setContent = _set_content
        xbmcplugin.setResolvedUrl = _set_resolved

        # --- xbmcaddon ---
        xbmcaddon = types.ModuleType("xbmcaddon")

        class _Addon(object):
            def __init__(self, addon_id="plugin.video.embykodi"):
                self._id = addon_id

            def getAddonInfo(self, key):
                if key == "id":
                    return self._id
                if key == "profile":
                    return env.profile_dir
                if key == "path":
                    return ADDON_DIR
                if key == "name":
                    return "Emby-Ver.Kodi (feat.Lin)"
                if key == "version":
                    return "1.0.0"
                return ""

            def getSetting(self, key):
                return str(env.settings.get(key, ""))

            def setSetting(self, key, val):
                env.settings[key] = str(val)

            def getLocalizedString(self, sid):
                return env.strings.get(int(sid), "STR_%d" % int(sid))

            def openSettings(self):
                env.settings_opened += 1

        xbmcaddon.Addon = _Addon

        # --- xbmcvfs ---
        xbmcvfs = types.ModuleType("xbmcvfs")
        xbmcvfs.translatePath = lambda p: p
        xbmcvfs.exists = lambda p: p in env.vfs_files or os.path.exists(p)

        class _VfsFile(object):
            def __init__(self, path, mode="r"):
                self._path = path

            def read(self):
                if self._path in env.vfs_files:
                    return env.vfs_files[self._path]
                with open(self._path, "r", encoding="utf-8") as fh:
                    return fh.read()

            def close(self):
                pass

        xbmcvfs.File = _VfsFile

        sys.modules["xbmc"] = xbmc
        sys.modules["xbmcgui"] = xbmcgui
        sys.modules["xbmcplugin"] = xbmcplugin
        sys.modules["xbmcaddon"] = xbmcaddon
        sys.modules["xbmcvfs"] = xbmcvfs
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        for name in list(sys.modules.keys()):
            if name in self.KODI_MODS or name in self.ADDON_PREFIXES or name.startswith("resources."):
                sys.modules.pop(name, None)
        sys.modules.update(self._saved_modules)

        if self._saved_env is None:
            os.environ.pop("EMBYKODI_PROFILE_DIR", None)
        else:
            os.environ["EMBYKODI_PROFILE_DIR"] = self._saved_env

        shutil.rmtree(self.profile_dir, ignore_errors=True)
        return False


# ---------------------------------------------------------------------------
# 1. Constants, Config & State Tests
# ---------------------------------------------------------------------------

class TestConstantsConfigState(unittest.TestCase):
    def test_slim_list_fields_and_full_detail_fields(self):
        with KodiStubEnv():
            from resources.lib.constants import DEFAULT_LIST_FIELDS, DETAIL_ITEM_FIELDS

            list_set = set(DEFAULT_LIST_FIELDS.split(","))
            detail_set = set(DETAIL_ITEM_FIELDS.split(","))
            for heavy in ("People", "Studios", "Taglines", "ProviderIds", "MediaSources"):
                self.assertNotIn(heavy, list_set)
                self.assertIn(heavy, detail_set)
            for kept in (
                "Overview",
                "Genres",
                "ProductionYear",
                "CommunityRating",
                "OfficialRating",
                "RunTimeTicks",
                "PremiereDate",
                "ChildCount",
                "RecursiveItemCount",
            ):
                self.assertIn(kept, list_set)

    def test_tick_conversions(self):
        with KodiStubEnv():
            from resources.lib.constants import seconds_to_ticks, ticks_to_seconds

            self.assertEqual(ticks_to_seconds(10000000), 1.0)
            self.assertEqual(ticks_to_seconds(150000000), 15.0)
            self.assertEqual(ticks_to_seconds(None), 0.0)
            self.assertEqual(ticks_to_seconds(-50), 0.0)
            self.assertEqual(ticks_to_seconds("bad"), 0.0)

            self.assertEqual(seconds_to_ticks(1.5), 15000000)
            self.assertEqual(seconds_to_ticks(0), 0)
            self.assertEqual(seconds_to_ticks(-3.2), 0)
            self.assertEqual(seconds_to_ticks(None), 0)
            self.assertEqual(seconds_to_ticks("bad"), 0)

    def test_config_normalization_and_bounds(self):
        with KodiStubEnv(settings={
            "server": "emby.example.invalid:8920/emby/",
            "page_size": "999",
            "image_quality": "10",
            "timeout": "1",
            "max_bitrate_mbps": "40",
            "verify_ssl": "false",
            "device_id": "",
        }):
            from resources.lib import config

            self.assertEqual(
                config.normalize_server_url("https://host.invalid/emby/"),
                "https://host.invalid",
            )
            self.assertEqual(
                config.normalize_server_url("http://host.invalid:8096/sub/emby/emby"),
                "http://host.invalid:8096/sub",
            )
            self.assertEqual(
                config.get_server_url(),
                "https://emby.example.invalid:8920",
            )
            self.assertEqual(config.get_page_size(), 200)
            self.assertEqual(config.get_image_quality(), 40)
            self.assertEqual(config.get_timeout(), 3)
            self.assertEqual(config.get_max_bitrate_bps(), 40000000)
            self.assertFalse(config.get_verify_ssl())
            self.assertEqual(config.ssl_url_suffix(), "|verifypeer=false")
            self.assertEqual(config.ssl_url_suffix(True), "")

            did = config.get_device_id()
            self.assertTrue(len(did) >= 16)
            self.assertEqual(config.get_device_id(), did)

    def test_state_atomic_json_servers_history_and_sync_queue(self):
        with KodiStubEnv() as env:
            from resources.lib import state

            # Corrupt JSON falls back to default
            corrupt = os.path.join(env.profile_dir, "corrupt.json")
            with open(corrupt, "w", encoding="utf-8") as fh:
                fh.write("{not valid json")
            self.assertEqual(state.load_json(corrupt, default={"ok": True}), {"ok": True})

            # Multi-server save strips plaintext password & pw
            s1 = state.save_server({
                "url": "https://s1.example.invalid/emby",
                "name": "Home Emby",
                "server_id": "srv1",
                "username": "alice",
                "user_id": "u1",
                "token": "tok1",
                "password": "plaintext-secret",
                "pw": "plaintext-secret-2",
            }, make_active=True)
            self.assertNotIn("password", s1)
            self.assertNotIn("pw", s1)
            self.assertEqual(s1["url"], "https://s1.example.invalid")

            with open(os.path.join(env.profile_dir, "servers.json"), "r", encoding="utf-8") as fh:
                raw_servers = fh.read()
            self.assertNotIn("plaintext-secret", raw_servers)

            s2 = state.save_server({
                "url": "https://s2.example.invalid",
                "name": "Remote Emby",
                "server_id": "srv2",
                "username": "bob",
                "user_id": "u2",
                "token": "tok2",
            }, make_active=False)

            self.assertEqual(len(state.list_servers()), 2)
            self.assertEqual(state.get_active_server()["id"], s1["id"])

            # Search history isolation per server profile
            state.add_search_history("Dune")
            state.add_search_history("Interstellar")
            state.add_search_history("dune")  # case-insensitive dedupe
            self.assertEqual(state.get_search_history(), ["dune", "Interstellar"])

            state.set_active_server(s2["id"])
            self.assertEqual(state.get_search_history(), [])
            state.add_search_history("Blade Runner")
            self.assertEqual(state.get_search_history(), ["Blade Runner"])

            state.set_active_server(s1["id"])
            self.assertEqual(state.get_search_history(), ["dune", "Interstellar"])
            state.clear_search_history()
            self.assertEqual(state.get_search_history(), [])

            # Clear active token & delete server
            self.assertTrue(state.clear_active_token())
            self.assertEqual(state.get_active_server()["token"], "")
            self.assertTrue(state.delete_server(s1["id"]))
            self.assertEqual(state.get_active_server()["id"], s2["id"])

            # Sync queue capping and persistence
            for i in range(5):
                state.enqueue_sync_event({"kind": "stop", "idx": i}, max_events=3)
            q = state.get_sync_queue()
            self.assertEqual([e["idx"] for e in q], [2, 3, 4])
            state.save_sync_queue([])
            self.assertEqual(state.get_sync_queue(), [])


# ---------------------------------------------------------------------------
# 2. Transport Tests
# ---------------------------------------------------------------------------

class TestEmbyTransport(unittest.TestCase):
    def test_auth_header_and_url_normalization(self):
        with KodiStubEnv():
            from resources.lib.emby.transport import EmbyTransport

            tr = EmbyTransport(
                server_url="https://emby.example.invalid:8920/emby/",
                token="secret-tok",
                user_id="u1",
                device_id='dev"1\r\n',
                verify_ssl=False,
            )
            self.assertEqual(tr.server_url, "https://emby.example.invalid:8920")
            self.assertEqual(tr.api_base, "https://emby.example.invalid:8920/emby")

            auth_hdr = tr.build_auth_header(include_token=True)
            self.assertIn('MediaBrowser Client="', auth_hdr)
            self.assertIn('DeviceId="dev1"', auth_hdr)
            self.assertIn('Token="secret-tok"', auth_hdr)

            # No double /emby/emby
            self.assertEqual(
                tr.build_url("/emby/Users/u1/Views"),
                "https://emby.example.invalid:8920/emby/Users/u1/Views",
            )
            self.assertEqual(
                tr.build_url("/Users/u1/Views"),
                "https://emby.example.invalid:8920/emby/Users/u1/Views",
            )

            # Kodi URL: same-origin gets api_key & |verifypeer=false
            same = tr.build_url("/Videos/123/stream", for_kodi=True)
            self.assertIn("api_key=secret-tok", same)
            self.assertTrue(same.endswith("|verifypeer=false"))

            # Kodi URL: cross-origin CDN gets NEITHER api_key NOR |verifypeer=false
            cdn = tr.build_url("https://cdn.other.invalid/media/123.mkv", for_kodi=True)
            self.assertNotIn("api_key", cdn)
            self.assertNotIn("verifypeer=false", cdn)

            # Kodi URL: HTTP same-origin does NOT add verifypeer=false
            tr_http = EmbyTransport("http://lan.invalid:8096", token="t1", verify_ssl=False)
            http_url = tr_http.build_url("/Videos/1/stream", for_kodi=True)
            self.assertIn("api_key=t1", http_url)
            self.assertNotIn("verifypeer=false", http_url)

    def test_safe_redirect_handler(self):
        with KodiStubEnv():
            from resources.lib.emby.transport import _SafeRedirectHandler
            from resources.lib.errors import NetworkError

            handler = _SafeRedirectHandler()

            # 1. Block HTTPS -> HTTP downgrade
            req_https = urllib.request.Request("https://emby.invalid/emby/Videos/1/stream")
            with self.assertRaises(NetworkError):
                handler.redirect_request(
                    req_https, None, 302, "Found", {}, "http://emby.invalid/stream"
                )

            # 2. Block 302 on POST
            req_post = urllib.request.Request(
                "https://emby.invalid/emby/Items/1/PlaybackInfo",
                data=b"{}",
                method="POST",
            )
            with self.assertRaises(NetworkError):
                handler.redirect_request(
                    req_post, None, 302, "Found", {}, "https://emby.invalid/other"
                )

            # 3. Cross-origin GET strips sensitive auth headers
            req_auth = urllib.request.Request(
                "https://emby.invalid/emby/Videos/1/stream",
                headers={
                    "X-Emby-Token": "tok",
                    "X-Emby-Authorization": 'MediaBrowser Token="tok"',
                    "Authorization": "Bearer xyz",
                    "Cookie": "sid=1",
                    "Accept": "application/json",
                },
            )
            new_req = handler.redirect_request(
                req_auth, None, 302, "Found", {}, "https://cdn.other.invalid/video.mkv"
            )
            self.assertIsNotNone(new_req)
            lower_hdrs = {k.lower() for k, _v in new_req.header_items()}
            self.assertNotIn("x-emby-token", lower_hdrs)
            self.assertNotIn("x-emby-authorization", lower_hdrs)
            self.assertNotIn("authorization", lower_hdrs)
            self.assertNotIn("cookie", lower_hdrs)
            self.assertIn("accept", lower_hdrs)

            # 4. Same-origin GET preserves X-Emby-Token
            same_req = handler.redirect_request(
                req_auth, None, 302, "Found", {}, "https://emby.invalid/emby/Videos/2/stream"
            )
            self.assertIsNotNone(same_req)
            same_lower = {k.lower() for k, _v in same_req.header_items()}
            self.assertIn("x-emby-token", same_lower)

    def test_request_gzip_errors_and_retries(self):
        with KodiStubEnv():
            from resources.lib.emby.transport import EmbyTransport, clear_pool
            from resources.lib.errors import AuthError, NetworkError, ServerError

            clear_pool()
            tr = EmbyTransport("https://emby.invalid", token="tok", user_id="u1")

            # Gzipped JSON response
            payload = gzip.compress(json.dumps({"Ok": True}).encode("utf-8"))
            with mock.patch.object(
                tr,
                "_send_once_pooled",
                return_value=(200, {"content-encoding": "gzip"}, payload),
            ):
                self.assertEqual(tr.get("/System/Info"), {"Ok": True})

            # 401 -> AuthError
            with mock.patch.object(
                tr,
                "_send_once_pooled",
                return_value=(401, {}, b"nope"),
            ):
                with self.assertRaises(AuthError):
                    tr.get("/Users/u1")

            # 500 -> ServerError (no retry)
            with mock.patch.object(
                tr,
                "_send_once_pooled",
                return_value=(500, {}, b"boom"),
            ):
                with self.assertRaises(ServerError):
                    tr.get("/Users/u1", retry=False)

            # SSL error -> NetworkError with SSL_ERROR code
            with mock.patch.object(
                tr,
                "_send_once_pooled",
                side_effect=ssl.SSLError("cert verify failed"),
            ):
                with self.assertRaises(NetworkError) as ctx:
                    tr.get("/Users/u1")
                self.assertEqual(ctx.exception.code, "SSL_ERROR")

    def test_keep_alive_pool_reuse_and_stale_recovery(self):
        with KodiStubEnv():
            import http.client
            from resources.lib.emby.transport import EmbyTransport, clear_cache, clear_pool
            from resources.lib.errors import NetworkError

            clear_cache()
            clear_pool()

            created_conns = []

            class _FakeHttpResp(object):
                def __init__(self, status=200, body=b'{"Ok":true}', headers=None, will_close=False):
                    self.status = status
                    self._body = body
                    self._headers = list((headers or {}).items())
                    self.will_close = will_close

                def read(self):
                    return self._body

                def getheaders(self):
                    return self._headers

            class _FakeHTTPSConn(object):
                def __init__(self, host, port, timeout=None, context=None):
                    self.host = host
                    self.port = port
                    self.timeout = timeout
                    self.sock = None
                    self.closed = False
                    self.requests = []
                    self.fail_next_with = None
                    self.next_resp = _FakeHttpResp()
                    created_conns.append(self)

                def request(self, method, target, body=None, headers=None):
                    self.requests.append((method, target, dict(headers or {})))
                    if self.fail_next_with is not None:
                        exc = self.fail_next_with
                        self.fail_next_with = None
                        raise exc

                def getresponse(self):
                    return self.next_resp

                def close(self):
                    self.closed = True

            tr = EmbyTransport("https://emby.invalid", token="tok", user_id="u1")
            with mock.patch("http.client.HTTPSConnection", side_effect=_FakeHTTPSConn):
                # Two consecutive requests reuse the exact same pooled connection
                r1 = tr.get("/System/Info", cache=False)
                r2 = tr.get("/System/Info", cache=False)
                self.assertEqual(r1, {"Ok": True})
                self.assertEqual(r2, {"Ok": True})
                self.assertEqual(len(created_conns), 1)
                self.assertEqual(len(created_conns[0].requests), 2)
                self.assertFalse(created_conns[0].closed)

                # Simulate stale pooled connection raising RemoteDisconnected -> transparently retries on fresh conn
                created_conns[0].fail_next_with = http.client.RemoteDisconnected("peer closed")
                r3 = tr.get("/System/Info", cache=False)
                self.assertEqual(r3, {"Ok": True})
                self.assertEqual(len(created_conns), 2)
                self.assertTrue(created_conns[0].closed)
                self.assertFalse(created_conns[1].closed)

                # Safe redirect enforcement inside pooled transport:
                # 1. Block HTTPS -> HTTP downgrade
                created_conns[1].next_resp = _FakeHttpResp(
                    status=302, body=b"", headers={"Location": "http://emby.invalid/insecure"}
                )
                with self.assertRaises(NetworkError):
                    tr.get("/System/Info", cache=False)

                # 2. Block 302 on POST
                created_conns[-1].next_resp = _FakeHttpResp(
                    status=302, body=b"", headers={"Location": "https://emby.invalid/other"}
                )
                with self.assertRaises(NetworkError):
                    tr.post("/Items/1/PlaybackInfo", body={}, retry=False)

            clear_pool()

    def test_get_cache_and_write_invalidation(self):
        with KodiStubEnv():
            from resources.lib.emby import EmbyClient
            from resources.lib.emby.transport import EmbyTransport, clear_cache, clear_pool

            clear_cache()
            clear_pool()
            tr = EmbyTransport("https://emby.invalid", token="tok", user_id="u1")

            call_count = {"n": 0}

            def _send_side_effect(verb, url, headers, data, req_timeout):
                call_count["n"] += 1
                payload = json.dumps({"Items": [{"Id": "m1", "Call": call_count["n"]}]}).encode("utf-8")
                return (200, {}, payload)

            with mock.patch.object(tr, "_send_once_pooled", side_effect=_send_side_effect):
                # First GET populates cache
                r1 = tr.get("/Users/u1/Items", params={"ParentId": "v1", "Limit": 50})
                # Second identical GET hits cache (no extra network call)
                r2 = tr.get("/Users/u1/Items", params={"Limit": 50, "ParentId": "v1"})
                self.assertEqual(call_count["n"], 1)
                self.assertEqual(r1, r2)

                # Mutating returned dict does not corrupt cache
                r1["Items"].append({"Id": "mutated"})
                r3 = tr.get("/Users/u1/Items", params={"ParentId": "v1", "Limit": 50})
                self.assertEqual(len(r3["Items"]), 1)
                self.assertEqual(call_count["n"], 1)

                # cache=False bypasses cache
                r4 = tr.get("/Users/u1/Items", params={"ParentId": "v1", "Limit": 50}, cache=False)
                self.assertEqual(call_count["n"], 2)
                self.assertEqual(r4["Items"][0]["Call"], 2)

                # POST write clears cache
                tr.post("/Users/u1/FavoriteItems/m1", retry=False)
                self.assertEqual(call_count["n"], 3)
                r5 = tr.get("/Users/u1/Items", params={"ParentId": "v1", "Limit": 50})
                self.assertEqual(call_count["n"], 4)
                self.assertEqual(r5["Items"][0]["Call"], 4)

                # DELETE write clears cache
                tr.delete("/Users/u1/FavoriteItems/m1", retry=False)
                self.assertEqual(call_count["n"], 5)
                tr.get("/Users/u1/Items", params={"ParentId": "v1", "Limit": 50})
                self.assertEqual(call_count["n"], 6)

                # EmbyClient.set_credentials() clears cache
                client = EmbyClient("https://emby.invalid", token="tok", user_id="u1")
                client.set_credentials("tok2", "u1")
                tr.get("/Users/u1/Items", params={"ParentId": "v1", "Limit": 50})
                self.assertEqual(call_count["n"], 7)

                # Non-cacheable path (/Items/m1/PlaybackInfo) is never cached
                tr.get("/Items/m1/PlaybackInfo")
                tr.get("/Items/m1/PlaybackInfo")
                self.assertEqual(call_count["n"], 9)


# ---------------------------------------------------------------------------
# 3. Auth, Library & Images Tests
# ---------------------------------------------------------------------------

class TestEmbyAuthLibraryImages(unittest.TestCase):
    def test_auth_service(self):
        with KodiStubEnv():
            from resources.lib.emby.auth import AuthService
            from resources.lib.emby.transport import EmbyTransport
            from resources.lib.errors import AuthError

            tr = EmbyTransport("https://emby.invalid")
            auth = AuthService(tr)

            with mock.patch.object(tr, "get", return_value={"ServerName": "TestEmby", "Version": "4.8.8"}):
                info = auth.get_public_info()
                self.assertEqual(info["ServerName"], "TestEmby")

            with mock.patch.object(
                tr,
                "post",
                return_value={"AccessToken": "tok-xyz", "User": {"Id": "user-42"}, "ServerId": "srv-1"},
            ) as mock_post:
                res = auth.authenticate_by_name("alice", "pw123")
                self.assertEqual(res["AccessToken"], "tok-xyz")
                self.assertEqual(tr.token, "tok-xyz")
                self.assertEqual(tr.user_id, "user-42")
                self.assertEqual(mock_post.call_args[1]["auth"], False)
                self.assertEqual(mock_post.call_args[1]["body"]["Username"], "alice")

            with mock.patch.object(tr, "get", return_value={"Id": "user-42"}):
                self.assertTrue(auth.validate_session())

            with mock.patch.object(tr, "get", side_effect=AuthError("expired", status=401)):
                self.assertFalse(auth.validate_session())

    def test_library_service(self):
        with KodiStubEnv():
            from resources.lib.emby.library import LibraryService
            from resources.lib.emby.transport import EmbyTransport
            from resources.lib.errors import ServerError

            tr = EmbyTransport("https://emby.invalid", token="tok", user_id="u1")
            lib = LibraryService(tr, "u1")

            # get_user_views filters skipped collection types
            views_payload = {
                "Items": [
                    {"Id": "v1", "Name": "Movies", "CollectionType": "movies"},
                    {"Id": "v2", "Name": "Music", "CollectionType": "music"},
                    {"Id": "v3", "Name": "TV", "CollectionType": "tvshows"},
                    {"Id": "v4", "Name": "Books", "CollectionType": "books"},
                ]
            }
            with mock.patch.object(tr, "get", return_value=views_payload):
                views = lib.get_user_views()
                self.assertEqual([v["Id"] for v in views], ["v1", "v3"])
                all_views = lib.get_user_views(include_all_types=True)
                self.assertEqual(len(all_views), 4)

            # get_items forwards filters, sort, genres, years, tags, A-Z
            with mock.patch.object(tr, "get", return_value={"Items": [{"Id": "m1"}], "TotalRecordCount": 120}) as mget:
                res = lib.get_items(
                    parent_id="v1",
                    filters="IsUnplayed",
                    sort_by="CommunityRating",
                    sort_order="Descending",
                    genres="Sci-Fi",
                    years="2024",
                    tags="4K",
                    name_starts_with="D",
                    start_index=50,
                    limit=25,
                )
                self.assertEqual(res["TotalRecordCount"], 120)
                params = mget.call_args[1]["params"]
                self.assertEqual(params["Filters"], "IsUnplayed")
                self.assertEqual(params["SortBy"], "CommunityRating")
                self.assertEqual(params["Genres"], "Sci-Fi")
                self.assertEqual(params["Years"], "2024")
                self.assertEqual(params["Tags"], "4K")
                self.assertEqual(params["NameStartsWith"], "D")
                self.assertEqual(params["StartIndex"], 50)
                self.assertEqual(params["Limit"], 25)

            # get_latest handles bare list payload
            with mock.patch.object(tr, "get", return_value=[{"Id": "l1"}, {"Id": "l2"}]):
                latest = lib.get_latest(limit=10)
                self.assertEqual([x["Id"] for x in latest], ["l1", "l2"])

            # search_hints fallback when /Search/Hints raises ServerError
            def _fake_search(path, params=None, **kw):
                if path == "/Search/Hints":
                    raise ServerError("not supported", status=500)
                return {"Items": [{"Id": "m99", "Name": "Matrix"}], "TotalRecordCount": 1}

            with mock.patch.object(tr, "get", side_effect=_fake_search):
                hits = lib.search_hints("Matrix")
                self.assertEqual(len(hits), 1)
                self.assertEqual(hits[0]["Id"], "m99")

            # mark_favorite & mark_played
            with mock.patch.object(tr, "post") as mpost, mock.patch.object(tr, "delete") as mdel:
                lib.mark_favorite("m1", True)
                mpost.assert_called_once_with("/Users/u1/FavoriteItems/m1", retry=False)
                lib.mark_favorite("m1", False)
                mdel.assert_called_once_with("/Users/u1/FavoriteItems/m1", retry=False)

            with mock.patch.object(tr, "post") as mpost, mock.patch.object(tr, "delete") as mdel:
                lib.mark_played("m1", True)
                mpost.assert_called_once_with("/Users/u1/PlayedItems/m1", retry=False)
                lib.mark_played("m1", False)
                mdel.assert_called_once_with("/Users/u1/PlayedItems/m1", retry=False)

    def test_image_service_movie_series_episode(self):
        with KodiStubEnv():
            from resources.lib.emby.images import ImageService
            from resources.lib.emby.transport import EmbyTransport

            tr = EmbyTransport("https://emby.invalid", token="tok", verify_ssl=False)
            imgs = ImageService(tr, quality=85)

            movie_art = imgs.item_art_dict({
                "Id": "mov1",
                "Type": "Movie",
                "ImageTags": {"Primary": "p1", "Logo": "l1", "Banner": "b1"},
                "BackdropImageTags": ["bd1"],
            })
            self.assertIn("/Items/mov1/Images/Primary", movie_art["poster"])
            self.assertIn("Tag=p1", movie_art["poster"])
            self.assertTrue(movie_art["poster"].endswith("|verifypeer=false"))
            self.assertNotIn("api_key", movie_art["poster"])
            self.assertIn("/Items/mov1/Images/Backdrop/0", movie_art["fanart"])
            self.assertIn("/Items/mov1/Images/Logo", movie_art["clearlogo"])
            self.assertIn("/Items/mov1/Images/Banner", movie_art["banner"])

            series_art = imgs.item_art_dict({
                "Id": "ser1",
                "Type": "Series",
                "ImageTags": {"Primary": "sp1", "Thumb": "st1"},
                "BackdropImageTags": ["sbd1"],
            })
            self.assertIn("/Items/ser1/Images/Primary", series_art["poster"])
            self.assertIn("/Items/ser1/Images/Thumb", series_art["landscape"])
            self.assertIn("/Items/ser1/Images/Backdrop/0", series_art["fanart"])

            ep_art = imgs.item_art_dict({
                "Id": "ep1",
                "Type": "Episode",
                "SeriesId": "ser1",
                "SeriesPrimaryImageTag": "sp1",
                "ParentBackdropItemId": "ser1",
                "ParentBackdropImageTags": ["sbd1"],
                "ImageTags": {"Primary": "epthumb1"},
            })
            self.assertIn("/Items/ep1/Images/Primary", ep_art["thumb"])
            self.assertIn("/Items/ep1/Images/Primary", ep_art["landscape"])
            self.assertIn("/Items/ser1/Images/Primary", ep_art["poster"])
            self.assertIn("/Items/ser1/Images/Backdrop/0", ep_art["fanart"])

            # Verify fast default image widths & quality=80
            fast_imgs = ImageService(tr)
            self.assertIn("MaxWidth=360", fast_imgs.primary("m1", tag="p1"))
            self.assertIn("Quality=80", fast_imgs.primary("m1", tag="p1"))
            self.assertIn("MaxWidth=480", fast_imgs.thumb("m1", tag="t1"))
            self.assertIn("MaxWidth=1280", fast_imgs.backdrop("m1", tag="b1"))
            self.assertIn("MaxWidth=800", fast_imgs.banner("m1", tag="bn1"))
            fast_art = fast_imgs.item_art_dict({
                "Id": "mov2",
                "Type": "Movie",
                "ImageTags": {"Primary": "p2", "Thumb": "t2", "Banner": "bn2"},
                "BackdropImageTags": ["bd2"],
            })
            self.assertIn("MaxWidth=360", fast_art["poster"])
            self.assertIn("MaxWidth=480", fast_art["landscape"])
            self.assertIn("MaxWidth=1280", fast_art["fanart"])
            self.assertIn("MaxWidth=800", fast_art["banner"])

            # Verify list_mode=True uses compact widths/qualities and skips heavy optional art
            list_art = fast_imgs.item_art_dict({
                "Id": "mov2",
                "Type": "Movie",
                "ImageTags": {"Primary": "p2", "Thumb": "t2", "Logo": "l2", "Banner": "bn2"},
                "BackdropImageTags": ["bd2"],
            }, list_mode=True)
            self.assertIn("MaxWidth=300", list_art["poster"])
            self.assertIn("Quality=75", list_art["poster"])
            self.assertIn("MaxWidth=960", list_art["fanart"])
            self.assertIn("Quality=70", list_art["fanart"])
            self.assertNotIn("banner", list_art)
            self.assertNotIn("clearlogo", list_art)
            self.assertNotIn("landscape", list_art)

            ep_list_art = fast_imgs.item_art_dict({
                "Id": "ep1",
                "Type": "Episode",
                "SeriesId": "ser1",
                "SeriesPrimaryImageTag": "sp1",
                "ImageTags": {"Primary": "epthumb1", "Banner": "bn1"},
            }, list_mode=True)
            self.assertIn("MaxWidth=400", ep_list_art["thumb"])
            self.assertIn("MaxWidth=400", ep_list_art["landscape"])
            self.assertIn("MaxWidth=300", ep_list_art["poster"])
            self.assertNotIn("banner", ep_list_art)


# ---------------------------------------------------------------------------
# 4. Playback Tests
# ---------------------------------------------------------------------------

class TestEmbyPlayback(unittest.TestCase):
    def _sample_sources(self):
        return [
            {
                "Id": "ms-4k",
                "Name": "Movie.2024.2160p.REMUX",
                "Container": "mkv",
                "Size": 64 * (1024 ** 3),
                "Bitrate": 68500000,
                "MediaStreams": [
                    {
                        "Type": "Video",
                        "Width": 3840,
                        "Height": 2160,
                        "Codec": "hevc",
                        "BitDepth": 10,
                        "VideoRangeType": "DOVIWithHDR10",
                    },
                    {
                        "Type": "Audio",
                        "Codec": "truehd",
                        "Profile": "Dolby TrueHD + Dolby Atmos",
                        "Channels": 8,
                        "IsDefault": True,
                    },
                ],
            },
            {
                "Id": "ms-1080",
                "Name": "Movie.2024.1080p.WEB-DL",
                "Container": "mp4",
                "Size": 4 * (1024 ** 3),
                "Bitrate": 8000000,
                "MediaStreams": [
                    {
                        "Type": "Video",
                        "Width": 1920,
                        "Height": 1080,
                        "Codec": "h264",
                    },
                    {
                        "Type": "Audio",
                        "Codec": "eac3",
                        "Channels": 6,
                        "IsDefault": True,
                    },
                ],
            },
        ]

    def test_device_profile_and_source_formatting_and_selection(self):
        with KodiStubEnv():
            from resources.lib.emby.playback import PlaybackService
            from resources.lib.emby.transport import EmbyTransport

            tr = EmbyTransport("https://emby.invalid", token="tok", user_id="u1")
            pb = PlaybackService(tr, "u1")

            dp_no_tx = pb.build_kodi_device_profile(enable_transcoding=False)
            self.assertIn("DirectPlayProfiles", dp_no_tx)
            self.assertNotIn("TranscodingProfiles", dp_no_tx)

            dp_tx = pb.build_kodi_device_profile(max_bitrate=20000000, enable_transcoding=True)
            self.assertIn("TranscodingProfiles", dp_tx)
            self.assertEqual(dp_tx["MaxStreamingBitrate"], 20000000)

            sources = self._sample_sources()
            l1, l2 = pb.format_media_source_label(sources[0])
            self.assertIn("4K DoVi/HDR10", l1)
            self.assertIn("HEVC 10-bit", l1)
            self.assertIn("TrueHD Atmos 7.1", l1)
            self.assertIn("64.0 GB", l1)
            self.assertIn("MKV", l2)
            self.assertIn("68.5 Mbps", l2)

            # Default prefer is now "highest"
            self.assertEqual(pb.select_media_source(list(reversed(sources)), auto_pick=True)["Id"], "ms-4k")
            self.assertEqual(pb.select_media_source(sources, auto_pick=True, prefer="highest")["Id"], "ms-4k")
            self.assertEqual(pb.select_media_source(sources, auto_pick=True, prefer="smallest")["Id"], "ms-1080")
            self.assertEqual(
                pb.select_media_source(sources, auto_pick=False, picker_fn=lambda v, l: 1)["Id"],
                "ms-1080",
            )
            self.assertIsNone(
                pb.select_media_source(sources, auto_pick=False, picker_fn=lambda v, l: None)
            )

    def test_external_subtitles_and_intro_range(self):
        with KodiStubEnv():
            from resources.lib.emby.playback import PlaybackService
            from resources.lib.emby.transport import EmbyTransport

            tr = EmbyTransport("https://emby.invalid", token="tok", user_id="u1")
            pb = PlaybackService(tr, "u1")

            source = {
                "Id": "ms1",
                "MediaStreams": [
                    {"Type": "Subtitle", "Index": 2, "Codec": "subrip", "IsExternal": False, "IsTextSubtitleStream": True},
                    {"Type": "Subtitle", "Index": 3, "Codec": "pgssub", "IsExternal": True, "IsTextSubtitleStream": False},
                    {"Type": "Subtitle", "Index": 4, "Codec": "subrip", "Language": "eng", "IsExternal": True, "IsTextSubtitleStream": True},
                    {"Type": "Subtitle", "Index": 5, "Codec": "ass", "Language": "chi", "IsExternal": True, "IsTextSubtitleStream": True},
                    {"Type": "Subtitle", "Index": 6, "Codec": "srt", "Language": "eng", "IsDefault": True, "IsExternal": True, "IsTextSubtitleStream": True},
                ],
            }
            subs = pb.extract_external_subtitles("item1", source)
            # Only external text subs (indices 4, 5, 6), ordered: default (6) -> Chinese (5) -> English (4)
            self.assertEqual(len(subs), 3)
            self.assertIn("/Subtitles/6/Stream.srt", subs[0])
            self.assertIn("/Subtitles/5/Stream.ass", subs[1])
            self.assertIn("/Subtitles/4/Stream.srt", subs[2])

            # Intro markers (Emby 4.8+)
            markers = [
                {"MarkerType": "IntroStart", "StartPositionTicks": 30 * 10000000},
                {"MarkerType": "IntroEnd", "StartPositionTicks": 120 * 10000000},
            ]
            self.assertEqual(pb.extract_intro_range(markers), (30.0, 120.0))

            # Chapter name heuristic (valid 90s duration)
            chapters = [
                {"Name": "Prologue", "StartPositionTicks": 0},
                {"Name": "片头", "StartPositionTicks": 45 * 10000000},
                {"Name": "Act 1", "StartPositionTicks": 135 * 10000000},
            ]
            self.assertEqual(pb.extract_intro_range(chapters), (45.0, 135.0))

            # Chapter name heuristic rejects out-of-guardrail duration (5s)
            too_short = [
                {"Name": "Intro", "StartPositionTicks": 0},
                {"Name": "Main", "StartPositionTicks": 5 * 10000000},
            ]
            self.assertIsNone(pb.extract_intro_range(too_short))

    def test_resolve_stream_directplay_directstream_hls(self):
        with KodiStubEnv():
            from resources.lib.emby.playback import PlaybackService
            from resources.lib.emby.transport import EmbyTransport

            tr = EmbyTransport("https://emby.invalid", token="tok", user_id="u1")
            pb = PlaybackService(tr, "u1")

            # 1. DirectPlay via DirectStreamUrl
            pb_dp = {
                "PlaySessionId": "ps-1",
                "MediaSources": [{
                    "Id": "ms-1",
                    "Container": "mkv",
                    "Bitrate": 10000000,
                    "DirectStreamUrl": "/Videos/i1/stream.mkv?Static=true&MediaSourceId=ms-1",
                    "SupportsDirectPlay": True,
                }],
            }
            with mock.patch.object(pb, "get_playback_info", return_value=pb_dp):
                res = pb.resolve_stream("i1")
                self.assertEqual(res["play_method"], "DirectPlay")
                self.assertIn("/Videos/i1/stream.mkv", res["url"])
                self.assertIn("api_key=tok", res["url"])

            # 2. DirectStream when DirectPlay unsupported
            pb_ds = {
                "PlaySessionId": "ps-2",
                "MediaSources": [{
                    "Id": "ms-2",
                    "Container": "mkv",
                    "Bitrate": 10000000,
                    "SupportsDirectPlay": False,
                    "SupportsDirectStream": True,
                }],
            }
            with mock.patch.object(pb, "get_playback_info", return_value=pb_ds):
                res = pb.resolve_stream("i2")
                self.assertEqual(res["play_method"], "DirectStream")
                self.assertIn("/Videos/i2/stream", res["url"])

            # 3. HLS Transcode fallback when over bitrate limit
            pb_hls = {
                "PlaySessionId": "ps-3",
                "MediaSources": [{
                    "Id": "ms-3",
                    "Container": "mkv",
                    "Bitrate": 50000000,
                    "SupportsDirectPlay": True,
                    "TranscodingUrl": "/Videos/i3/master.m3u8?PlaySessionId=ps-3",
                }],
            }
            with mock.patch.object(pb, "get_playback_info", return_value=pb_hls):
                res = pb.resolve_stream("i3", max_bitrate=10000000, enable_transcoding=True)
                self.assertEqual(res["play_method"], "Transcode")
                self.assertIn("/Videos/i3/master.m3u8", res["url"])

    def test_select_version_by_resolution_fallback(self):
        with KodiStubEnv():
            from resources.lib.emby.playback import (
                extract_source_resolution_tier,
                select_version_by_resolution_fallback,
            )

            sources = [
                {
                    "Id": "ms-1080-low",
                    "Bitrate": 6000000,
                    "Size": 2 * (1024 ** 3),
                    "MediaStreams": [{"Type": "Video", "Width": 1920, "Height": 1080}],
                },
                {
                    "Id": "ms-1080-high",
                    "Bitrate": 18000000,
                    "Size": 6 * (1024 ** 3),
                    "MediaStreams": [{"Type": "Video", "Width": 1920, "Height": 800}],
                },
                {
                    "Id": "ms-4k-low",
                    "Bitrate": 25000000,
                    "Size": 10 * (1024 ** 3),
                    "MediaStreams": [{"Type": "Video", "Width": 3840, "Height": 2160}],
                },
                {
                    "Id": "ms-4k-high",
                    "Bitrate": 65000000,
                    "Size": 30 * (1024 ** 3),
                    "MediaStreams": [{"Type": "Video", "Width": 3840, "Height": 1600}],
                },
            ]

            self.assertEqual(extract_source_resolution_tier(sources[0]), 1080)
            self.assertEqual(extract_source_resolution_tier(sources[1]), 1080)
            self.assertEqual(extract_source_resolution_tier(sources[2]), 2160)
            self.assertEqual(extract_source_resolution_tier(sources[3]), 2160)

            # Same resolution (1080p) -> picks highest bitrate among 1080p
            picked_1080 = select_version_by_resolution_fallback(sources, preferred_resolution=1080)
            self.assertEqual(picked_1080["Id"], "ms-1080-high")

            # Missing resolution (720p) -> falls back to highest available resolution (4K) + highest bitrate
            picked_fallback = select_version_by_resolution_fallback(sources, preferred_resolution=720)
            self.assertEqual(picked_fallback["Id"], "ms-4k-high")

            # No preferred resolution -> highest resolution + highest bitrate
            picked_default = select_version_by_resolution_fallback(sources, preferred_resolution=0)
            self.assertEqual(picked_default["Id"], "ms-4k-high")


# ---------------------------------------------------------------------------
# 5. SmartViewManager & FilterBar Tests
# ---------------------------------------------------------------------------

class TestSmartViewAndFilterBar(unittest.TestCase):
    def test_smart_view_discovery_apply_cooldown_and_learn(self):
        with KodiStubEnv() as env:
            env.vfs_files["special://skin/xml/MyVideoNav.xml"] = (
                "<window><views>50, 51, 52, 54, 55, 500</views></window>"
            )
            from resources.lib.ux.smart_view import (
                CONTENT_BUCKETS,
                PROP_APPLY_UNTIL,
                PROP_BUCKET,
                SmartViewManager,
                normalize_bucket,
                resolve_bucket_for_path,
            )

            # Canonical 3 buckets + legacy normalization
            self.assertEqual(CONTENT_BUCKETS, ("home", "media", "episodes"))
            self.assertEqual(normalize_bucket("home"), "home")
            self.assertEqual(normalize_bucket("episodes"), "episodes")
            for legacy in ("movies", "tvshows", "seasons", "search", "people", "media"):
                self.assertEqual(normalize_bucket(legacy), "media")
            self.assertEqual(normalize_bucket("unknown"), "")

            # Path resolution
            self.assertEqual(resolve_bucket_for_path("plugin://plugin.video.embykodi/"), "home")
            self.assertEqual(resolve_bucket_for_path("plugin://plugin.video.embykodi/?action=home"), "home")
            self.assertEqual(resolve_bucket_for_path("plugin://plugin.video.embykodi/?action=episodes&series_id=1"), "episodes")
            self.assertEqual(resolve_bucket_for_path("plugin://plugin.video.embykodi/?action=next_up"), "episodes")
            self.assertEqual(resolve_bucket_for_path("plugin://plugin.video.embykodi/?action=library&parent_id=v1"), "media")
            self.assertEqual(resolve_bucket_for_path("plugin://plugin.video.embykodi/?action=search_query&q=dune"), "media")
            self.assertEqual(resolve_bucket_for_path("plugin://plugin.video.other/?action=library"), "")

            mgr = SmartViewManager()
            self.assertEqual(mgr.discover_skin_view_ids(), [50, 51, 52, 54, 55, 500])

            # Default views for skin.estuary when no user preference exists yet
            self.assertEqual(mgr.get_default_view("home"), 52)
            for media_bucket in ("media", "movies", "tvshows", "seasons", "episodes", "search", "people"):
                self.assertEqual(mgr.get_default_view(media_bucket), 54)

            # apply_view only stores normalized bucket hint (does NOT call SetViewMode synchronously)
            mgr.apply_view("tvshows", folder_path="plugin://plugin.video.embykodi/?action=library")
            self.assertEqual(env.window_props[(10000, PROP_BUCKET)], "media")
            self.assertEqual(env.builtins, [])

            # Service-side poll_and_learn auto-applies default view on path change (home -> 52)
            env.info_labels["Container.FolderPath"] = "plugin://plugin.video.embykodi/"
            env.cond_visibility["Control.IsVisible(50)"] = True
            mgr.poll_and_learn()
            self.assertIn("Container.SetViewMode(52)", env.builtins)
            env.builtins.clear()
            # Next tick after view switches to 52 completes apply and enters cooldown
            env.cond_visibility["Control.IsVisible(50)"] = False
            env.cond_visibility["Control.IsVisible(52)"] = True
            mgr.poll_and_learn()
            self.assertEqual(env.builtins, [])

            # Navigate to library folder -> auto-applies default media view 54
            env.info_labels["Container.FolderPath"] = "plugin://plugin.video.embykodi/?action=library&parent_id=v1"
            env.cond_visibility["Control.IsVisible(52)"] = False
            env.cond_visibility["Control.IsVisible(50)"] = True
            mgr.poll_and_learn()
            self.assertIn("Container.SetViewMode(54)", env.builtins)
            env.builtins.clear()
            # View settles on 54
            env.cond_visibility["Control.IsVisible(50)"] = False
            env.cond_visibility["Control.IsVisible(54)"] = True
            mgr.poll_and_learn()

            # Gating: Window != 10025 or Dialog != 9999 does NOT learn
            env.info_labels["Container.Viewmode"] = "Shift"
            mgr._cooldown_until = 0.0
            env.window_props[(10000, PROP_APPLY_UNTIL)] = "0"
            env.current_window_id = 10000  # Home window, not MyVideoNav
            mgr.poll_and_learn()
            self.assertIsNone(mgr.get_saved_view("media"))

            env.current_window_id = 10025
            env.current_dialog_id = 10101  # Dialog open
            mgr.poll_and_learn()
            self.assertIsNone(mgr.get_saved_view("media"))

            # Cooldown gating: active cooldown prevents learning
            env.current_dialog_id = 9999
            env.cond_visibility["Control.IsVisible(54)"] = True
            mgr._last_path = "plugin://plugin.video.embykodi/?action=library&parent_id=v1"
            mgr._last_seen_view = 54
            mgr._cooldown_until = time.monotonic() + 10.0
            env.cond_visibility["Control.IsVisible(54)"] = False
            env.cond_visibility["Control.IsVisible(55)"] = True
            mgr.poll_and_learn()
            self.assertIsNone(mgr.get_saved_view("media"))

            # Auto-learn after cooldown expires + debounce elapses
            mgr._cooldown_until = 0.0
            env.cond_visibility["Control.IsVisible(55)"] = False
            env.cond_visibility["Control.IsVisible(54)"] = True
            mgr._last_seen_view = 54
            mgr._pending_view = None
            # User switches to view 55
            env.cond_visibility["Control.IsVisible(54)"] = False
            env.cond_visibility["Control.IsVisible(55)"] = True
            mgr.poll_and_learn()
            # Fast-forward debounce timestamp and tick again
            mgr._pending_since -= 1.0
            mgr.poll_and_learn()
            self.assertEqual(mgr.get_saved_view("media"), 55)
            # Legacy bucket lookups resolve to the same canonical "media" view
            self.assertEqual(mgr.get_saved_view("movies"), 55)
            self.assertEqual(mgr.get_saved_view("tvshows"), 55)

            # Navigating to a DIFFERENT media library folder immediately syncs to learned view 55
            env.builtins.clear()
            env.info_labels["Container.FolderPath"] = "plugin://plugin.video.embykodi/?action=library&parent_id=v2"
            env.cond_visibility["Control.IsVisible(55)"] = False
            env.cond_visibility["Control.IsVisible(50)"] = True
            mgr.poll_and_learn()
            self.assertIn("Container.SetViewMode(55)", env.builtins)

            # Per-skin isolation
            env.skin_dir = "skin.arctic.fuse"
            self.assertIsNone(mgr.get_saved_view("media"))
            mgr.set_saved_view("movies", 500, view_name="Wall")
            self.assertEqual(mgr.get_saved_view("media"), 500)
            env.skin_dir = "skin.estuary"
            self.assertEqual(mgr.get_saved_view("media"), 55)

    def test_filter_state_serialization_and_summary(self):
        with KodiStubEnv(strings={
            30401: "Date Added",
            30404: "Rating",
            30410: "All",
            30411: "Unplayed",
            30420: "Filter: %s | Sort: %s",
        }):
            from resources.lib.ux.filter_bar import FilterState

            fs = FilterState.from_params(
                {
                    "f_genre": "Sci-Fi",
                    "f_year": "2024",
                    "f_watched": "IsUnplayed",
                    "f_sort": "CommunityRating",
                    "f_order": "Descending",
                    "f_az": "D",
                }
            )
            self.assertTrue(fs.is_filtered())
            params = fs.to_params()
            self.assertEqual(params["f_genre"], "Sci-Fi")
            self.assertEqual(params["f_az"], "D")

            q = fs.to_emby_query()
            self.assertEqual(q["Genres"], "Sci-Fi")
            self.assertEqual(q["Years"], "2024")
            self.assertEqual(q["Filters"], "IsUnplayed")
            self.assertEqual(q["NameStartsWith"], "D")

            fs_hash = FilterState(starts_with="#")
            self.assertEqual(fs_hash.to_emby_query()["NameLessThan"], "A")

            summary = fs.summary_label()
            self.assertIn("Sci-Fi", summary)
            self.assertIn("2024", summary)
            self.assertIn("Unplayed", summary)
            self.assertIn("Rating ↓", summary)

            fs.reset_filters()
            self.assertFalse(fs.is_filtered())

    def test_poll_infinite_scroll_auto_trigger_and_focus_restore(self):
        with KodiStubEnv() as env:
            env.vfs_files["special://skin/xml/MyVideoNav.xml"] = (
                "<window><views>50, 52, 54</views></window>"
            )
            from resources.lib.ux.smart_view import (
                PROP_PENDING_FOCUS,
                SmartViewManager,
            )

            mgr = SmartViewManager()
            env.current_window_id = 10025
            env.current_dialog_id = 9999
            env.info_labels["Container.FolderPath"] = (
                "plugin://plugin.video.embykodi/?action=library&parent_id=v1"
            )
            env.cond_visibility["Container.IsUpdating"] = False
            env.cond_visibility["Control.IsVisible(54)"] = True

            # 1. Focus lands on bottom sentinel -> triggers Container.Update(..., replace) and saves focus pos
            next_url = "plugin://plugin.video.embykodi/?action=library&parent_id=v1&loaded=100"
            env.info_labels["ListItem.Property(embykodi.load_more_url)"] = next_url
            env.info_labels["ListItem.Property(embykodi.load_more_focus)"] = "51"
            mgr.poll_infinite_scroll()

            self.assertEqual(env.window_props.get((10000, PROP_PENDING_FOCUS)), "51")
            self.assertIn('Container.Update("%s", replace)' % next_url, env.builtins)

            # 2. Anti-retrigger guard within 2.0s prevents duplicate Container.Update
            env.builtins.clear()
            env.window_props.pop((10000, PROP_PENDING_FOCUS), None)
            mgr.poll_infinite_scroll()
            self.assertEqual(env.builtins, [])

            # 3. After reload finishes (NumItems > pending_pos), focus is restored via Control.SetFocus
            env.window_props[(10000, PROP_PENDING_FOCUS)] = "51"
            env.info_labels["ListItem.Property(embykodi.load_more_url)"] = ""
            env.info_labels["Container.NumItems"] = "102"
            mgr.poll_infinite_scroll()
            self.assertIn("Control.SetFocus(54, 51)", env.builtins)
            self.assertNotIn((10000, PROP_PENDING_FOCUS), env.window_props)


# ---------------------------------------------------------------------------
# 6. UX Models, Detail Dialogs & Skin XML Validation Tests
# ---------------------------------------------------------------------------

class TestDetailModelsDialogsAndXml(unittest.TestCase):
    def test_skin_xml_files_valid_kodi21(self):
        skin_dir = os.path.join(ADDON_DIR, "resources", "skins", "Default", "1080i")
        media_dir = os.path.join(ADDON_DIR, "resources", "skins", "Default", "media")
        for filename, expected_ids in (
            ("EmbyMovieDetail.xml", {2000, 2001, 2002, 2003, 2004, 1003, 1004}),
            ("EmbyShowDetail.xml", {2000, 2001, 2002, 2003, 2004, 1001, 1002, 1003}),
        ):
            path = os.path.join(skin_dir, filename)
            self.assertTrue(os.path.exists(path), "Missing %s" % filename)
            root = ET.parse(path).getroot()
            self.assertEqual(root.tag, "window")
            defctrl = root.find("defaultcontrol")
            self.assertIsNotNone(defctrl)

            seen_ids = set()
            for ctrl in root.iter("control"):
                cid = ctrl.get("id")
                if cid is not None:
                    cid_int = int(cid)
                    self.assertNotIn(cid_int, seen_ids, "Duplicate id %d in %s" % (cid_int, filename))
                    seen_ids.add(cid_int)
                for tex_tag in ("texture", "texturefocus", "texturenofocus"):
                    el = ctrl.find(tex_tag)
                    if el is not None and el.text and not el.text.startswith("$INFO"):
                        self.assertTrue(
                            os.path.exists(os.path.join(media_dir, el.text)),
                            "Missing texture %s referenced in %s" % (el.text, filename),
                        )

            self.assertTrue(expected_ids.issubset(seen_ids), "%s missing control IDs" % filename)
            self.assertIn(int(defctrl.text), seen_ids)

            # Verify every onup/ondown target resolves to an existing control ID
            for nav_tag in ("onup", "ondown", "onleft", "onright"):
                for el in root.iter(nav_tag):
                    if el.text and el.text.strip().isdigit():
                        self.assertIn(
                            int(el.text.strip()),
                            seen_ids,
                            "Broken <%s>%s in %s" % (nav_tag, el.text, filename),
                        )

            # Verify focusedlayout of list controls gates focus highlight on Control.HasFocus(id)
            for ctrl in root.iter("control"):
                if ctrl.get("type") == "list" and ctrl.get("id"):
                    fl = ctrl.find("focusedlayout")
                    if fl is not None:
                        vis_texts = [v.text for v in fl.iter("visible") if v.text]
                        cid_str = ctrl.get("id")
                        self.assertIn(
                            "Control.HasFocus(%s)" % cid_str,
                            vis_texts,
                            "%s list %s missing Control.HasFocus gating" % (filename, cid_str),
                        )
                        self.assertIn(
                            "!Control.HasFocus(%s)" % cid_str,
                            vis_texts,
                            "%s list %s missing !Control.HasFocus fallback" % (filename, cid_str),
                        )

    def test_detail_models_and_close_before_play_contract(self):
        with KodiStubEnv() as env:
            from resources.lib.constants import REOPEN_DETAIL_PROP
            from resources.lib.ux.detail_dialog import (
                ACTION_NAV_BACK,
                BTN_MOVIE_FAV,
                BTN_PLAY,
                CTRL_EPISODES,
                MovieDetailDialog,
                ShowDetailDialog,
            )
            from resources.lib.ux.models import (
                DetailEpisode,
                DetailMedia,
                DetailProvider,
                DetailSeason,
                DetailVersion,
            )

            ep = DetailEpisode(
                episode_id="ep1",
                title="Pilot",
                season_number=1,
                episode_number=1,
                runtime_sec=3600,
                resume_sec=900,
            )
            self.assertEqual(ep.code_label, "S01E01")
            self.assertEqual(ep.runtime_label, "60m")
            self.assertEqual(ep.progress_pct, 25)

            movie = DetailMedia(
                item_id="mov1",
                media_type="movie",
                title="Inception",
                year="2010",
                rating=8.8,
                runtime_sec=8880,
                versions=[DetailVersion(version_id="v1", label="4K HDR")],
            )
            self.assertEqual(movie.runtime_label, "2h 28m")

            class _FakeProvider(DetailProvider):
                def load_detail(self, item_id, media_type):
                    if media_type == "movie":
                        return movie
                    return DetailMedia(
                        item_id=item_id,
                        media_type="tvshow",
                        title="Show X",
                        seasons=[DetailSeason(season_id="s1", season_number=1, title="Season 1")],
                        next_episode=ep,
                    )

                def load_episodes(self, series_id, season_id):
                    return [ep]

            # MovieDetailDialog close-before-play
            mdlg = MovieDetailDialog(
                "EmbyMovieDetail.xml", ADDON_DIR, "Default", "1080i",
                provider=_FakeProvider(), item_id="mov1",
            )
            mdlg._load_async()
            mdlg.onClick(BTN_MOVIE_FAV)
            self.assertTrue(mdlg.media.is_favorite)

            mdlg.onClick(BTN_PLAY)
            self.assertTrue(mdlg.closed_called)
            self.assertEqual(mdlg.result["action"], "play")
            self.assertEqual(mdlg.result["item_id"], "mov1")
            reopen = json.loads(env.window_props[(10000, REOPEN_DETAIL_PROP)])
            self.assertEqual(reopen["media_type"], "movie")
            self.assertEqual(reopen["item_id"], "mov1")

            # Back action clears reopen prop
            mdlg.onAction(_FakeAction(ACTION_NAV_BACK))
            self.assertNotIn((10000, REOPEN_DETAIL_PROP), env.window_props)

            # ShowDetailDialog episode click close-before-play
            sdlg = ShowDetailDialog(
                "EmbyShowDetail.xml", ADDON_DIR, "Default", "1080i",
                provider=_FakeProvider(), item_id="ser1",
            )
            sdlg._load_async()
            sdlg.onClick(CTRL_EPISODES)
            self.assertTrue(sdlg.closed_called)
            self.assertEqual(sdlg.result["action"], "play")
            self.assertEqual(sdlg.result["item_id"], "ep1")
            reopen_show = json.loads(env.window_props[(10000, REOPEN_DETAIL_PROP)])
            self.assertEqual(reopen_show["media_type"], "tvshow")
            self.assertEqual(reopen_show["season_id"], "s1")

    def test_in_dialog_version_picker_never_closes_movie_or_show(self):
        with KodiStubEnv() as env:
            from resources.lib.ux.detail_dialog import (
                BTN_MOVIE_VERSION,
                BTN_PLAY,
                BTN_SHOW_VERSION,
                CTRL_EPISODES,
                MovieDetailDialog,
                ShowDetailDialog,
            )
            from resources.lib.ux.models import (
                DetailEpisode,
                DetailMedia,
                DetailProvider,
                DetailSeason,
                DetailVersion,
            )

            ep1 = DetailEpisode(episode_id="ep1", title="Pilot", season_number=1, episode_number=1)
            ep2 = DetailEpisode(episode_id="ep2", title="Second", season_number=1, episode_number=2)

            movie_versions = [
                DetailVersion(version_id="mv-4k", label="4K DoVi · HEVC · 60 GB", sublabel="MKV", badges=["4K", "Dolby Vision"]),
                DetailVersion(version_id="mv-1080", label="1080p · H264 · 8 GB", sublabel="MP4", badges=["1080p"]),
            ]
            ep_versions = [
                DetailVersion(version_id="ev-4k", label="4K HDR · HEVC · 12 GB", sublabel="MKV", badges=["4K", "HDR"]),
                DetailVersion(version_id="ev-720", label="720p · H264 · 2 GB", sublabel="MP4", badges=["720p"]),
            ]
            load_versions_calls = []

            class _VersionProvider(DetailProvider):
                def load_detail(self, item_id, media_type):
                    if media_type == "movie":
                        # Deliberately empty versions to verify fallback to load_versions()
                        return DetailMedia(item_id=item_id, media_type="movie", title="Dune", versions=[])
                    return DetailMedia(
                        item_id=item_id,
                        media_type="tvshow",
                        title="Andor",
                        seasons=[DetailSeason(season_id="s1", season_number=1, title="Season 1")],
                        next_episode=ep1,
                    )

                def load_episodes(self, series_id, season_id):
                    return [ep1, ep2]

                def load_versions(self, item_id, media_type="movie"):
                    load_versions_calls.append((item_id, media_type))
                    return movie_versions if media_type == "movie" else ep_versions

            # 1. MovieDetailDialog: click BTN_MOVIE_VERSION -> loads versions, stays open, updates selected_version_id
            env.dialog_select_queue.append(1)  # pick 1080p version
            mdlg = MovieDetailDialog(
                "EmbyMovieDetail.xml", ADDON_DIR, "Default", "1080i",
                provider=_VersionProvider(), item_id="mov1",
            )
            mdlg._load_async()
            mdlg.onClick(BTN_MOVIE_VERSION)
            self.assertFalse(mdlg.closed_called)
            self.assertIsNone(mdlg.result)
            self.assertEqual(mdlg.selected_version_id, "mv-1080")
            self.assertEqual(mdlg.getProperty("btn_version"), "1080p")
            self.assertIn(("mov1", "movie"), load_versions_calls)

            # 2. ShowDetailDialog: focus ep2, click BTN_SHOW_VERSION -> NEVER closes, saves per-episode version
            env.dialog_select_queue.append(1)  # pick 720p version
            sdlg = ShowDetailDialog(
                "EmbyShowDetail.xml", ADDON_DIR, "Default", "1080i",
                provider=_VersionProvider(), item_id="ser1",
            )
            sdlg._load_async()
            sdlg.getControl(CTRL_EPISODES).selectItem(1)  # focus ep2
            sdlg.onClick(BTN_SHOW_VERSION)
            self.assertFalse(sdlg.closed_called)
            self.assertIsNone(sdlg.result)
            self.assertEqual(sdlg._episode_versions.get("ep2"), "ev-720")
            self.assertEqual(sdlg.selected_version_id, "ev-720")
            self.assertEqual(sdlg.getProperty("btn_version"), "720p")
            self.assertIn(("ep2", "episode"), load_versions_calls)

            # Later clicking ep2 passes chosen media_source_id="ev-720"
            sdlg.onClick(CTRL_EPISODES)
            self.assertTrue(sdlg.closed_called)
            self.assertEqual(sdlg.result["item_id"], "ep2")
            self.assertEqual(sdlg.result["media_source_id"], "ev-720")
            self.assertFalse(sdlg.result["force_pick"])

            # Verify EmbyDetailAdapter.load_versions uses get_item (never PlaybackInfo)
            import main
            from resources.lib.emby import EmbyClient

            client = EmbyClient("https://emby.invalid", token="tok", user_id="u1")
            adapter = main.EmbyDetailAdapter(client)
            sample_item = {
                "Id": "ep2",
                "MediaSources": [
                    {
                        "Id": "ms-1",
                        "Container": "mkv",
                        "Size": 4 * (1024 ** 3),
                        "Bitrate": 10000000,
                        "MediaStreams": [
                            {"Type": "Video", "Width": 1920, "Height": 1080, "Codec": "hevc"}
                        ],
                    }
                ],
            }
            with mock.patch.object(client.library, "get_item", return_value=sample_item) as m_get_item, \
                 mock.patch.object(client.playback, "get_playback_info", side_effect=AssertionError("Must not call PlaybackInfo")):
                vers = adapter.load_versions("ep2", "episode")
                m_get_item.assert_called_once_with("ep2")
                self.assertEqual(len(vers), 1)
                self.assertEqual(vers[0].version_id, "ms-1")
                self.assertIn("1080p", vers[0].label)

    def test_detail_dialog_back_debounce_after_version_picker(self):
        with KodiStubEnv() as env:
            from resources.lib.ux.detail_dialog import (
                ACTION_NAV_BACK,
                ACTION_PREVIOUS_MENU,
                BTN_MOVIE_VERSION,
                BTN_SHOW_VERSION,
                MovieDetailDialog,
                ShowDetailDialog,
            )
            from resources.lib.ux.models import (
                DetailEpisode,
                DetailMedia,
                DetailProvider,
                DetailSeason,
                DetailVersion,
            )

            ep1 = DetailEpisode(episode_id="ep1", title="Pilot", season_number=1, episode_number=1)
            versions = [
                DetailVersion(version_id="v1", label="4K HDR", sublabel="MKV"),
                DetailVersion(version_id="v2", label="1080p", sublabel="MP4"),
            ]

            class _Prov(DetailProvider):
                def load_detail(self, item_id, media_type):
                    if media_type == "movie":
                        return DetailMedia(item_id=item_id, media_type="movie", title="Dune", versions=versions)
                    return DetailMedia(
                        item_id=item_id,
                        media_type="tvshow",
                        title="Andor",
                        seasons=[DetailSeason(season_id="s1", season_number=1, title="Season 1")],
                        next_episode=ep1,
                    )

                def load_episodes(self, series_id, season_id):
                    return [ep1]

                def load_versions(self, item_id, media_type="movie"):
                    return versions

            # MovieDetailDialog: user presses Back inside version picker (-1), leaked Back is ignored
            env.dialog_select_queue.append(-1)
            mdlg = MovieDetailDialog(
                "EmbyMovieDetail.xml", ADDON_DIR, "Default", "1080i",
                provider=_Prov(), item_id="mov1",
            )
            mdlg._load_async()
            mdlg.onClick(BTN_MOVIE_VERSION)
            self.assertFalse(mdlg.closed_called)
            mdlg.onAction(_FakeAction(ACTION_NAV_BACK))
            self.assertFalse(mdlg.closed_called)
            mdlg.onAction(_FakeAction(ACTION_PREVIOUS_MENU))
            self.assertFalse(mdlg.closed_called)
            # After debounce window passes, Back closes detail dialog normally
            mdlg._last_picker_closed_at -= 1.0
            mdlg.onAction(_FakeAction(ACTION_NAV_BACK))
            self.assertTrue(mdlg.closed_called)

            # ShowDetailDialog: same Back-debounce protection after episode version picker
            env.dialog_select_queue.append(-1)
            sdlg = ShowDetailDialog(
                "EmbyShowDetail.xml", ADDON_DIR, "Default", "1080i",
                provider=_Prov(), item_id="ser1",
            )
            sdlg._load_async()
            sdlg.onClick(BTN_SHOW_VERSION)
            self.assertFalse(sdlg.closed_called)
            sdlg.onAction(_FakeAction(ACTION_NAV_BACK))
            self.assertFalse(sdlg.closed_called)
            sdlg._last_picker_closed_at -= 1.0
            sdlg.onAction(_FakeAction(ACTION_PREVIOUS_MENU))
            self.assertTrue(sdlg.closed_called)


# ---------------------------------------------------------------------------
# 7. main.py Router Tests
# ---------------------------------------------------------------------------

class TestMainRouter(unittest.TestCase):
    def _seed_active_server(self):
        from resources.lib import state

        state.save_server({
            "url": "https://emby.invalid",
            "name": "Test Emby",
            "server_id": "srv1",
            "username": "alice",
            "user_id": "u1",
            "token": "tok1",
        })

    def test_home_unconfigured_shows_servers_action(self):
        with KodiStubEnv() as env:
            import main

            ctx = main.AppContext("plugin://plugin.video.embykodi/", 1, "?widget=1")
            ctx.dispatch()
            self.assertEqual(len(env.dir_items), 1)
            _h, url, _li, is_folder = env.dir_items[0]
            self.assertIn("action=servers", url)
            self.assertFalse(is_folder)

    def test_library_widget_clean_mode_vs_normal_mode(self):
        with KodiStubEnv() as env:
            self._seed_active_server()
            import main

            sample_res = {
                "Items": [
                    {"Id": "m1", "Name": "Dune", "Type": "Movie", "ProductionYear": 2021},
                ],
                "TotalRecordCount": 100,
            }

            # Normal mode: includes FilterBar (top) + Movie (movie_detail) + Load-More sentinel (isFolder=False)
            ctx_norm = main.AppContext(
                "plugin://plugin.video.embykodi/",
                1,
                "?action=library&parent_id=v1&collection_type=movies",
            )
            with mock.patch("resources.lib.emby.library.LibraryService.get_items", return_value=sample_res):
                ctx_norm.dispatch()
            urls_norm = [u for _h, u, _li, _f in env.dir_items]
            self.assertTrue(any("action=filter" in u for u in urls_norm))
            self.assertTrue(any("action=movie_detail" in u for u in urls_norm))
            # Never emits an isFolder=True next-page directory
            self.assertFalse(any(is_f for _h, _u, _li, is_f in env.dir_items))
            more_items = [
                (u, li, is_f) for _h, u, li, is_f in env.dir_items if "action=load_more" in u
            ]
            self.assertEqual(len(more_items), 1)
            _more_url, more_li, more_is_folder = more_items[0]
            self.assertFalse(more_is_folder)
            self.assertIn("loaded=51", more_li.getProperty("embykodi.load_more_url"))
            self.assertEqual(more_li.getProperty("embykodi.load_more_focus"), "2")

            # Widget=1 clean mode: NO filter bar, NO pagination, Movie is directly playable, NO SmartView apply
            env.dir_items.clear()
            env.builtins.clear()
            ctx_wid = main.AppContext(
                "plugin://plugin.video.embykodi/",
                2,
                "?action=library&parent_id=v1&collection_type=movies&widget=1",
            )
            with mock.patch("resources.lib.emby.library.LibraryService.get_items", return_value=sample_res):
                ctx_wid.dispatch()
            urls_wid = [u for _h, u, _li, _f in env.dir_items]
            self.assertEqual(len(urls_wid), 1)
            self.assertIn("action=play", urls_wid[0])
            self.assertFalse(any("action=filter" in u for u in urls_wid))
            self.assertFalse(any("action=load_more" in u for u in urls_wid))
            self.assertFalse(any("SetViewMode" in b for b in env.builtins))

    def test_library_infinite_scroll_cumulative_and_load_more_route(self):
        with KodiStubEnv(settings={"page_size": "2"}) as env:
            self._seed_active_server()
            import main

            pages = {
                0: {
                    "Items": [
                        {"Id": "m1", "Name": "Movie 1", "Type": "Movie"},
                        {"Id": "m2", "Name": "Movie 2", "Type": "Movie"},
                    ],
                    "TotalRecordCount": 6,
                },
                2: {
                    "Items": [
                        {"Id": "m2", "Name": "Movie 2 dup", "Type": "Movie"},
                        {"Id": "m3", "Name": "Movie 3", "Type": "Movie"},
                    ],
                    "TotalRecordCount": 6,
                },
            }

            def _fake_get_items(**kwargs):
                return pages.get(kwargs.get("start_index", 0), {"Items": [], "TotalRecordCount": 6})

            ctx = main.AppContext(
                "plugin://plugin.video.embykodi/",
                5,
                "?action=library&parent_id=v1&collection_type=movies&limit=2&loaded=4",
            )
            with mock.patch("resources.lib.emby.library.LibraryService.get_items", side_effect=_fake_get_items):
                ctx.dispatch()

            # 1 filter bar + 3 deduplicated movies + 1 load_more sentinel = 5 items, all isFolder=False
            self.assertEqual(len(env.dir_items), 5)
            self.assertFalse(any(is_f for _h, _u, _li, is_f in env.dir_items))
            movie_urls = [u for _h, u, _li, _f in env.dir_items if "action=movie_detail" in u]
            self.assertEqual(len(movie_urls), 3)

            _h, sentinel_url, sentinel_li, sentinel_folder = env.dir_items[-1]
            self.assertFalse(sentinel_folder)
            self.assertIn("action=load_more", sentinel_url)
            self.assertIn("loaded=5", sentinel_li.getProperty("embykodi.load_more_url"))
            self.assertEqual(sentinel_li.getProperty("embykodi.load_more_focus"), "4")

            # Dispatching action=load_more stores pending focus and executes Container.Update(..., replace)
            qs = sentinel_url.split("?", 1)[1]
            ctx_more = main.AppContext("plugin://plugin.video.embykodi/", -1, "?" + qs)
            ctx_more.dispatch()
            self.assertEqual(env.window_props.get((10000, "embykodi.pending_focus_pos")), "4")
            self.assertTrue(
                any('Container.Update(' in b and ', replace)' in b and 'loaded=5' in b for b in env.builtins)
            )

    def test_seasons_single_season_auto_skip(self):
        with KodiStubEnv(settings={"detail_mode": "1"}) as env:
            self._seed_active_server()
            import main

            seasons = [{"Id": "s1", "Name": "Season 1", "Type": "Season", "IndexNumber": 1}]
            episodes = {"Items": [{"Id": "ep1", "Name": "Ep 1", "Type": "Episode", "IndexNumber": 1}]}

            ctx = main.AppContext("plugin://plugin.video.embykodi/", 3, "?action=seasons&series_id=ser1")
            with mock.patch("resources.lib.emby.library.LibraryService.get_seasons", return_value=seasons), \
                 mock.patch("resources.lib.emby.library.LibraryService.get_episodes", return_value=episodes):
                ctx.dispatch()

            self.assertEqual(env.set_content_calls[-1][1], "episodes")
            self.assertEqual(len(env.dir_items), 1)
            self.assertIn("action=play&item_id=ep1", env.dir_items[0][1])

    def test_play_sets_handshake_and_subtitles(self):
        with KodiStubEnv() as env:
            self._seed_active_server()
            import main
            from resources.lib.constants import PLAY_SESSION_PROP

            item = {"Id": "m1", "Name": "Dune", "Type": "Movie", "MediaSources": [{"Id": "ms1"}]}
            stream = {
                "url": "https://emby.invalid/emby/Videos/m1/stream.mkv?api_key=tok1",
                "play_method": "DirectPlay",
                "play_session_id": "ps1",
                "media_source_id": "ms1",
                "subtitles": ["https://emby.invalid/emby/Videos/m1/ms1/Subtitles/3/Stream.srt?api_key=tok1"],
                "intro_range": (10.0, 90.0),
                "duration_sec": 7200.0,
                "resume_sec": 0.0,
            }
            ctx = main.AppContext("plugin://plugin.video.embykodi/", 4, "?action=play&item_id=m1")
            with mock.patch("resources.lib.emby.library.LibraryService.get_item", return_value=item), \
                 mock.patch("resources.lib.emby.playback.PlaybackService.resolve_stream", return_value=stream):
                ctx.dispatch()

            self.assertEqual(len(env.resolved_urls), 1)
            _h, ok, li = env.resolved_urls[0]
            self.assertTrue(ok)
            self.assertEqual(len(li.subtitles), 1)
            hs = json.loads(env.window_props[(10000, PLAY_SESSION_PROP)])
            self.assertEqual(hs["item_id"], "m1")
            self.assertEqual(hs["intro_range"], [10.0, 90.0])

    def test_next_episode_auto_selects_remembered_resolution_and_saves_pref(self):
        with KodiStubEnv(settings={"ask_version": "true"}) as env:
            self._seed_active_server()
            import main
            from resources.lib import state

            ep1 = {
                "Id": "ep1",
                "Name": "Episode 1",
                "Type": "Episode",
                "SeriesId": "ser-100",
                "MediaSources": [
                    {
                        "Id": "ms-4k",
                        "Bitrate": 50000000,
                        "MediaStreams": [{"Type": "Video", "Width": 3840, "Height": 2160}],
                    },
                    {
                        "Id": "ms-1080-low",
                        "Bitrate": 6000000,
                        "MediaStreams": [{"Type": "Video", "Width": 1920, "Height": 1080}],
                    },
                    {
                        "Id": "ms-1080-high",
                        "Bitrate": 16000000,
                        "MediaStreams": [{"Type": "Video", "Width": 1920, "Height": 1080}],
                    },
                ],
            }
            ep2 = {
                "Id": "ep2",
                "Name": "Episode 2",
                "Type": "Episode",
                "SeriesId": "ser-100",
                "MediaSources": [
                    {
                        "Id": "ep2-4k",
                        "Bitrate": 55000000,
                        "MediaStreams": [{"Type": "Video", "Width": 3840, "Height": 2160}],
                    },
                    {
                        "Id": "ep2-1080-low",
                        "Bitrate": 5000000,
                        "MediaStreams": [{"Type": "Video", "Width": 1920, "Height": 1080}],
                    },
                    {
                        "Id": "ep2-1080-high",
                        "Bitrate": 18000000,
                        "MediaStreams": [{"Type": "Video", "Width": 1920, "Height": 1080}],
                    },
                ],
            }
            stream_stub = {
                "url": "https://emby.invalid/emby/Videos/ep/stream.mkv?api_key=tok1",
                "play_method": "DirectPlay",
                "play_session_id": "ps-ep",
                "media_source_id": "ms-1080-low",
                "subtitles": [],
                "intro_range": None,
                "duration_sec": 2400.0,
                "resume_sec": 0.0,
            }

            # 1. First episode: user picks 1080p (index 1) -> saves 1080 for ser-100
            env.dialog_select_queue.append(1)
            ctx1 = main.AppContext("plugin://plugin.video.embykodi/", 10, "?action=play&item_id=ep1")
            with mock.patch("resources.lib.emby.library.LibraryService.get_item", return_value=ep1), \
                 mock.patch("resources.lib.emby.playback.PlaybackService.resolve_stream", return_value=stream_stub) as m_res:
                ctx1.dispatch()
                self.assertEqual(m_res.call_args[1]["media_source_id"], "ms-1080-low")
            self.assertEqual(state.get_series_pref_resolution("ser-100"), 1080)
            # Global _last fallback also populated
            self.assertEqual(state.get_series_pref_resolution("other-series"), 1080)

            # 2. Next episode (ep2): no picker opened, auto-selects same-res (1080p) highest bitrate (ep2-1080-high)
            ctx2 = main.AppContext("plugin://plugin.video.embykodi/", 11, "?action=play&item_id=ep2")
            with mock.patch("resources.lib.emby.library.LibraryService.get_item", return_value=ep2), \
                 mock.patch("resources.lib.emby.playback.PlaybackService.resolve_stream", return_value=stream_stub) as m_res:
                ctx2.dispatch()
                self.assertEqual(m_res.call_args[1]["media_source_id"], "ep2-1080-high")

            # 3. force_pick=1 still opens the picker even when resolution is remembered
            env.dialog_select_queue.append(0)  # pick 4K
            ctx3 = main.AppContext("plugin://plugin.video.embykodi/", 12, "?action=play&item_id=ep2&force_pick=1")
            with mock.patch("resources.lib.emby.library.LibraryService.get_item", return_value=ep2), \
                 mock.patch("resources.lib.emby.playback.PlaybackService.resolve_stream", return_value=stream_stub) as m_res:
                ctx3.dispatch()
                self.assertEqual(m_res.call_args[1]["media_source_id"], "ep2-4k")
            self.assertEqual(state.get_series_pref_resolution("ser-100"), 2160)

    def test_default_highest_version_without_prompting(self):
        with KodiStubEnv() as env:
            self._seed_active_server()
            import main
            from resources.lib.emby import EmbyClient

            sources = [
                {
                    "Id": "ms-1080-low",
                    "Bitrate": 6000000,
                    "Size": 2 * (1024 ** 3),
                    "MediaStreams": [{"Type": "Video", "Width": 1920, "Height": 1080, "Codec": "h264"}],
                },
                {
                    "Id": "ms-4k-high",
                    "Bitrate": 65000000,
                    "Size": 40 * (1024 ** 3),
                    "MediaStreams": [{"Type": "Video", "Width": 3840, "Height": 2160, "Codec": "hevc"}],
                },
                {
                    "Id": "ms-4k-low",
                    "Bitrate": 25000000,
                    "Size": 15 * (1024 ** 3),
                    "MediaStreams": [{"Type": "Video", "Width": 3840, "Height": 2160, "Codec": "hevc"}],
                },
            ]
            movie_item = {"Id": "m-multi", "Name": "Dune", "Type": "Movie", "MediaSources": sources}
            stream_stub = {
                "url": "https://emby.invalid/emby/Videos/m-multi/stream.mkv?api_key=tok1",
                "play_method": "DirectPlay",
                "play_session_id": "ps-m",
                "media_source_id": "ms-4k-high",
                "subtitles": [],
                "intro_range": None,
                "duration_sec": 7200.0,
                "resume_sec": 0.0,
            }

            # 1. EmbyDetailAdapter._build_versions sorts highest quality first
            client = EmbyClient("https://emby.invalid", token="tok1", user_id="u1")
            adapter = main.EmbyDetailAdapter(client)
            vers = adapter._build_versions(movie_item)
            self.assertEqual([v.version_id for v in vers], ["ms-4k-high", "ms-4k-low", "ms-1080-low"])

            # 2. Default ask_version=false auto-picks highest quality without opening Dialog.select
            ctx = main.AppContext("plugin://plugin.video.embykodi/", 20, "?action=play&item_id=m-multi")
            with mock.patch("resources.lib.emby.library.LibraryService.get_item", return_value=movie_item), \
                 mock.patch("resources.lib.emby.playback.PlaybackService.resolve_stream", return_value=stream_stub) as m_res, \
                 mock.patch("xbmcgui.Dialog.select", side_effect=AssertionError("Must not prompt version")):
                ctx.dispatch()
                self.assertEqual(m_res.call_args[1]["media_source_id"], "ms-4k-high")

            # 3. direct_player=True (from detail dialog) NEVER pops up version dialog even if ask_version=true
            env.settings["ask_version"] = "true"
            ctx_direct = main.AppContext("plugin://plugin.video.embykodi/", -1, "")
            with mock.patch("resources.lib.emby.library.LibraryService.get_item", return_value=movie_item), \
                 mock.patch("resources.lib.emby.playback.PlaybackService.resolve_stream", return_value=stream_stub) as m_res, \
                 mock.patch("xbmcgui.Dialog.select", side_effect=AssertionError("Must not prompt after detail dialog")):
                ctx_direct._play_item(client, item_id="m-multi", media_source_id=None, force_pick=False, direct_player=True)
                self.assertEqual(m_res.call_args[1]["media_source_id"], "ms-4k-high")


# ---------------------------------------------------------------------------
# 8. service.py Tests
# ---------------------------------------------------------------------------

class TestBackgroundService(unittest.TestCase):
    def _seed_active_server(self):
        from resources.lib import state

        state.save_server({
            "url": "https://emby.invalid",
            "name": "Test Emby",
            "server_id": "srv1",
            "username": "alice",
            "user_id": "u1",
            "token": "tok1",
        })

    def test_handshake_matching(self):
        with KodiStubEnv():
            import service

            sess = {
                "token_ts": time.time(),
                "item_id": "item-77",
                "expected_url": "https://emby.invalid/emby/Videos/item-77/stream.mkv?api_key=tok1|verifypeer=false",
            }
            self.assertTrue(service._matches_handshake(sess["expected_url"], sess))
            self.assertTrue(service._matches_handshake("https://cdn.invalid/path/item-77.mkv", sess))
            self.assertFalse(service._matches_handshake("file:///local/movie.mkv", sess))
            self.assertFalse(service._matches_handshake("smb://nas/movie.mkv", sess))
            self.assertFalse(service._matches_handshake("plugin://plugin.video.other/?id=1", sess))

    def test_playback_lifecycle_offline_queue_intro_skip_and_reopen(self):
        with KodiStubEnv(settings={"intro_skip_mode": "2", "reopen_detail_after_play": "true"}) as env:
            self._seed_active_server()
            import service
            from resources.lib import state
            from resources.lib.constants import PLAY_SESSION_PROP, REOPEN_DETAIL_PROP
            from resources.lib.errors import NetworkError

            monitor = service.EmbyMonitor()
            player = service.EmbyPlayer(monitor)

            handshake = {
                "token_ts": time.time(),
                "server": "https://emby.invalid",
                "item_id": "ep-10",
                "media_source_id": "ms-10",
                "play_session_id": "ps-10",
                "play_method": "Transcode",
                "expected_url": "https://emby.invalid/emby/Videos/ep-10/master.m3u8",
                "duration_sec": 2400.0,
                "resume_sec": 0.0,
                "intro_range": [20.0, 100.0],
            }
            env.window_props[(10000, PLAY_SESSION_PROP)] = json.dumps(handshake)
            env.window_props[(10000, REOPEN_DETAIL_PROP)] = json.dumps({
                "media_type": "tvshow",
                "item_id": "ser-1",
                "season_id": "sea-1",
            })

            player._playing_file = handshake["expected_url"]
            player._time = 25.0

            with mock.patch("resources.lib.emby.playback.PlaybackService.report_playing") as m_start, \
                 mock.patch("resources.lib.emby.playback.PlaybackService.report_progress") as m_prog, \
                 mock.patch("resources.lib.emby.playback.PlaybackService.report_stopped", side_effect=NetworkError("offline")), \
                 mock.patch("resources.lib.emby.playback.PlaybackService.stop_active_encoding"):
                player.onAVStarted()
                self.assertIsNotNone(player.active_session)
                m_start.assert_called_once()

                # First tick inside intro_range -> auto-skips to 100.0 ONCE
                player.last_progress_ts = time.monotonic() - 15.0
                player.tick()
                self.assertEqual(player.seeks, [100.0])
                self.assertTrue(player.intro_handled)
                m_prog.assert_called_once()

                # Second tick back inside intro range must NOT re-seek
                player._time = 30.0
                player.tick()
                self.assertEqual(player.seeks, [100.0])

                # Stop while offline -> enqueues stop event AND reopens show detail
                player.onPlayBackStopped()
                self.assertIsNone(player.active_session)

            # Verify offline queue captured the failed stop event
            queued = state.get_sync_queue()
            self.assertEqual(len(queued), 1)
            self.assertEqual(queued[0]["payload"]["ItemId"], "ep-10")

            # Verify detail reopen builtin was triggered and prop cleared
            self.assertNotIn((10000, REOPEN_DETAIL_PROP), env.window_props)
            self.assertTrue(
                any("RunPlugin(plugin://plugin.video.embykodi/?action=show_detail" in b for b in env.builtins)
            )

            # Flush sync queue when connectivity returns
            with mock.patch("resources.lib.emby.playback.PlaybackService.report_stopped") as m_flush:
                player.flush_sync_queue()
                m_flush.assert_called_once()
            self.assertEqual(state.get_sync_queue(), [])


if __name__ == "__main__":
    unittest.main()
