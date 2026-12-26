# -*- coding: utf-8 -*-
"""Atomic JSON state persistence in Kodi profile directory."""
import copy
import json
import os
import tempfile
import time

from resources.lib import config, i18n
from resources.lib.constants import (
    STATE_DOMAINS_FILE,
    STATE_SEARCH_HISTORY_FILE,
    STATE_SESSION_FILE,
    STATE_VERSION_PREFS_FILE,
    SYNC_QUEUE_FILE,
)

_WRITE_RETRY_DELAYS = (0.02, 0.04, 0.08, 0.12)
_READ_RETRY_DELAYS = (0.015, 0.03)
_MAX_QUEUE_ITEMS = 200


def _state_path(name):
    return os.path.join(config.profile_dir(), name)


def _clone_default(default):
    if default is None:
        return {}
    return copy.deepcopy(default)


def load_json(name, default=None):
    """Safely read a JSON file from profile_dir() with Windows retry."""
    path = _state_path(name)
    if not os.path.exists(path):
        return _clone_default(default)

    last_err = None
    attempts = len(_READ_RETRY_DELAYS) + 1
    for idx in range(attempts):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if default is not None and not isinstance(data, type(default)):
                return _clone_default(default)
            return data
        except (PermissionError, OSError) as exc:
            last_err = exc
            if idx < len(_READ_RETRY_DELAYS):
                time.sleep(_READ_RETRY_DELAYS[idx])
        except (ValueError, TypeError) as exc:
            i18n.log("Corrupt state file %s: %s" % (name, exc))
            return _clone_default(default)

    if last_err is not None:
        i18n.log("Failed reading state file %s: %s" % (name, last_err))
    return _clone_default(default)


def save_json(name, data):
    """Atomically write JSON to profile_dir() using temp file + os.replace."""
    target = _state_path(name)
    parent = os.path.dirname(target)
    os.makedirs(parent, exist_ok=True)

    tmp_path = None
    try:
        fd, tmp_path = tempfile.mkstemp(
            prefix=".tmp-", suffix=".json", dir=parent
        )
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass

        attempts = len(_WRITE_RETRY_DELAYS) + 1
        for idx in range(attempts):
            try:
                os.replace(tmp_path, target)
                tmp_path = None
                return
            except (PermissionError, OSError):
                if idx < len(_WRITE_RETRY_DELAYS):
                    time.sleep(_WRITE_RETRY_DELAYS[idx])
                else:
                    raise
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def get_token():
    """Return the persisted raw Stream auth token, or empty string."""
    session = load_json(STATE_SESSION_FILE, {})
    return str(session.get("token") or "")


def set_token(token, user_info=None, expires_at=None, auth_mode=None,
              bootstrap_url=None):
    """Persist the raw Stream auth token and optional metadata."""
    session = load_json(STATE_SESSION_FILE, {})
    session["schema_version"] = 1
    session["token"] = str(token or "")
    if user_info is not None:
        session["user_info"] = dict(user_info)
    if expires_at is not None:
        session["expires_at"] = str(expires_at)
    if auth_mode is not None:
        session["auth_mode"] = str(auth_mode)
    if bootstrap_url is not None:
        session["bootstrap_url"] = str(bootstrap_url)
    session["updated_at"] = int(time.time())
    save_json(STATE_SESSION_FILE, session)


def clear_token():
    """Remove the persisted auth token while preserving non-secret metadata."""
    session = load_json(STATE_SESSION_FILE, {})
    session["token"] = ""
    session.pop("expires_at", None)
    session["updated_at"] = int(time.time())
    save_json(STATE_SESSION_FILE, session)


def get_user_info():
    """Return cached user/account info dict."""
    session = load_json(STATE_SESSION_FILE, {})
    info = session.get("user_info")
    return dict(info) if isinstance(info, dict) else {}


def get_session_meta():
    """Return full session metadata dict (without exposing token in logs)."""
    return load_json(STATE_SESSION_FILE, {})


def get_search_history():
    """Return persisted list of recent search queries."""
    items = load_json(STATE_SEARCH_HISTORY_FILE, [])
    return items if isinstance(items, list) else []


