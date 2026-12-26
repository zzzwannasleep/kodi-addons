# -*- coding: utf-8 -*-
"""Event-driven background service for Emby-Ver.Kodi (feat.Lin).

Responsibilities:
1. Playback tracking via `EmbyPlayer(xbmc.Player)`:
   - Handshake verification via `PLAY_SESSION_PROP` (prevents cross-talk with local/other plugins)
   - Reports `Sessions/Playing`, periodic `Playing/Progress` (every 10s), and `Playing/Stopped`
   - Offline retry queue (`state.enqueue_sync_event` / `get_sync_queue`) on transient network errors
   - 4s short-timeout stop reporting on Kodi shutdown so Kodi never hangs
   - Releases HLS active encodings (`stop_active_encoding`) when `play_method == "Transcode"`
2. Intro Skip:
   - Mode 1: non-blocking notification prompt when entering `intro_range`
   - Mode 2: auto-seeks past `intro_range[1]` once per playback session
3. Post-playback Detail Dialog Reopen & Widget Refresh:
   - Reopens `ShowDetailDialog` / `MovieDetailDialog` when `REOPEN_DETAIL_PROP` is present
   - Updates `embykodi.widget_reload` and refreshes plugin container if active
4. SmartViewManager passive learning:
   - Calls `SmartViewManager.poll_and_learn()` on lightweight monitor ticks.
"""
import json
import time
import urllib.parse
from typing import Any, Dict, Optional

import xbmc
import xbmcgui

from resources.lib import config, state
from resources.lib.constants import (
    ADDON_ID,
    PLAY_SESSION_PROP,
    REOPEN_DETAIL_PROP,
    SHUTDOWN_TIMEOUT,
    TICKS_PER_SECOND,
)
from resources.lib.emby import EmbyClient
from resources.lib.errors import AuthError, EmbyError, NetworkError
from resources.lib.i18n import L, log
from resources.lib.ux.smart_view import SmartViewManager

PROGRESS_INTERVAL_SEC = 10.0
QUEUE_FLUSH_INTERVAL_SEC = 60.0
HANDSHAKE_MAX_AGE_SEC = 60.0
PLUGIN_PREFIX = "plugin://%s/" % ADDON_ID
WINDOW_FULLSCREEN_VIDEO = 12005


def _sec_to_ticks(sec: float) -> int:
    if not sec or sec <= 0.0:
        return 0
    return int(round(float(sec) * float(TICKS_PER_SECOND)))


def _strip_kodi_pipe(url: str) -> str:
    return (url or "").split("|", 1)[0].strip()


def _matches_handshake(actual_url: str, session: Dict[str, Any]) -> bool:
    """Verify the currently playing file belongs to the Emby handshake session."""
    clean_actual = _strip_kodi_pipe(actual_url)
    if not clean_actual:
        return False
    low = clean_actual.lower()
    if low.startswith("file://") or low.startswith("smb://") or low.startswith("nfs://"):
        return False
    if low.startswith("plugin://") and not low.startswith(PLUGIN_PREFIX.lower()):
        return False

    expected = _strip_kodi_pipe(str(session.get("expected_url") or ""))
    if expected and clean_actual == expected:
        return True

    # Check host/path match or item_id presence
    item_id = str(session.get("item_id") or "")
    if item_id and item_id in clean_actual:
        return True

    # Allow 302 CDN redirect if handshake is very fresh (< 30s) and URL is HTTP(S)
    age = time.time() - float(session.get("token_ts") or 0.0)
    if low.startswith(("http://", "https://")) and -5.0 <= age <= 30.0:
        return True
    return False


class EmbyMonitor(xbmc.Monitor):
    """Tracks Kodi abort and settings changes."""

    def __init__(self):
        super(EmbyMonitor, self).__init__()
        self.settings_dirty = False

    def onSettingsChanged(self) -> None:
        self.settings_dirty = True


