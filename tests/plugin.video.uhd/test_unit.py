# -*- coding: utf-8 -*-
"""Offline unit tests for plugin.video.uhd (no server or Kodi runtime needed).

Run: python -m unittest tests/plugin.video.uhd/test_unit.py
"""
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

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
ADDON_DIR = os.path.join(ROOT, "plugin.video.uhd")
if ADDON_DIR not in sys.path:
    sys.path.insert(0, ADDON_DIR)

from resources.lib.api import ApiError, AuthError, TICKS_PER_SEC, UHD  # noqa: E402


# ----------------------------------------------------------------- Kodi stubs
class _FakeResponse(object):
    """Minimal urllib response supporting optional headers and context manager."""

    def __init__(self, data, headers=None, has_headers=True):
        self._data = data
        if has_headers:
            self.headers = headers or {}

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return False


class _FakeActor(object):
    def __init__(self, name, role="", order=0, thumbnail=""):
        self.name = name
        self.role = role
        self.order = order
        self.thumbnail = thumbnail


class _FakeVideoInfoTag(object):
    def __init__(self):
        self.media_type = None
        self.title = None
        self.original_title = None
        self.plot = None
        self.year = None
        self.genres = None
        self.studios = None
        self.mpaa = None
        self.rating = None
        self.tagline = None
        self.premiered = None
        self.duration = None
        self.episode = None
        self.season = None
        self.tvshow_title = None
        self.cast = None
        self.directors = None
        self.writers = None
        self.unique_ids = None
        self.unique_ids_default = None
        self.playcount = None
        self.resume_point = None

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

    def setGenres(self, v):
        self.genres = v

    def setStudios(self, v):
        self.studios = v

    def setMpaa(self, v):
        self.mpaa = v

    def setRating(self, v):
        self.rating = v

    def setTagLine(self, v):
        self.tagline = v

    def setPremiered(self, v):
        self.premiered = v

    def setDuration(self, v):
        self.duration = v

    def setEpisode(self, v):
        self.episode = v

    def setSeason(self, v):
        self.season = v

    def setTvShowTitle(self, v):
        self.tvshow_title = v

    def setCast(self, v):
        self.cast = v

    def setDirectors(self, v):
        self.directors = v

    def setWriters(self, v):
        self.writers = v

    def setUniqueIDs(self, ids, defaultrating=""):
        self.unique_ids = ids
        self.unique_ids_default = defaultrating

    def setPlaycount(self, v):
        self.playcount = v

    def setResumePoint(self, resume, duration):
        self.resume_point = (resume, duration)


class _FakeListItem(object):
    def __init__(self, label="", path=""):
        self.label = label
        self.path = path
        self.art = {}
        self.properties = {}
        self.context_menu = []
        self.subtitles = []
        self.is_folder = False
        self.content_lookup = True
        self._tag = _FakeVideoInfoTag()

    def setArt(self, art):
        self.art = dict(art)

    def getVideoInfoTag(self):
        return self._tag

    def setProperty(self, k, v):
        self.properties[k] = v

    def setIsFolder(self, v):
        self.is_folder = bool(v)

    def setContentLookup(self, v):
        self.content_lookup = bool(v)

    def setSubtitles(self, subs):
        self.subtitles = list(subs)

    def addContextMenuItems(self, items):
        self.context_menu.extend(items)