def add_search_history(q, max_items=30):
    """Prepend a search query (string or dict) to search history with dedup."""
    if isinstance(q, dict):
        query_str = str(q.get("query") or "").strip()
        if not query_str:
            return get_search_history()
        entry = dict(q)
        entry["query"] = query_str
        key = (
            entry.get("kind", "keyword"),
            query_str.lower(),
            entry.get("mode", ""),
            entry.get("type", ""),
        )
    else:
        query_str = str(q or "").strip()
        if not query_str:
            return get_search_history()
        entry = query_str
        key = query_str.lower()

    history = get_search_history()
    filtered = []
    for item in history:
        if isinstance(item, dict) and isinstance(entry, dict):
            item_key = (
                item.get("kind", "keyword"),
                str(item.get("query") or "").strip().lower(),
                item.get("mode", ""),
                item.get("type", ""),
            )
            if item_key == key:
                continue
        elif isinstance(item, str) and isinstance(entry, str):
            if item.strip().lower() == key:
                continue
        filtered.append(item)

    filtered.insert(0, entry)
    trimmed = filtered[:max_items]
    save_json(STATE_SEARCH_HISTORY_FILE, trimmed)
    return trimmed


def clear_search_history():
    """Clear all persisted search history."""
    save_json(STATE_SEARCH_HISTORY_FILE, [])


def get_playback_queue():
    """Return pending playback sync events from sync_queue.json."""
    items = load_json(SYNC_QUEUE_FILE, [])
    return items if isinstance(items, list) else []


def enqueue_playback_event(evt):
    """Append a playback sync event to the persistent queue."""
    if not isinstance(evt, dict):
        raise TypeError("Playback event must be a dict")
    queue = get_playback_queue()
    item = dict(evt)
    item.setdefault("queued_at", int(time.time()))
    queue.append(item)
    if len(queue) > _MAX_QUEUE_ITEMS:
        queue = queue[-_MAX_QUEUE_ITEMS:]
    save_json(SYNC_QUEUE_FILE, queue)
    return queue


def save_playback_queue(items):
    """Replace the persistent playback sync queue."""
    save_json(SYNC_QUEUE_FILE, list(items or []))


def get_domain_cache():
    """Return persisted access/delivery domain cache dict."""
    data = load_json(STATE_DOMAINS_FILE, {})
    return data if isinstance(data, dict) else {}


def save_domain_cache(data):
    """Persist access/delivery domain cache dict."""
    save_json(STATE_DOMAINS_FILE, dict(data or {}))


_MAX_SERIES_PREFS = 200


def get_series_pref_resolution(series_id=""):
    """Return remembered resolution tier (int) for series_id, or global fallback (0 if none)."""
    data = load_json(STATE_VERSION_PREFS_FILE, {})
    if not isinstance(data, dict):
        return 0
    series_map = data.get("series")
    sid = str(series_id or "").strip()
    if sid and isinstance(series_map, dict):
        entry = series_map.get(sid)
        if isinstance(entry, dict):
            val = int(entry.get("resolution") or 0)
            if val > 0:
                return val
        elif isinstance(entry, int) and entry > 0:
            return entry
    return int(data.get("last_resolution") or 0)


def save_series_pref_resolution(series_id, res_tier):
    """Persist preferred resolution tier for a series and as global fallback."""
    try:
        tier = int(res_tier or 0)
    except (TypeError, ValueError):
        return
    if tier <= 0:
        return
    data = load_json(STATE_VERSION_PREFS_FILE, {})
    if not isinstance(data, dict):
        data = {}
    series_map = data.get("series")
    if not isinstance(series_map, dict):
        series_map = {}
    now = int(time.time())
    sid = str(series_id or "").strip()
    if sid:
        series_map[sid] = {"resolution": tier, "ts": now}
        if len(series_map) > _MAX_SERIES_PREFS:
            ordered = sorted(
                series_map.items(),
                key=lambda kv: int(kv[1].get("ts", 0)) if isinstance(kv[1], dict) else 0,
                reverse=True,
            )[:_MAX_SERIES_PREFS]
            series_map = dict(ordered)
    data["series"] = series_map
    data["last_resolution"] = tier
    data["updated_at"] = now
    save_json(STATE_VERSION_PREFS_FILE, data)
