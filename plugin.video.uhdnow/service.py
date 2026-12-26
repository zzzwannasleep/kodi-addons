# -*- coding: utf-8 -*-
"""Event-driven background playback sync service and cross-skin SmartView learner."""

from collections import deque
import json
import threading
import time
import urllib.parse

import xbmc
import xbmcgui

from resources.lib import auth
from resources.lib import config
from resources.lib import constants
from resources.lib import state
from resources.lib.client import UhdClient
from resources.lib.errors import (
    AuthError,
    ForbiddenError,
    NetworkError,
    RateLimitError,
    UhdError,
)
from resources.lib.i18n import log
from resources.lib.smart_view import SmartViewManager
from resources.lib.stream_proxy import StreamProxyServer

MAX_POSITION_MS = 604800000  # 7 days in ms (OpenAPI upper bound)
CLAIM_TTL_SEC = 120.0
PLUGIN_PREFIX = "plugin://%s/" % constants.ADDON_ID
WINDOW_FULLSCREEN_VIDEO = 12005


def clamp_position_ms(val):
    try:
        ms = int(val)
    except (TypeError, ValueError):
        return 0
    if ms < 0:
        return 0
    if ms > MAX_POSITION_MS:
        return MAX_POSITION_MS
    return ms


def normalize_stream_fingerprint(url):
    """Strip Kodi pipe options and query parameters from a playing file URL."""
    if not url or not isinstance(url, str):
        return ""
    base = url.split("|", 1)[0]
    parsed = urllib.parse.urlsplit(base)
    return "%s://%s%s" % (parsed.scheme, parsed.netloc, parsed.path)


class ReportEvent(object):
    """Immutable playback sync event using position_ms (milliseconds, NOT ticks)."""

    def __init__(self, kind, session_nonce, item_type, item_id, asset_id, position_ms, is_shutdown=False):
        self.kind = kind  # "progress" | "stopped" | "finished"
        self.session_nonce = session_nonce
        self.item_type = item_type
        self.item_id = item_id
        self.asset_id = asset_id
        self.position_ms = clamp_position_ms(position_ms)
        self.is_shutdown = bool(is_shutdown)

    def to_dict(self):
        return {
            "kind": self.kind,
            "session_nonce": self.session_nonce,
            "item_type": self.item_type,
            "item_id": self.item_id,
            "asset_id": self.asset_id,
            "position_ms": self.position_ms,
        }

    @classmethod
    def from_dict(cls, data):
        return cls(
            kind=str(data.get("kind") or "stopped"),
            session_nonce=str(data.get("session_nonce") or ""),
            item_type=str(data.get("item_type") or "movie"),
            item_id=str(data.get("item_id") or ""),
            asset_id=str(data.get("asset_id") or ""),
            position_ms=int(data.get("position_ms") or 0),
            is_shutdown=False,
        )


class CoalescingReportQueue(object):
    """Single-slot coalescing progress + FIFO terminal event queue."""

    def __init__(self):
        self._cond = threading.Condition()
        self._latest_progress = None
        self._terminal_queue = deque()
        self._stopping = False

    def push_progress(self, event):
        with self._cond:
            if self._stopping:
                return
            self._latest_progress = event
            self._cond.notify()

    def push_terminal(self, event):
        with self._cond:
            if (
                self._latest_progress is not None
                and self._latest_progress.session_nonce == event.session_nonce
            ):
                self._latest_progress = None
            self._terminal_queue.append(event)
            self._cond.notify()

    def mark_stopping(self):
        with self._cond:
            self._stopping = True
            self._latest_progress = None
            self._cond.notify_all()

    def pop(self, timeout=1.0):
        with self._cond:
            while not self._terminal_queue and self._latest_progress is None and not self._stopping:
                if not self._cond.wait(timeout=timeout):
                    return None
            if self._terminal_queue:
                return self._terminal_queue.popleft()
            if self._latest_progress is not None and not self._stopping:
                ev = self._latest_progress
                self._latest_progress = None
                return ev
            return None