class KodiStubEnv(object):
    """Installs clean in-memory Kodi module stubs and a temp profile dir."""

    KODI_MODS = ("xbmc", "xbmcgui", "xbmcplugin", "xbmcaddon", "xbmcvfs")
    ADDON_MODS = ("resources.lib.session", "resources.lib.listing",
                  "service", "main")

    def __init__(self, settings=None, strings=None, argv=None):
        self.profile = tempfile.mkdtemp(prefix="uhd-unit-")
        self.settings = {
            "server": "https://example.invalid",
            "username": "alice",
            "password": "secret",
            "device_id": "dev-1",
            "timeout": "20",
            "verify_ssl": "true",
            "page_size": "50",
            "sort_by": "0",
            "sort_desc": "false",
            "view_mode": "0",
            "root_view_mode": "0",
            "ask_version": "true",
        }
        if settings:
            self.settings.update(settings)
        self.strings = dict(strings or {})
        self.argv = list(argv or ["plugin://plugin.video.uhd/", "1", ""])

        self.logs = []
        self.builtins = []
        self.notifications = []
        self.dir_items = []
        self.dir_batches = []
        self.end_calls = []
        self.resolved_calls = []
        self.window_props = {}
        self.info_labels = {}
        self.cond_vis = {}
        self.addon_init_count = 0

        self._saved_modules = {}
        self._saved_argv = None

    def install(self):
        self._saved_argv = list(sys.argv)
        sys.argv = list(self.argv)
        for name in self.KODI_MODS + self.ADDON_MODS:
            self._saved_modules[name] = sys.modules.get(name)
            sys.modules.pop(name, None)

        env = self

        # xbmc
        xbmc = types.ModuleType("xbmc")
        xbmc.LOGINFO = 1
        xbmc.LOGWARNING = 3
        xbmc.LOGERROR = 4
        xbmc.Actor = _FakeActor
        xbmc.log = lambda msg, level=1: env.logs.append((msg, level))
        xbmc.executebuiltin = lambda cmd: env.builtins.append(cmd)
        xbmc.getInfoLabel = lambda k: env.info_labels.get(k, "")
        xbmc.getCondVisibility = lambda k: env.cond_vis.get(k, False)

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
            def isPlayingVideo(self):
                return False

            def getTime(self):
                return 0.0

        xbmc.Monitor = _Monitor
        xbmc.Player = _Player

        # xbmcgui
        xbmcgui = types.ModuleType("xbmcgui")
        xbmcgui.NOTIFICATION_WARNING = "warning"
        xbmcgui.INPUT_ALPHANUM = 0
        xbmcgui.ListItem = _FakeListItem

        class _Window(object):
            def __init__(self, wid):
                self._wid = wid

            def getProperty(self, k):
                return env.window_props.get((self._wid, k), "")

            def setProperty(self, k, v):
                env.window_props[(self._wid, k)] = v

            def clearProperty(self, k):
                env.window_props.pop((self._wid, k), None)

        class _Dialog(object):
            def notification(self, heading, msg, icon="", time_ms=0):
                env.notifications.append((heading, msg))

            def select(self, heading, labels):
                return -1

            def input(self, heading, type=0):
                return ""

        xbmcgui.Window = _Window
        xbmcgui.Dialog = _Dialog

        # xbmcplugin
        xbmcplugin = types.ModuleType("xbmcplugin")
        xbmcplugin.SORT_METHOD_NONE = 0
        xbmcplugin.SORT_METHOD_LABEL = 1
        xbmcplugin.SORT_METHOD_VIDEO_YEAR = 2
        xbmcplugin.SORT_METHOD_VIDEO_RATING = 3
        xbmcplugin.SORT_METHOD_DURATION = 4
        xbmcplugin.addSortMethod = lambda handle, method: None
        xbmcplugin.setContent = lambda handle, content: None
        xbmcplugin.addDirectoryItem = lambda h, u, li, is_folder=False: (
            env.dir_items.append((h, u, li, is_folder))
        )
        xbmcplugin.addDirectoryItems = lambda h, items, total=0: (
            env.dir_batches.append((h, list(items), total))
        )
        xbmcplugin.endOfDirectory = lambda h, succeeded=True, updateListing=False, cacheToDisc=False: (
            env.end_calls.append((h, succeeded, cacheToDisc))
        )
        xbmcplugin.setResolvedUrl = lambda h, succeeded, li: (
            env.resolved_calls.append((h, succeeded, li))
        )

        # xbmcaddon
        xbmcaddon = types.ModuleType("xbmcaddon")

        class _Addon(object):
            def __init__(self):
                env.addon_init_count += 1

            def getAddonInfo(self, key):
                info = {
                    "id": "plugin.video.uhd",
                    "name": "UHD",
                    "profile": env.profile,
                    "path": ADDON_DIR,
                }
                return info.get(key, "")

            def getSetting(self, key):
                return str(env.settings.get(key, ""))

            def getSettingInt(self, key):
                raw = env.settings.get(key, "0")
                try:
                    return int(raw)
                except (ValueError, TypeError):
                    return 0

            def getSettingBool(self, key):
                val = env.settings.get(key, False)
                if isinstance(val, bool):
                    return val
                return str(val).lower() in ("true", "1", "yes")

            def setSetting(self, key, val):
                env.settings[key] = str(val)

            def getLocalizedString(self, sid):
                return env.strings.get(sid, "")

            def openSettings(self):
                pass

        xbmcaddon.Addon = _Addon

        # xbmcvfs
        xbmcvfs = types.ModuleType("xbmcvfs")
        xbmcvfs.translatePath = lambda p: p

        sys.modules["xbmc"] = xbmc
        sys.modules["xbmcgui"] = xbmcgui
        sys.modules["xbmcplugin"] = xbmcplugin
        sys.modules["xbmcaddon"] = xbmcaddon
        sys.modules["xbmcvfs"] = xbmcvfs
        return self

    def teardown(self):
        if self._saved_argv is not None:
            sys.argv = self._saved_argv
        for name, mod in self._saved_modules.items():
            if mod is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = mod
        shutil.rmtree(self.profile, ignore_errors=True)


