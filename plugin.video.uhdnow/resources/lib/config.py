# -*- coding: utf-8 -*-
"""Addon settings, directory paths, and domain/mode configuration helpers."""
import os
import tempfile

from resources.lib import i18n
from resources.lib.constants import (
    ADDON_ID,
    DEFAULT_ACCESS_DOMAIN,
    DEFAULT_TIMEOUT,
    MODES,
    STATE_DOMAINS_FILE,
    STATE_LIBRARY_FILE,
)

try:
    import xbmcvfs
except ImportError:  # pragma: no cover - headless test fallback
    xbmcvfs = None


def get_str(key, default=""):
    """Read a string setting safely."""
    try:
        val = i18n.addon().getSetting(key)
    except Exception:
        return default
    if val is None or val == "":
        return default
    return str(val)


def get_int(key, default=0):
    """Read an integer setting safely."""
    a = i18n.addon()
    try:
        return int(a.getSettingInt(key))
    except Exception:
        pass
    try:
        raw = a.getSetting(key)
        if raw is not None and str(raw).strip() != "":
            return int(str(raw).strip())
    except Exception:
        pass
    return int(default)


def get_bool(key, default=False):
    """Read a boolean setting safely."""
    a = i18n.addon()
    try:
        raw = a.getSetting(key)
        if raw is None or str(raw).strip() == "":
            return bool(default)
    except Exception:
        pass
    try:
        return bool(a.getSettingBool(key))
    except Exception:
        pass
    try:
        raw = str(a.getSetting(key)).strip().lower()
        if raw in ("true", "1", "yes"):
            return True
        if raw in ("false", "0", "no"):
            return False
    except Exception:
        pass
    return bool(default)


def set_str(key, val):
    """Write a string setting."""
    i18n.addon().setSetting(key, "" if val is None else str(val))


def set_int(key, val):
    """Write an integer setting."""
    a = i18n.addon()
    try:
        a.setSettingInt(key, int(val))
    except Exception:
        a.setSetting(key, str(int(val)))


def set_bool(key, val):
    """Write a boolean setting."""
    a = i18n.addon()
    try:
        a.setSettingBool(key, bool(val))
    except Exception:
        a.setSetting(key, "true" if val else "false")


def profile_dir():
    """Return and ensure the addon's writable profile directory."""
    path = ""
    if xbmcvfs is not None:
        special = "special://profile/addon_data/%s/" % ADDON_ID
        translate = getattr(xbmcvfs, "translatePath", None)
        if callable(translate):
            path = translate(special)
    if not path:
        path = os.path.join(tempfile.gettempdir(), ADDON_ID)
    path = os.path.normpath(path)
    os.makedirs(path, exist_ok=True)
    return path


def cache_dir():
    """Return and ensure the addon's writable cache directory."""
    path = os.path.join(profile_dir(), "cache")
    os.makedirs(path, exist_ok=True)
    return path


def normalize_base_url(url):
    """Normalize a base URL: ensure scheme and strip trailing slash."""
    text = (url or "").strip()
    if not text:
        return ""
    if "://" not in text:
        text = "https://" + text
    return text.rstrip("/")


def get_bootstrap_domain():
    """Return the user-configured initial API base URL (defaults to official gateway)."""
    raw = get_str("api_base", "")
    if not raw:
        raw = get_str("access_domain", "")
    if not raw:
        raw = DEFAULT_ACCESS_DOMAIN
    return normalize_base_url(raw)


def get_access_domain():
    """Return the active access domain (selected line or configured bootstrap)."""
    from resources.lib import state

    cache = state.load_json(STATE_DOMAINS_FILE, {})
    if isinstance(cache, dict):
        selected = normalize_base_url(cache.get("access_domain", ""))
        if selected:
            return selected
    return get_bootstrap_domain()


def get_delivery_domain_id():
    """Return the active playback domain ULID."""
    from resources.lib import state

    cache = state.load_json(STATE_DOMAINS_FILE, {})
    if isinstance(cache, dict):
        dom_id = str(cache.get("selected_domain_id") or "").strip()
        if dom_id:
            return dom_id
    return get_str("domain_id", "").strip()


def get_mode():
    """Return the active library hall mode ('normal' or 'anime')."""
    from resources.lib import state

    lib_state = state.load_json(STATE_LIBRARY_FILE, {})
    if isinstance(lib_state, dict):
        saved = str(lib_state.get("mode") or "").strip().lower()
        if saved in MODES:
            return saved
    setting_mode = get_int("library_mode", 0)
    if setting_mode == 2:
        return "anime"
    return "normal"


def set_mode(mode):
    """Persist the active library hall mode ('normal' or 'anime')."""
    from resources.lib import state

    norm = str(mode or "").strip().lower()
    if norm not in MODES:
        raise ValueError("Invalid mode: %r (expected one of %r)" % (mode, MODES))
    lib_state = state.load_json(STATE_LIBRARY_FILE, {})
    if not isinstance(lib_state, dict):
        lib_state = {}
    lib_state["mode"] = norm
    state.save_json(STATE_LIBRARY_FILE, lib_state)
    return norm


def verify_ssl():
    """Return whether HTTPS certificate verification is enabled."""
    return get_bool("verify_ssl", True)


def ssl_url_suffix():
    """Return Kodi pipe option suffix for SSL verification."""
    return "" if verify_ssl() else "|verifypeer=false"


def get_timeout():
    """Return configured HTTP timeout in seconds."""
    val = get_int("timeout", DEFAULT_TIMEOUT)
    return val if val >= 5 else DEFAULT_TIMEOUT