class ReportWorker(threading.Thread):
    """Dedicated serial worker thread that flushes playback events and persists retries."""

    def __init__(self, queue, monitor, player):
        super(ReportWorker, self).__init__(name="uhdnow-sync-worker")
        self.daemon = True
        self._queue = queue
        self._monitor = monitor
        self._player = player
        self._client_dirty = True
        self._client = None
        self._rate_limit_until = 0.0
        self._last_disk_flush = 0.0

    def mark_settings_changed(self):
        self._client_dirty = True

    def _get_client(self):
        if self._client is None or self._client_dirty:
            self._client = UhdClient()
            self._client_dirty = False
        return self._client

    def _send_once(self, client, event):
        timeout = 4.0 if event.is_shutdown else None
        if event.kind == "progress":
            return client.report_progress(
                event.item_type, event.item_id, event.asset_id, event.position_ms
            )
        if event.kind == "finished":
            return client.report_finished(
                event.item_type, event.item_id, event.asset_id, event.position_ms, timeout=timeout
            )
        return client.report_stopped(
            event.item_type, event.item_id, event.asset_id, event.position_ms, timeout=timeout
        )

    def _dispatch(self, event):
        if not config.get_bool("sync_progress", True):
            return True
        if not event.item_id or not event.asset_id:
            return True

        now = time.monotonic()
        if event.kind == "progress" and now < self._rate_limit_until:
            return True

        client = self._get_client()
        max_retries = 0 if (event.is_shutdown or event.kind == "progress") else 2
        attempt = 0
        auth_retried = False

        while True:
            try:
                self._send_once(client, event)
                if event.kind in ("stopped", "finished") and not event.is_shutdown:
                    self._maybe_refresh_container()
                return True
            except AuthError:
                if event.is_shutdown or auth_retried:
                    return False
                auth_retried = True
                state.clear_token()
                try:
                    if not auth.ensure_authenticated(client):
                        return False
                except Exception:
                    return False
            except ForbiddenError as exc:
                log("Playback report forbidden (%s): %s" % (event.kind, exc), xbmc.LOGWARNING)
                return True
            except RateLimitError:
                self._rate_limit_until = time.monotonic() + 10.0
                if event.kind == "progress" or event.is_shutdown:
                    return True
                if attempt < 1:
                    attempt += 1
                    time.sleep(2.0)
                    continue
                return False
            except (NetworkError, UhdError) as exc:
                log("Playback report error (%s): %s" % (event.kind, exc), xbmc.LOGWARNING)
                if attempt < max_retries:
                    attempt += 1
                    time.sleep(float(attempt))
                    continue
                return False
            except Exception as exc:
                log("Unexpected playback report failure: %s" % exc, xbmc.LOGERROR)
                return False

    def _maybe_refresh_container(self):
        try:
            if self._monitor.abortRequested():
                return
            if self._player.isPlayingVideo():
                return
            folder = xbmc.getInfoLabel("Container.FolderPath") or ""
            if folder.startswith(PLUGIN_PREFIX):
                xbmc.executebuiltin("Container.Refresh")
        except Exception:
            pass

    def _flush_persisted_queue(self):
        if not config.get_bool("sync_progress", True) or not state.get_token():
            return
        queued = state.get_playback_queue() or []
        if not queued:
            return
        remaining = []
        for idx, raw in enumerate(queued):
            if self._monitor.abortRequested():
                remaining.extend(queued[idx:])
                break
            if not isinstance(raw, dict):
                continue
            ev = ReportEvent.from_dict(raw)
            if not self._dispatch(ev):
                remaining.append(raw)
        state.save_playback_queue(remaining)

    def run(self):
        self._flush_persisted_queue()
        self._last_disk_flush = time.monotonic()

        while True:
            ev = self._queue.pop(timeout=1.0)
            if ev is not None:
                ok = self._dispatch(ev)
                if (not ok) and ev.kind in ("stopped", "finished"):
                    state.enqueue_playback_event(ev.to_dict())
            elif self._monitor.abortRequested():
                break
            else:
                # Periodically retry persisted terminal events every 60s
                if (time.monotonic() - self._last_disk_flush) >= 60.0:
                    self._last_disk_flush = time.monotonic()
                    self._flush_persisted_queue()