# ------------------------------------------------------------------ api tests
class TestApi(unittest.TestCase):
    def setUp(self):
        self.api = UHD("https://example.invalid", "dev-1",
                       token="tok123", user_id="u1")

    def test_stream_url_reraises_auth_error_on_401(self):
        err = urllib.error.HTTPError(
            "https://example.invalid/emby/Items/i1/PlaybackInfo",
            401, "Unauthorized", {}, io.BytesIO(b""),
        )
        with mock.patch("urllib.request.urlopen", side_effect=err):
            with self.assertRaises(AuthError):
                self.api.stream_url("i1")

    def test_stream_url_falls_back_on_api_error(self):
        with mock.patch.object(self.api, "_request", side_effect=ApiError("HTTP 500")):
            url, session_id, ms = self.api.stream_url("i1", media_source_id="ms1")
        self.assertIn("/emby/Videos/i1/stream?", url)
        self.assertIn("MediaSourceId=ms1", url)
        self.assertIn("api_key=tok123", url)
        self.assertTrue(session_id)
        self.assertIsNone(ms)

    def test_subtitle_urls_filtering_and_api_key_handling(self):
        source = {
            "Id": "ms1",
            "MediaStreams": [
                # Non-subtitle stream
                {"Type": "Video", "Codec": "hevc", "Index": 0},
                # Graphic subtitle -> skipped
                {"Type": "Subtitle", "Codec": "pgssub", "IsExternal": True, "Index": 1},
                {"Type": "Subtitle", "Codec": "hdmv_pgs_subtitle", "DeliveryUrl": "/sub/2", "Index": 2},
                # Embedded text without DeliveryUrl -> skipped
                {"Type": "Subtitle", "Codec": "subrip", "IsExternal": False, "Index": 3},
                # External text without DeliveryUrl and Index is None -> skipped
                {"Type": "Subtitle", "Codec": "subrip", "IsExternal": True, "Index": None},
                # DeliveryUrl already containing api_key= -> must not duplicate
                {"Type": "Subtitle", "Codec": "subrip", "IsExternal": True, "Index": 4,
                 "DeliveryUrl": "/emby/Videos/i1/ms1/Subtitles/4/Stream.srt?api_key=tok123"},
                # DeliveryUrl without api_key= -> appended
                {"Type": "Subtitle", "Codec": "ass", "IsExternal": True, "Index": 5,
                 "DeliveryUrl": "/emby/Videos/i1/ms1/Subtitles/5/Stream.ass"},
                # External text without DeliveryUrl with valid Index -> built URL
                {"Type": "Subtitle", "Codec": "subrip", "IsExternal": True, "Index": 6},
            ],
        }
        urls = self.api.subtitle_urls("i1", source)
        self.assertEqual(len(urls), 3)
        self.assertEqual(urls[0].count("api_key="), 1)
        self.assertTrue(urls[0].startswith("https://example.invalid/emby/Videos/i1/ms1/Subtitles/4/Stream.srt"))
        self.assertIn("api_key=tok123", urls[1])
        self.assertIn("/Subtitles/6/Stream.srt", urls[2])
        self.assertIn("api_key=tok123", urls[2])

    def test_subtitle_urls_omits_api_key_when_token_is_none(self):
        api_no_tok = UHD("https://example.invalid", "dev-1", token=None, user_id="u1")
        source = {
            "Id": "ms1",
            "MediaStreams": [
                {"Type": "Subtitle", "Codec": "subrip", "IsExternal": True, "Index": 2,
                 "DeliveryUrl": "/emby/Videos/i1/ms1/Subtitles/2/Stream.srt"},
                {"Type": "Subtitle", "Codec": "subrip", "IsExternal": True, "Index": 3},
            ],
        }
        urls = api_no_tok.subtitle_urls("i1", source)
        self.assertEqual(len(urls), 2)
        for u in urls:
            self.assertNotIn("api_key", u)

    def test_authenticate_raises_when_user_or_id_missing(self):
        for payload in ({"AccessToken": "tok123"},
                        {"AccessToken": "tok123", "User": {}},
                        {"AccessToken": "tok123", "User": None}):
            with mock.patch.object(self.api, "_request", return_value=payload):
                with self.assertRaises(AuthError):
                    self.api.authenticate("alice", "secret")

    def test_image_url_omits_api_key_when_token_is_none(self):
        api_no_tok = UHD("https://example.invalid", "dev-1", token=None, user_id="u1")
        url_plain = api_no_tok.image_url("i1", "Primary")
        self.assertNotIn("api_key", url_plain)
        self.assertNotIn("?", url_plain)
        url_tagged = api_no_tok.image_url("i1", "Primary", tag="abc", max_width=300)
        self.assertNotIn("api_key", url_tagged)
        self.assertIn("tag=abc", url_tagged)
        self.assertIn("maxWidth=300", url_tagged)

    def test_request_decompresses_gzip_response(self):
        raw = gzip.compress(json.dumps({"ok": True}).encode("utf-8"))
        resp = _FakeResponse(raw, headers={"Content-Encoding": "gzip"})
        with mock.patch("urllib.request.urlopen", return_value=resp):
            data = self.api._request("GET", "/System/Ping")
        self.assertEqual(data, {"ok": True})

    def test_request_handles_response_without_headers(self):
        raw = json.dumps({"plain": 1}).encode("utf-8")
        resp = _FakeResponse(raw, has_headers=False)
        with mock.patch("urllib.request.urlopen", return_value=resp):
            data = self.api._request("GET", "/System/Ping")
        self.assertEqual(data, {"plain": 1})

    def test_request_retries_502_and_does_not_retry_401(self):
        err502 = urllib.error.HTTPError(
            "https://example.invalid/emby/Ping", 502, "Bad Gateway", {}, io.BytesIO(b""))
        ok_resp = _FakeResponse(b'{"ok": 1}')
        with mock.patch("urllib.request.urlopen", side_effect=[err502, ok_resp]) as m_open, \
                mock.patch("time.sleep"):
            data = self.api._request("GET", "/Ping")
        self.assertEqual(data, {"ok": 1})
        self.assertEqual(m_open.call_count, 2)

        err401 = urllib.error.HTTPError(
            "https://example.invalid/emby/Ping", 401, "Unauthorized", {}, io.BytesIO(b""))
        with mock.patch("urllib.request.urlopen", side_effect=err401) as m_open, \
                mock.patch("time.sleep"):
            with self.assertRaises(AuthError):
                self.api._request("GET", "/Ping")
        self.assertEqual(m_open.call_count, 1)


