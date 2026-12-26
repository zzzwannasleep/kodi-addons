# -*- coding: utf-8 -*-
"""Localization, addon access, and sanitized logging helpers."""
import re

from resources.lib.constants import ADDON_ID

try:
    import xbmc
except ImportError:  # pragma: no cover - headless test fallback
    xbmc = None

try:
    import xbmcaddon
except ImportError:  # pragma: no cover - headless test fallback
    xbmcaddon = None


class _DummyAddon(object):
    """Headless fallback when running unit tests outside Kodi."""

    def __init__(self, addon_id=ADDON_ID):
        self._id = addon_id
        self._settings = {}

    def getAddonInfo(self, key):
        if key == "id":
            return self._id
        if key == "version":
            return "1.0.0"
        return ""

    def getLocalizedString(self, sid):
        return ""

    def getSetting(self, key):
        return str(self._settings.get(key, ""))

    def getSettingInt(self, key):
        return int(self._settings.get(key, 0))

    def getSettingBool(self, key):
        val = self._settings.get(key, False)
        if isinstance(val, bool):
            return val
        return str(val).lower() in ("true", "1", "yes")

    def setSetting(self, key, val):
        self._settings[key] = str(val)

    def setSettingInt(self, key, val):
        self._settings[key] = int(val)

    def setSettingBool(self, key, val):
        self._settings[key] = bool(val)


_DUMMY_SINGLETON = _DummyAddon(ADDON_ID)

_REDACT_PATTERNS = (
    (re.compile(r"(/api/v1/danmu/)([^/\s?&#]+)"), r"\1<REDACTED>"),
    (re.compile(r"(Authorization\s*[:=]\s*)([^\s&|,;\"']+)", re.IGNORECASE), r"\1<REDACTED>"),
    (re.compile(r"([?&](?:token|api_key)=)([^&\s|]+)", re.IGNORECASE), r"\1<REDACTED>"),
    (re.compile(r'("(?:token|password|code|report_token)"\s*:\s*")([^"]*)(")', re.IGNORECASE),
     r"\1<REDACTED>\3"),
)


def sanitize_log(msg):
    """Strip tokens, passwords, login codes, and danmu path tokens from log text."""
    text = msg if isinstance(msg, str) else str(msg)
    for pattern, repl in _REDACT_PATTERNS:
        text = pattern.sub(repl, text)
    return text


def addon():
    """Return a fresh Addon instance (never cached for reuselanguageinvoker safety)."""
    if xbmcaddon is not None:
        return xbmcaddon.Addon(ADDON_ID)
    return _DUMMY_SINGLETON


def L(sid, *args):
    """Resolve a Kodi localized string ID with optional printf-style formatting."""
    text = ""
    try:
        text = addon().getLocalizedString(int(sid))
    except Exception:
        text = ""
    if not text:
        text = str(sid)
    if args:
        try:
            return text % args
        except (TypeError, ValueError):
            return text
    return text


def log(msg, level=None):
    """Write a sanitized log entry to Kodi log."""
    safe_msg = "[%s] %s" % (ADDON_ID, sanitize_log(msg))
    if xbmc is not None:
        if level is None:
            level = getattr(xbmc, "LOGINFO", 1)
        xbmc.log(safe_msg, level)
