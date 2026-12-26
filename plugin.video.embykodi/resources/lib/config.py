# -*- coding: utf-8 -*-
"""Addon settings and filesystem path helpers for Emby-Ver.Kodi (feat.Lin)."""

import os
import tempfile
import urllib.parse
import uuid

from .constants import ADDON_ID, DEFAULT_MAX_BITRATE_BPS, DEFAULT_TIMEOUT
from .i18n import addon

try:
    import xbmcvfs
except ImportError:
    xbmcvfs = None


def normalize_server_url(raw):
    """Normalize an Emby server URL and strip any trailing /emby path segment."""
    url = (raw or "").strip()
    if not url:
        return ""
    if "://" not in url:
        url = "https://" + url
    parts = urllib.parse.urlsplit(url)
    scheme = (parts.scheme or "https").lower()
    netloc = parts.netloc
    path = (parts.path or "").rstrip("/")
    while path.lower().endswith("/emby"):
        path = path[:-5].rstrip("/")
    return urllib.parse.urlunsplit((scheme, netloc, path, "", ""))


def get_str(key, default=""):
    """Read a string setting."""
    val = addon().getSetting(key)
    if val is None or val == "":
        return default
    return str(val)


def get_int(key, default=0):
    """Read an integer setting with safe fallback."""
    raw = get_str(key, "")
    if raw == "":
        return int(default)
    try:
        return int(float(raw))
    except (TypeError, ValueError):
        return int(default)


def get_bool(key, default=False):
    """Read a boolean setting with safe fallback."""
    raw = get_str(key, "")
    if raw == "":
        return bool(default)
    low = raw.strip().lower()
    if low in ("true", "1", "yes", "on"):
        return True
    if low in ("false", "0", "no", "off"):
        return False
    return bool(default)


def set_str(key, value):
    """Persist a string setting."""
    addon().setSetting(key, "" if value is None else str(value))


def set_int(key, value):
    """Persist an integer setting."""
    addon().setSetting(key, str(int(value)))


def set_bool(key, value):
    """Persist a boolean setting."""
    addon().setSetting(key, "true" if bool(value) else "false")


def _ensure_dir(path):
    if path and not os.path.isdir(path):
        try:
            os.makedirs(path, exist_ok=True)
        except OSError:
            pass
    return path


def profile_dir():
    """Return the addon's writable profile data directory."""
    env_override = os.environ.get("EMBYKODI_PROFILE_DIR")
    if env_override:
        return _ensure_dir(env_override)

    raw_profile = addon().getAddonInfo("profile")
    if raw_profile and xbmcvfs is not None:
        translate = getattr(xbmcvfs, "translatePath", None)
        if translate is not None:
            resolved = translate(raw_profile)
            if resolved:
                return _ensure_dir(resolved)
    if raw_profile and os.path.isabs(raw_profile):
        return _ensure_dir(raw_profile)

    fallback = os.path.join(tempfile.gettempdir(), ADDON_ID)
    return _ensure_dir(fallback)


def cache_dir():
    """Return the addon's writable cache subdirectory."""
    return _ensure_dir(os.path.join(profile_dir(), "cache"))


def get_server_url():
    """Return the normalized Emby server URL from settings."""
    return normalize_server_url(get_str("server", ""))


def get_verify_ssl():
    """Return whether TLS certificates should be verified."""
    return get_bool("verify_ssl", True)


def ssl_url_suffix(verify_ssl=None):
    """Return Kodi pipe suffix for disabling TLS verification when configured."""
    verify = get_verify_ssl() if verify_ssl is None else bool(verify_ssl)
    return "" if verify else "|verifypeer=false"


def get_device_id():
    """Return a stable per-installation device ID, generating one on first use."""
    did = get_str("device_id", "").strip()
    if did:
        return did
    did = uuid.uuid4().hex
    set_str("device_id", did)
    return did


def get_page_size():
    """Return bounded page size for paginated library listings."""
    size = get_int("page_size", 50)
    return max(10, min(200, size))


def get_image_quality():
    """Return bounded JPEG/WebP image quality (40-100)."""
    quality = get_int("image_quality", 80)
    return max(40, min(100, quality))


def get_timeout():
    """Return HTTP request timeout in seconds."""
    timeout = get_int("timeout", DEFAULT_TIMEOUT)
    return max(3, min(120, timeout))


def get_max_bitrate_bps():
    """Return configured max streaming bitrate in bits per second."""
    mbps = get_int("max_bitrate_mbps", 0)
    if mbps <= 0:
        return DEFAULT_MAX_BITRATE_BPS
    return int(mbps) * 1000000


def get_enable_transcoding():
    """Return whether HLS transcoding fallback is enabled."""
    return get_bool("enable_transcoding", False)