# -------------------------------------------------------------- session tests
class TestSession(unittest.TestCase):
    def setUp(self):
        self.env = KodiStubEnv().install()
        self.session = importlib.import_module("resources.lib.session")

    def tearDown(self):
        self.env.teardown()

    def _leftover_temps(self):
        return [f for f in os.listdir(self.env.profile) if f.endswith(".tmp")]

    def test_atomic_json_read_write_sort_caps_session(self):
        # sort.json
        self.session.set_sort("lib1", "DateCreated", "Descending")
        self.assertEqual(self.session.get_sort("lib1"), ("DateCreated", "Descending"))
        with open(self.session.SORT_FILE, "r", encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["lib1"]["by"], "DateCreated")
        self.assertEqual(self._leftover_temps(), [])

        # caps.json
        probe = mock.Mock(return_value=True)
        self.assertTrue(self.session.capability("genre_filter", probe))
        self.assertTrue(self.session.capability("genre_filter", probe))
        self.assertEqual(probe.call_count, 1)
        self.assertTrue(os.path.exists(self.session.CAPS_FILE))
        self.assertEqual(self._leftover_temps(), [])

        # session.json
        self.session._write_cache({"server": "https://example.invalid",
                                   "username": "alice",
                                   "token": "tok123",
                                   "user_id": "u1"})
        cached = self.session._read_cache()
        self.assertEqual(cached.get("token"), "tok123")
        self.assertEqual(self._leftover_temps(), [])

    def test_normalize_server_consistency_and_username_invalidation(self):
        # Server normalization: "example.invalid/" and "https://example.invalid" match
        self.env.settings["server"] = "example.invalid/"
        probe = mock.Mock(return_value=True)
        self.assertTrue(self.session.capability("genre_filter", probe))
        self.env.settings["server"] = "https://example.invalid"
        self.assertTrue(self.session.capability("genre_filter", probe))
        self.assertEqual(probe.call_count, 1)

        # Authenticate as alice -> cached under normalized server + username
        def _fake_auth(tok, uid):
            def _auth(self_client, username, password):
                self_client.token = tok
                self_client.user_id = uid
                return tok, uid
            return _auth

        with mock.patch.object(UHD, "authenticate",
                               autospec=True,
                               side_effect=_fake_auth("tok123", "u1")) as m_auth:
            c1 = self.session.get_client(interactive=False)
            self.assertIsNotNone(c1)
            self.assertEqual(c1.token, "tok123")
            self.assertEqual(m_auth.call_count, 1)

            # Same user, server formatting differs -> reuses cached token
            self.env.settings["server"] = "example.invalid/"
            c2 = self.session.get_client(interactive=False)
            self.assertEqual(c2.token, "tok123")
            self.assertEqual(m_auth.call_count, 1)

        # Changing username must invalidate cached token and re-authenticate
        self.env.settings["username"] = "bob"
        with mock.patch.object(UHD, "authenticate",
                               autospec=True,
                               side_effect=_fake_auth("tok456", "u2")) as m_auth:
            c3 = self.session.get_client(interactive=False)
            self.assertIsNotNone(c3)
            self.assertEqual(c3.token, "tok456")
            self.assertEqual(m_auth.call_count, 1)