class EmbyPlayer(xbmc.Player):
    """Event-driven player tracking Emby playstate, intro skip, and detail reopen."""

    def __init__(self, monitor: EmbyMonitor):
        super(EmbyPlayer, self).__init__()
        self.monitor = monitor
        self.active_session = None  # type: Optional[Dict[str, Any]]
        self.last_position_sec = 0.0
        self.is_paused = False
        self.last_progress_ts = 0.0
        self.intro_handled = False
        self._entered_fullscreen = False
        self._stop_requested = False

    def _build_client(self) -> Optional[EmbyClient]:
        client = EmbyClient.from_active_state(abort_check=self.monitor.abortRequested)
        if not client.server_url or not client.token:
            return None
        return client

    def _make_payload(self, session: Dict[str, Any], pos_sec: float,
                      event_name: str = "") -> Dict[str, Any]:
        payload = {
            "ItemId": str(session.get("item_id") or ""),
            "MediaSourceId": str(session.get("media_source_id") or ""),
            "PlaySessionId": str(session.get("play_session_id") or ""),
            "PositionTicks": _sec_to_ticks(pos_sec),
            "CanSeek": True,
            "IsPaused": bool(self.is_paused),
            "PlayMethod": str(session.get("play_method") or "DirectPlay"),
        }
        if event_name:
            payload["EventName"] = event_name
        return payload

    def _report_safe(self, kind: str, payload: Dict[str, Any],
                     play_method: str = "DirectPlay",
                     shutting_down: bool = False) -> bool:
        client = self._build_client()
        if client is None:
            return False

        timeout = SHUTDOWN_TIMEOUT if shutting_down else None
        try:
            if kind == "start":
                client.playback.report_playing(payload)
            elif kind == "progress":
                client.playback.report_progress(payload)
            elif kind == "stop":
                client.playback.report_stopped(payload, timeout=timeout)
                if play_method == "Transcode" and payload.get("PlaySessionId"):
                    try:
                        client.playback.stop_active_encoding(
                            payload["PlaySessionId"], timeout=SHUTDOWN_TIMEOUT
                        )
                    except EmbyError:
                        pass
            return True
        except AuthError:
            # Do not block shutdown; outside shutdown, invalidate stale token
            if not shutting_down:
                state.clear_active_token()
            log("Service: AuthError during %s report" % kind)
            return False
        except (NetworkError, EmbyError) as exc:
            log("Service: %s report failed (%s)" % (kind, exc))
            if kind == "stop":
                state.enqueue_sync_event({"kind": "stop", "payload": payload})
            return False

    def _consume_handshake(self) -> Optional[Dict[str, Any]]:
        home = xbmcgui.Window(10000)
        raw = home.getProperty(PLAY_SESSION_PROP) or ""
        if not raw:
            return None
        home.clearProperty(PLAY_SESSION_PROP)
        try:
            data = json.loads(raw)
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        age = time.time() - float(data.get("token_ts") or 0.0)
        if age < -5.0 or age > HANDSHAKE_MAX_AGE_SEC:
            return None
        return data

    def onAVStarted(self) -> None:
        session = self._consume_handshake()
        if not session:
            self.active_session = None
            return

        try:
            playing_file = self.getPlayingFile()
        except Exception:
            playing_file = ""

        if not _matches_handshake(playing_file, session):
            log("Service: ignoring non-Emby playback %s" % playing_file[:80])
            self.active_session = None
            return

        self.active_session = session
        self.is_paused = False
        self.intro_handled = False
        self._entered_fullscreen = False
        self._stop_requested = False
        try:
            self.last_position_sec = max(0.0, float(self.getTime()))
        except Exception:
            self.last_position_sec = float(session.get("resume_sec") or 0.0)
        self.last_progress_ts = time.monotonic()

        payload = self._make_payload(session, self.last_position_sec)
        self._report_safe("start", payload, play_method=session.get("play_method", "DirectPlay"))

    def onPlayBackPaused(self) -> None:
        if not self.active_session:
            return
        self.is_paused = True
        self._refresh_position()
        payload = self._make_payload(self.active_session, self.last_position_sec, event_name="Pause")
        self._report_safe("progress", payload)

    def onPlayBackResumed(self) -> None:
        if not self.active_session:
            return
        self.is_paused = False
        self._refresh_position()
        payload = self._make_payload(self.active_session, self.last_position_sec, event_name="Unpause")
        self._report_safe("progress", payload)

    def onPlayBackSeek(self, time_ms: int, seekOffset: int) -> None:
        if not self.active_session:
            return
        self.last_position_sec = max(0.0, float(time_ms) / 1000.0)
        payload = self._make_payload(self.active_session, self.last_position_sec, event_name="TimeSeek")
        self._report_safe("progress", payload)

    def onPlayBackSeekChapter(self, chapter: int) -> None:
        if not self.active_session:
            return
        self._refresh_position()
        payload = self._make_payload(self.active_session, self.last_position_sec, event_name="TimeSeek")
        self._report_safe("progress", payload)

    def onPlayBackStopped(self) -> None:
        self._finish_session(ended=False)

    def onPlayBackEnded(self) -> None:
        self._finish_session(ended=True)

    def onPlayBackError(self) -> None:
        self._finish_session(ended=False, failed=True)

    def _refresh_position(self) -> None:
        try:
            if self.isPlayingVideo():
                pos = float(self.getTime())
                if pos >= 0.0:
                    self.last_position_sec = pos
        except Exception:
            pass

    def _finish_session(self, ended: bool = False, failed: bool = False,
                        shutting_down: bool = False) -> None:
        session = self.active_session
        if not session:
            return
        self.active_session = None
        self.is_paused = False
        self.intro_handled = False
        self._entered_fullscreen = False
        self._stop_requested = False

        pos_sec = self.last_position_sec
        duration_sec = float(session.get("duration_sec") or 0.0)
        if ended and duration_sec > 0.0:
            pos_sec = max(pos_sec, duration_sec)

        payload = self._make_payload(session, pos_sec)
        if failed:
            payload["Failed"] = True
        self._report_safe(
            "stop",
            payload,
            play_method=session.get("play_method", "DirectPlay"),
            shutting_down=shutting_down,
        )

        if shutting_down:
            return

        # Signal widgets & refresh active plugin folder
        home = xbmcgui.Window(10000)
        home.setProperty("embykodi.widget_reload", str(int(time.time())))

        # Reopen detail dialog if requested
        self._maybe_reopen_detail()

        folder = xbmc.getInfoLabel("Container.FolderPath") or ""
        if folder.startswith(PLUGIN_PREFIX) and xbmcgui.getCurrentWindowDialogId() == 9999:
            xbmc.executebuiltin("Container.Refresh")

    def _maybe_reopen_detail(self) -> None:
        home = xbmcgui.Window(10000)
        raw = home.getProperty(REOPEN_DETAIL_PROP) or ""
        if not raw:
            return
        home.clearProperty(REOPEN_DETAIL_PROP)
        if not config.get_bool("reopen_detail_after_play", True):
            return
        try:
            info = json.loads(raw)
        except ValueError:
            return
        if not isinstance(info, dict):
            return
        mtype = info.get("media_type")
        item_id = info.get("item_id")
        if not item_id:
            return
        if mtype == "tvshow":
            params = {"action": "show_detail", "item_id": str(item_id)}
            if info.get("season_id"):
                params["season_id"] = str(info["season_id"])
            url = "%s?%s" % (PLUGIN_PREFIX, urllib.parse.urlencode(params))
            xbmc.executebuiltin("RunPlugin(%s)" % url)
        elif mtype == "movie":
            params = {"action": "movie_detail", "item_id": str(item_id)}
            url = "%s?%s" % (PLUGIN_PREFIX, urllib.parse.urlencode(params))
            xbmc.executebuiltin("RunPlugin(%s)" % url)

    def tick(self) -> None:
        """Called every ~0.3s by the service loop for progress reporting, intro skip & stop-on-exit."""
        if not self.active_session:
            return
        if not self.isPlayingVideo():
            return

        try:
            win_id = xbmcgui.getCurrentWindowId()
        except Exception:
            win_id = 0
        if win_id == WINDOW_FULLSCREEN_VIDEO:
            self._entered_fullscreen = True
        elif self._entered_fullscreen and win_id > 0:
            if not self._stop_requested:
                self._stop_requested = True
                try:
                    self.stop()
                except Exception:
                    pass
            return

        self._refresh_position()
        now = time.monotonic()

        # Intro Skip check
        self._check_intro_skip()

        # Periodic progress report every 10s
        if (now - self.last_progress_ts) >= PROGRESS_INTERVAL_SEC:
            self.last_progress_ts = now
            payload = self._make_payload(
                self.active_session, self.last_position_sec, event_name="TimeUpdate"
            )
            self._report_safe("progress", payload)

    def _check_intro_skip(self) -> None:
        if self.intro_handled or not self.active_session:
            return
        mode = config.get_int("intro_skip_mode", 1)
        if mode == 0:
            return
        intro = self.active_session.get("intro_range")
        if not isinstance(intro, (list, tuple)) or len(intro) != 2:
            return
        try:
            start_sec = float(intro[0])
            end_sec = float(intro[1])
        except (TypeError, ValueError):
            return
        if end_sec <= start_sec + 3.0:
            return
        pos = self.last_position_sec
        if start_sec <= pos <= (end_sec - 2.0):
            self.intro_handled = True
            if mode == 2:
                try:
                    self.seekTime(end_sec)
                    xbmcgui.Dialog().notification(
                        L(30001), L(30502), xbmcgui.NOTIFICATION_INFO, 2500
                    )
                except Exception as exc:
                    log("Service: auto intro skip failed: %s" % exc)
            elif mode == 1:
                xbmcgui.Dialog().notification(
                    L(30501),
                    L(30503, int(end_sec - pos)),
                    xbmcgui.NOTIFICATION_INFO,
                    4000,
                )

    def flush_sync_queue(self) -> None:
        """Retry offline queued stop events when connectivity returns."""
        queue = state.get_sync_queue()
        if not queue:
            return
        client = self._build_client()
        if client is None:
            return
        remaining = []
        for idx, ev in enumerate(queue):
            payload = ev.get("payload")
            if not isinstance(payload, dict):
                continue
            try:
                client.playback.report_stopped(payload, timeout=SHUTDOWN_TIMEOUT)
            except AuthError:
                remaining.extend(queue[idx:])
                break
            except EmbyError:
                remaining.extend(queue[idx:])
                break
        if len(remaining) != len(queue):
            state.save_sync_queue(remaining)

    def shutdown(self) -> None:
        if self.active_session:
            self._finish_session(ended=False, shutting_down=True)


def run_service() -> None:
    log("Service starting for %s" % ADDON_ID)
    monitor = EmbyMonitor()
    player = EmbyPlayer(monitor)
    smart_view = SmartViewManager(ADDON_ID)
    last_flush = time.monotonic()

    while not monitor.waitForAbort(0.3):
        if monitor.settings_dirty:
            monitor.settings_dirty = False
            smart_view._prefs_cache = None

        try:
            player.tick()
        except Exception as exc:
            log("Service player tick error: %s" % exc)

        try:
            smart_view.poll_and_learn()
        except Exception as exc:
            log("Service smart_view error: %s" % exc)

        try:
            smart_view.poll_infinite_scroll()
        except Exception as exc:
            log("Service infinite_scroll error: %s" % exc)

        now = time.monotonic()
        if not player.active_session and (now - last_flush) >= QUEUE_FLUSH_INTERVAL_SEC:
            last_flush = now
            try:
                player.flush_sync_queue()
            except Exception as exc:
                log("Service queue flush error: %s" % exc)

    player.shutdown()
    log("Service stopped cleanly")


if __name__ == "__main__":
    run_service()