class UHDPlayer(xbmc.Player):
    """Event-driven player tracker with stream fingerprint anti-cross-talk verification."""

    def __init__(self, report_queue):
        super(UHDPlayer, self).__init__()
        self._queue = report_queue
        self._lock = threading.Lock()
        self._session = None

    def _claim_and_verify(self):
        win = xbmcgui.Window(10000)
        raw = win.getProperty(constants.PLAY_SESSION_PROP)
        if not raw:
            return None
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            win.clearProperty(constants.PLAY_SESSION_PROP)
            return None
        if not isinstance(payload, dict):
            win.clearProperty(constants.PLAY_SESSION_PROP)
            return None

        created_at = float(payload.get("created_at") or 0.0)
        if (time.time() - created_at) > CLAIM_TTL_SEC:
            win.clearProperty(constants.PLAY_SESSION_PROP)
            return None

        try:
            playing_file = self.getPlayingFile()
        except Exception:
            return None

        actual_fp = normalize_stream_fingerprint(playing_file)
        expected_fp = str(payload.get("stream_fingerprint") or "")
        asset_id = str(payload.get("asset_id") or "")
        proxy_stream_id = str(payload.get("proxy_stream_id") or "")
        matched = (
            (actual_fp == expected_fp)
            or (asset_id and ("/play/video/%s" % asset_id) in actual_fp)
            or (proxy_stream_id and ("/stream/%s" % proxy_stream_id) in actual_fp)
            or (asset_id and ("/stream/%s" % asset_id) in actual_fp)
        )
        if not matched:
            return None

        win.clearProperty(constants.PLAY_SESSION_PROP)
        return payload

    def _terminate_locked(self, kind, is_shutdown=False):
        sess = self._session
        if not sess or sess.get("terminated"):
            return
        sess["terminated"] = True
        if kind == "finished":
            pos_ms = max(sess["last_pos_ms"], sess["duration_ms"])
        else:
            pos_ms = sess["last_pos_ms"]
        self._queue.push_terminal(
            ReportEvent(
                kind=kind,
                session_nonce=sess["session_nonce"],
                item_type=sess["item_type"],
                item_id=sess["item_id"],
                asset_id=sess["asset_id"],
                position_ms=pos_ms,
                is_shutdown=is_shutdown,
            )
        )
        self._session = None
        if not is_shutdown:
            self._maybe_reopen_detail()

    def _maybe_reopen_detail(self):
        home = xbmcgui.Window(10000)
        raw = home.getProperty(constants.REOPEN_DETAIL_PROP) or ""
        if not raw:
            return
        home.clearProperty(constants.REOPEN_DETAIL_PROP)
        if not config.get_bool("reopen_detail_after_play", True):
            return
        try:
            info = json.loads(raw)
        except (TypeError, ValueError):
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

    def _safe_current_ms(self):
        try:
            return clamp_position_ms(int(self.getTime() * 1000.0))
        except Exception:
            return None

    def onAVStarted(self):
        payload = self._claim_and_verify()
        if not payload:
            return
        duration_ms = int(payload.get("duration_sec") or 0) * 1000
        try:
            total = self.getTotalTime()
            if total and total > 0:
                duration_ms = int(total * 1000.0)
        except Exception:
            pass
        cur_ms = self._safe_current_ms() or 0

        with self._lock:
            if self._session and not self._session.get("terminated"):
                self._terminate_locked("stopped")
            self._session = {
                "session_nonce": str(payload.get("session_nonce") or ""),
                "item_type": str(payload.get("item_type") or "movie"),
                "item_id": str(payload.get("item_id") or ""),
                "asset_id": str(payload.get("asset_id") or ""),
                "duration_ms": clamp_position_ms(duration_ms),
                "last_pos_ms": cur_ms,
                "last_report_mono": time.monotonic(),
                "is_paused": False,
                "terminated": False,
                "entered_fullscreen": False,
                "stop_requested": False,
            }

    def onPlayBackPaused(self):
        with self._lock:
            sess = self._session
            if not sess or sess.get("terminated"):
                return
            sess["is_paused"] = True
            cur = self._safe_current_ms()
            if cur is not None:
                sess["last_pos_ms"] = cur
            self._queue.push_progress(
                ReportEvent(
                    kind="progress",
                    session_nonce=sess["session_nonce"],
                    item_type=sess["item_type"],
                    item_id=sess["item_id"],
                    asset_id=sess["asset_id"],
                    position_ms=sess["last_pos_ms"],
                )
            )

    def onPlayBackResumed(self):
        with self._lock:
            sess = self._session
            if not sess or sess.get("terminated"):
                return
            sess["is_paused"] = False
            sess["last_report_mono"] = time.monotonic()
            cur = self._safe_current_ms()
            if cur is not None:
                sess["last_pos_ms"] = cur
            self._queue.push_progress(
                ReportEvent(
                    kind="progress",
                    session_nonce=sess["session_nonce"],
                    item_type=sess["item_type"],
                    item_id=sess["item_id"],
                    asset_id=sess["asset_id"],
                    position_ms=sess["last_pos_ms"],
                )
            )

    def onPlayBackSeek(self, seek_time_ms, seek_offset):
        with self._lock:
            sess = self._session
            if not sess or sess.get("terminated"):
                return
            pos_ms = clamp_position_ms(seek_time_ms)
            if pos_ms == 0:
                cur = self._safe_current_ms()
                if cur is not None:
                    pos_ms = cur
            sess["last_pos_ms"] = pos_ms
            sess["last_report_mono"] = time.monotonic()
            self._queue.push_progress(
                ReportEvent(
                    kind="progress",
                    session_nonce=sess["session_nonce"],
                    item_type=sess["item_type"],
                    item_id=sess["item_id"],
                    asset_id=sess["asset_id"],
                    position_ms=pos_ms,
                )
            )

    def onPlayBackSeekChapter(self, chapter):
        with self._lock:
            sess = self._session
            if not sess or sess.get("terminated"):
                return
            cur = self._safe_current_ms()
            if cur is not None:
                sess["last_pos_ms"] = cur
            sess["last_report_mono"] = time.monotonic()
            self._queue.push_progress(
                ReportEvent(
                    kind="progress",
                    session_nonce=sess["session_nonce"],
                    item_type=sess["item_type"],
                    item_id=sess["item_id"],
                    asset_id=sess["asset_id"],
                    position_ms=sess["last_pos_ms"],
                )
            )

    def onPlayBackStopped(self):
        with self._lock:
            self._terminate_locked("stopped")

    def onPlayBackEnded(self):
        with self._lock:
            self._terminate_locked("finished")

    def onPlayBackError(self):
        with self._lock:
            self._terminate_locked("stopped")

    def tick(self):
        """Called every ~0.25s by Monitor to sample playback position, emit progress, and stop background playback."""
        interval = max(10, config.get_int("report_interval", 15))
        should_stop = False
        with self._lock:
            sess = self._session
            if not sess or sess.get("terminated"):
                return
            if not self.isPlayingVideo():
                return
            try:
                win_id = xbmcgui.getCurrentWindowId()
            except Exception:
                win_id = 0
            if win_id == WINDOW_FULLSCREEN_VIDEO:
                sess["entered_fullscreen"] = True
            elif sess.get("entered_fullscreen") and win_id > 0:
                if not sess.get("stop_requested"):
                    sess["stop_requested"] = True
                    should_stop = True
            if should_stop or sess.get("stop_requested"):
                pass
            elif not sess.get("is_paused"):
                cur = self._safe_current_ms()
                if cur is not None:
                    sess["last_pos_ms"] = cur
                now = time.monotonic()
                if (now - sess["last_report_mono"]) >= float(interval):
                    sess["last_report_mono"] = now
                    self._queue.push_progress(
                        ReportEvent(
                            kind="progress",
                            session_nonce=sess["session_nonce"],
                            item_type=sess["item_type"],
                            item_id=sess["item_id"],
                            asset_id=sess["asset_id"],
                            position_ms=sess["last_pos_ms"],
                        )
                    )
        if should_stop:
            try:
                self.stop()
            except Exception:
                pass

    def shutdown(self):
        with self._lock:
            self._terminate_locked("stopped", is_shutdown=True)