# -------------------------------------------------------------- service tests
class TestService(unittest.TestCase):
    def setUp(self):
        self.env = KodiStubEnv().install()
        self.service = importlib.import_module("service")

    def tearDown(self):
        self.env.teardown()

    def test_on_settings_changed_clears_api_and_viewed(self):
        rep = self.service.Reporter()
        rep.api = object()
        rep.viewed = "plugin://plugin.video.uhd/"
        rep.onSettingsChanged()
        self.assertIsNone(rep.api)
        self.assertIsNone(rep.viewed)

    def test_claim_handles_malformed_property(self):
        rep = self.service.Reporter()
        for bad in ("onlyone", "two|parts"):
            self.service.HOME.setProperty("uhd.playing", bad)
            self.assertIsNone(rep._claim())
            self.assertEqual(self.service.HOME.getProperty("uhd.playing"), "")

        self.service.HOME.setProperty("uhd.playing", "item1|ms1|sess1")
        self.assertEqual(rep._claim(), ("item1", "ms1", "sess1"))

    def test_ticks_clamps_negative_time_to_zero(self):
        rep = self.service.Reporter()
        rep.player.getTime = lambda: -5.0
        self.assertEqual(rep._ticks(), 0)
        rep.player.getTime = lambda: 12.5
        self.assertEqual(rep._ticks(), int(12.5 * TICKS_PER_SEC))

    def test_run_survives_apply_view_exception(self):
        rep = self.service.Reporter()
        rep._apply_view = mock.Mock(side_effect=RuntimeError("boom"))
        rep.abortRequested = mock.Mock(side_effect=[False, True])
        rep.waitForAbort = mock.Mock(return_value=True)
        rep.run()
        self.assertEqual(rep._apply_view.call_count, 1)


