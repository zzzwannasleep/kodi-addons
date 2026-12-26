# -*- coding: utf-8 -*-
"""Shared constants for plugin.video.uhdnow."""

ADDON_ID = "plugin.video.uhdnow"
DEFAULT_ACCESS_DOMAIN = "https://www.uhdnow.com"
ADDON_VERSION = "1.0.0"
DEFAULT_TIMEOUT = 15
MODES = ("normal", "anime")
USER_AGENT = "Kodi/21.0 (%s/%s)" % (ADDON_ID, ADDON_VERSION)

SYNC_QUEUE_FILE = "sync_queue.json"
PLAY_SESSION_PROP = "uhdnow.active_session"
REOPEN_DETAIL_PROP = "uhdnow.reopen_detail"
PROXY_PORT_PROP = "uhdnow.proxy_port"
PROXY_SECRET_PROP = "uhdnow.proxy_secret"

API_PREFIX = "/api/v1/stream"
DANMU_PREFIX = "/api/v1/danmu"

STATE_SESSION_FILE = "session.json"
STATE_DOMAINS_FILE = "domains.json"
STATE_SEARCH_HISTORY_FILE = "search_history.json"
STATE_LIBRARY_FILE = "library_state.json"
STATE_VERSION_PREFS_FILE = "version_prefs.json"

MAX_POSITION_MS = 604800000  # 7 days in milliseconds
SPEED_TEST_SIZES = (32, 64, 100)

DANMU_BUCKET_CAPACITY = 10
DANMU_BUCKET_REFILL_SEC = 6.0
DANMU_STARTUP_BUDGET = 3