class UHDMonitor(xbmc.Monitor):
    def __init__(self, worker, smart_view):
        super(UHDMonitor, self).__init__()
        self._worker = worker
        self._smart_view = smart_view

    def onSettingsChanged(self):
        self._worker.mark_settings_changed()
        self._smart_view.on_settings_changed()


def run_service():
    proxy = StreamProxyServer()
    try:
        proxy.start()
    except Exception as exc:
        log("StreamProxy startup failed (falling back to direct URLs): %s" % exc, xbmc.LOGWARNING)
        proxy = None

    queue = CoalescingReportQueue()
    player = UHDPlayer(queue)
    smart_view = SmartViewManager()
    worker = ReportWorker(queue, None, player)
    monitor = UHDMonitor(worker, smart_view)
    worker._monitor = monitor
    worker.start()

    log("UHDNow background service started", xbmc.LOGINFO)
    while not monitor.waitForAbort(0.25):
        player.tick()
        try:
            smart_view.poll_and_learn()
        except Exception as exc:
            log("SmartView poll error: %s" % exc, xbmc.LOGWARNING)
        try:
            smart_view.poll_infinite_scroll()
        except Exception as exc:
            log("InfiniteScroll poll error: %s" % exc, xbmc.LOGWARNING)

    player.shutdown()
    queue.mark_stopping()
    worker.join(timeout=5.0)
    if proxy is not None:
        proxy.stop()
    log("UHDNow background service stopped", xbmc.LOGINFO)


if __name__ == "__main__":
    run_service()