# -------------------------------------------------------------- listing tests
class TestListing(unittest.TestCase):
    def setUp(self):
        self.env = KodiStubEnv(strings={
            30310: "Remove fav",
            30311: "Add fav",
            30312: "Mark unwatched",
            30313: "Mark watched",
        }).install()
        self.listing = importlib.import_module("resources.lib.listing")
        self.api = UHD("https://example.invalid", "dev-1",
                       token="tok123", user_id="u1")

    def tearDown(self):
        self.env.teardown()

    def test_playcount_set_when_played_true_and_playcount_zero(self):
        item = {
            "Id": "m1", "Name": "Film", "Type": "Movie",
            "UserData": {"Played": True, "PlayCount": 0},
        }
        li = self.listing.make_listitem(self.api, item, playable=True)
        self.assertEqual(li.getVideoInfoTag().playcount, 1)

        item_unwatched = {
            "Id": "m2", "Name": "Film 2", "Type": "Movie",
            "UserData": {"Played": False, "PlayCount": 0},
        }
        li2 = self.listing.make_listitem(self.api, item_unwatched, playable=True)
        self.assertEqual(li2.getVideoInfoTag().playcount, 0)

    def test_actor_ordering_sequential_after_directors_and_writers(self):
        item = {
            "Id": "m1", "Name": "Film", "Type": "Movie",
            "People": [
                {"Type": "Director", "Name": "Dir One"},
                {"Type": "Writer", "Name": "Wri One"},
                {"Type": "Actor", "Name": "Actor A", "Role": "Hero"},
                {"Type": "Actor", "Name": "Actor B", "Role": "Sidekick"},
            ],
        }
        li = self.listing.make_listitem(self.api, item, playable=True)
        cast = li.getVideoInfoTag().cast
        self.assertEqual([a.name for a in cast], ["Actor A", "Actor B"])
        self.assertEqual([a.order for a in cast], [0, 1])

    def test_context_menu_caches_localized_labels(self):
        item = {"Id": "m1", "UserData": {"IsFavorite": False, "Played": False}}
        before = self.env.addon_init_count
        for _ in range(5):
            menu = self.listing.context_menu("plugin://plugin.video.uhd/", item)
            self.assertEqual(menu[0][0], "Add fav")
            self.assertEqual(menu[1][0], "Mark watched")
        after = self.env.addon_init_count
        self.assertLessEqual(after - before, 1)

    def test_unique_ids_default_key_when_only_tvdb_present(self):
        item = {
            "Id": "s1", "Name": "Show", "Type": "Series",
            "ProviderIds": {"Tvdb": "98765"},
        }
        li = self.listing.make_listitem(self.api, item, playable=False)
        tag = li.getVideoInfoTag()
        self.assertEqual(tag.unique_ids, {"tvdb": "98765"})
        self.assertIn(tag.unique_ids_default, tag.unique_ids)
        self.assertEqual(tag.unique_ids_default, "tvdb")


