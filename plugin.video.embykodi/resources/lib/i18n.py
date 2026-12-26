# -*- coding: utf-8 -*-
"""Localization and sanitized logging helpers with headless test fallback."""

import re
import sys

from .constants import ADDON_ID

try:
    import xbmc
except ImportError:
    xbmc = None

try:
    import xbmcaddon
except ImportError:
    xbmcaddon = None


class _HeadlessAddon(object):
    """Minimal in-memory xbmcaddon.Addon stand-in for headless unit tests."""

    _settings = {}

    def __init__(self, addon_id=ADDON_ID):
        self._id = addon_id

    def getAddonInfo(self, key):
        if key == "id":
            return self._id
        if key == "name":
            return "Emby-Ver.Kodi (feat.Lin)"
        if key == "version":
            return "2.0.0"
        if key == "profile":
            return ""
        if key == "path":
            return ""
        return ""

    def getSetting(self, key):
        return str(self._settings.get(key, ""))

    def setSetting(self, key, value):
        self._settings[key] = str(value)

    def getLocalizedString(self, sid):
        return ""


_SENSITIVE_PATTERNS = (
    (re.compile(r"(api_key=)[^&\s|\"']+", re.IGNORECASE), r"\1***"),
    (re.compile(r"(X-Emby-Token\s*[:=]\s*)[^\s,;\"']+", re.IGNORECASE), r"\1***"),
    (re.compile(r'(Token\s*=\s*")[^"]+(")', re.IGNORECASE), r"\1***\2"),
    (re.compile(r"(token=)[^&\s|\"']+", re.IGNORECASE), r"\1***"),
    (re.compile(r'("Pw"\s*:\s*")[^"]*(")', re.IGNORECASE), r"\1***\2"),
    (re.compile(r'("Password"\s*:\s*")[^"]*(")', re.IGNORECASE), r"\1***\2"),
    (re.compile(r'("AccessToken"\s*:\s*")[^"]*(")', re.IGNORECASE), r"\1***\2"),
)


def sanitize_log_message(msg):
    """Mask tokens, API keys, and passwords before writing to logs."""
    text = str(msg)
    for pattern, repl in _SENSITIVE_PATTERNS:
        text = pattern.sub(repl, text)
    return text


def addon():
    """Return a fresh Addon handle (safe for reuselanguageinvoker=true)."""
    if xbmcaddon is not None:
        return xbmcaddon.Addon(ADDON_ID)
    return _HeadlessAddon(ADDON_ID)


def L(sid, *args):
    """Fetch a localized string by numeric ID and format optional arguments."""
    try:
        sid_int = int(sid)
    except (TypeError, ValueError):
        text = str(sid)
    else:
        text = addon().getLocalizedString(sid_int)
        if not text:
            text = str(sid_int)

    if args:
        try:
            if "%" in text and "{" not in text:
                return text % args
            return text.format(*args)
        except Exception:
            return text
    return text


def _resolve_log_level(level):
    if xbmc is None:
        return 1
    if level is None:
        return getattr(xbmc, "LOGINFO", 1)
    if isinstance(level, int):
        return level
    name = str(level).strip().lower()
    mapping = {
        "debug": getattr(xbmc, "LOGDEBUG", 0),
        "info": getattr(xbmc, "LOGINFO", 1),
        "warning": getattr(xbmc, "LOGWARNING", 2),
        "warn": getattr(xbmc, "LOGWARNING", 2),
        "error": getattr(xbmc, "LOGERROR", 3),
        "fatal": getattr(xbmc, "LOGFATAL", 4),
    }
    return mapping.get(name, getattr(xbmc, "LOGINFO", 1))


def log(msg, level=None):
    """Write a sanitized log entry to Kodi log (or stderr in headless mode)."""
    cleaned = sanitize_log_message(msg)
    line = "[{0}] {1}".format(ADDON_ID, cleaned)
    if xbmc is not None:
        xbmc.log(line, _resolve_log_level(level))
    else:
        if level in ("error", "warning", "warn"):
            sys.stderr.write(line + "\n")