# ----------------------------------------------------------------- main tests
class TestMain(unittest.TestCase):
    def setUp(self):
        self.env = KodiStubEnv(
            argv=["plugin://plugin.video.uhd/", "7", "?action=root"]
        ).install()
        self.main = importlib.import_module("main")
        self.api = UHD("https://example.invalid", "dev-1",
                       token="tok123", user_id="u1")

    def tearDown(self):
        self.env.teardown()

    def test_render_omits_msid_so_version_picker_runs(self):
        items = [
            {"Id": "multi", "Name": "Multi", "Type": "Movie",
             "MediaSources": [{"Id": "ms1"}, {"Id": "ms2"}]},
            {"Id": "single", "Name": "Single", "Type": "Movie",
             "MediaSources": [{"Id": "ms_only"}]},
        ]
        self.main.render(self.api, items, "movies")
        self.assertEqual(len(self.env.dir_batches), 1)
        batch = self.env.dir_batches[0][1]
        multi_qs = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(batch[0][0]).query))
        single_qs = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(batch[1][0]).query))
        self.assertNotIn("msid", multi_qs)
        self.assertNotIn("msid", single_qs)

        # Even if the list payload only carried 1 MediaSource, route_play must
        # ask the user when the detail endpoint returns multiple versions.
        self.env.settings["ask_version"] = "true"
        self.main.ARGS = single_qs
        self.api.media_sources = mock.Mock(return_value=[
            {"Id": "ms_only", "Name": "1080p", "Container": "mkv"},
            {"Id": "ms_4k", "Name": "4K Remux", "Container": "mkv"},
        ])
        self.api.stream_url = mock.Mock(return_value=("https://example.invalid/v", "s1", None))
        with mock.patch.object(self.main.xbmcgui.Dialog, "select", return_value=1) as m_sel:
            self.main.route_play(self.api)
        m_sel.assert_called_once()
        self.api.stream_url.assert_called_once_with("single", "ms_4k")

    def test_main_play_calls_set_resolved_url_false_on_api_error(self):
        self.main.ARGS = {"action": "play", "id": "i1"}
        with mock.patch.object(self.main.session, "get_client", return_value=self.api), \
                mock.patch.dict(self.main.ROUTES, {"play": mock.Mock(side_effect=ApiError("boom"))}):
            self.main.main()
        self.assertEqual(len(self.env.resolved_calls), 1)
        self.assertEqual(self.env.resolved_calls[0][0], self.main.HANDLE)
        self.assertFalse(self.env.resolved_calls[0][1])
        self.assertEqual(self.env.end_calls, [])

    def test_main_play_calls_set_resolved_url_false_on_auth_error(self):
        self.main.ARGS = {"action": "play", "id": "i1"}
        with mock.patch.object(self.main.session, "get_client", return_value=self.api), \
                mock.patch.object(self.main.session, "clear_cache"), \
                mock.patch.dict(self.main.ROUTES, {"play": mock.Mock(side_effect=AuthError("bad"))}):
            self.main.main()
        self.assertEqual(len(self.env.resolved_calls), 1)
        self.assertEqual(self.env.resolved_calls[0][0], self.main.HANDLE)
        self.assertFalse(self.env.resolved_calls[0][1])
        self.assertEqual(self.env.end_calls, [])

    def test_int_arg_handles_invalid_and_negative_values(self):
        self.main.ARGS = {"start": "notanint"}
        self.assertEqual(self.main._int_arg("start"), 0)
        self.main.ARGS = {"start": "-10"}
        self.assertEqual(self.main._int_arg("start"), 0)
        self.main.ARGS = {"start": ""}
        self.assertEqual(self.main._int_arg("start"), 0)
        self.main.ARGS = {}
        self.assertEqual(self.main._int_arg("start"), 0)
        self.main.ARGS = {"start": "25"}
        self.assertEqual(self.main._int_arg("start"), 25)


if __name__ == "__main__":
    unittest.main()
