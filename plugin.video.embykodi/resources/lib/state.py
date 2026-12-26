# -*- coding: utf-8 -*-
"""Atomic JSON state persistence for multi-server profiles, search history, and sync queue."""

import hashlib
import json
import os
import time
import uuid

from . import config
from .i18n import log

_IO_RETRIES = 5
_IO_BACKOFF_BASE = 0.03

_SERVERS_FILE = "servers.json"
_SEARCH_HISTORY_FILE = "search_history.json"
_SYNC_QUEUE_FILE = "sync_queue.json"
_SERIES_VERSION_PREFS_FILE = "series_version_prefs.json"


def _state_path(filename):
    return os.path.join(config.profile_dir(), filename)


def load_json(path, default=None):
    """Read and parse a JSON file with Windows concurrency retry."""
    if default is None:
        default = {}
    if not path or not os.path.exists(path):
        return default

    last_err = None
    for attempt in range(_IO_RETRIES):
        try:
            with open(path, "r", encoding="utf-8") as handle:
                return json.load(handle)
        except FileNotFoundError:
            return default
        except (PermissionError, OSError) as exc:
            last_err = exc
            time.sleep(_IO_BACKOFF_BASE * (attempt + 1))
        except (ValueError, TypeError) as exc:
            log("Corrupt JSON in {0}: {1}".format(os.path.basename(path), exc), "warning")
            return default

    if last_err is not None:
        log("Failed to read {0}: {1}".format(os.path.basename(path), last_err), "warning")
    return default


def save_json(path, data):
    """Atomically write JSON via a same-directory .tmp file and os.replace."""
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)

    tmp_path = "{0}.{1}.{2}.tmp".format(path, os.getpid(), uuid.uuid4().hex[:8])
    try:
        with open(tmp_path, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass

        last_err = None
        for attempt in range(_IO_RETRIES):
            try:
                os.replace(tmp_path, path)
                return True
            except (PermissionError, OSError) as exc:
                last_err = exc
                time.sleep(_IO_BACKOFF_BASE * (attempt + 1))

        if last_err is not None:
            log("Failed to atomically save {0}: {1}".format(os.path.basename(path), last_err), "warning")
        return False
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _load_servers_doc():
    doc = load_json(_state_path(_SERVERS_FILE), default=None)
    if not isinstance(doc, dict):
        doc = {}
    servers = doc.get("servers")
    if not isinstance(servers, list):
        servers = []
    active_id = doc.get("active_id")
    return {
        "version": 1,
        "active_id": active_id if isinstance(active_id, str) else None,
        "servers": [s for s in servers if isinstance(s, dict)],
    }


def _save_servers_doc(doc):
    return save_json(_state_path(_SERVERS_FILE), doc)


def _derive_profile_id(profile):
    existing = (profile.get("id") or "").strip()
    if existing:
        return existing
    server_id = (profile.get("server_id") or "").strip()
    user_id = (profile.get("user_id") or "").strip()
    if server_id and user_id:
        return "{0}::{1}".format(server_id, user_id)
    url = config.normalize_server_url(profile.get("url") or profile.get("server") or "")
    username = (profile.get("username") or "").strip().lower()
    raw = "{0}\0{1}".format(url, username)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def list_servers():
    """Return all configured server profiles."""
    return list(_load_servers_doc()["servers"])


def get_active_server():
    """Return the active server profile dict, or None if unconfigured."""
    doc = _load_servers_doc()
    servers = doc["servers"]
    if not servers:
        return None
    active_id = doc.get("active_id")
    if active_id:
        for srv in servers:
            if srv.get("id") == active_id or srv.get("server_id") == active_id:
                return dict(srv)
    return dict(servers[0])


def save_server(server_profile, make_active=True):
    """Create or update a server profile in servers.json and return it."""
    if not isinstance(server_profile, dict):
        raise ValueError("server_profile must be a dict")

    doc = _load_servers_doc()
    entry = dict(server_profile)

    raw_url = entry.get("url") or entry.get("server") or ""
    normalized_url = config.normalize_server_url(raw_url)
    entry["url"] = normalized_url
    entry["server"] = normalized_url

    if "verify_ssl" not in entry:
        entry["verify_ssl"] = config.get_verify_ssl()
    else:
        entry["verify_ssl"] = bool(entry["verify_ssl"])

    profile_id = _derive_profile_id(entry)
    entry["id"] = profile_id
    entry["updated_at"] = int(time.time())

    # Never persist plaintext password in servers.json
    entry.pop("password", None)
    entry.pop("pw", None)

    updated = False
    new_servers = []
    for existing in doc["servers"]:
        if existing.get("id") == profile_id:
            merged = dict(existing)
            merged.update(entry)
            merged.pop("password", None)
            merged.pop("pw", None)
            new_servers.append(merged)
            entry = merged
            updated = True
        else:
            new_servers.append(existing)

    if not updated:
        new_servers.append(entry)

    doc["servers"] = new_servers
    if make_active or not doc.get("active_id"):
        doc["active_id"] = profile_id

    _save_servers_doc(doc)
    return dict(entry)


def set_active_server(profile_id):
    """Switch the active server profile by its id (or server_id)."""
    doc = _load_servers_doc()
    for srv in doc["servers"]:
        if srv.get("id") == profile_id or srv.get("server_id") == profile_id:
            doc["active_id"] = srv.get("id")
            _save_servers_doc(doc)
            return dict(srv)
    return None


def delete_server(profile_id):
    """Remove a server profile by id (or server_id). Returns True if removed."""
    doc = _load_servers_doc()
    remaining = []
    removed = False
    for srv in doc["servers"]:
        if not removed and (srv.get("id") == profile_id or srv.get("server_id") == profile_id):
            removed = True
            continue
        remaining.append(srv)

    if not removed:
        return False

    doc["servers"] = remaining
    if doc.get("active_id") == profile_id or not any(
        s.get("id") == doc.get("active_id") for s in remaining
    ):
        doc["active_id"] = remaining[0].get("id") if remaining else None

    _save_servers_doc(doc)
    return True


def clear_active_token():
    """Clear the access token on the active server profile."""
    doc = _load_servers_doc()
    active_id = doc.get("active_id")
    changed = False
    for srv in doc["servers"]:
        if srv.get("id") == active_id or (not active_id and doc["servers"][0] is srv):
            if srv.get("token"):
                srv["token"] = ""
                srv["updated_at"] = int(time.time())
                changed = True
            break
    if changed:
        _save_servers_doc(doc)
    return changed


def _resolve_bucket_id(profile_id=None):
    if profile_id:
        return str(profile_id)
    active = get_active_server()
    if active and active.get("id"):
        return str(active["id"])
    return "_default"


def get_search_history(profile_id=None, limit=20):
    """Return recent search terms scoped to the active server profile."""
    bucket = _resolve_bucket_id(profile_id)
    doc = load_json(_state_path(_SEARCH_HISTORY_FILE), default={})
    if not isinstance(doc, dict):
        return []
    items = doc.get(bucket, [])
    if not isinstance(items, list):
        return []
    cleaned = [str(x) for x in items if isinstance(x, str) and x.strip()]
    if limit is not None and limit > 0:
        return cleaned[: int(limit)]
    return cleaned


def add_search_history(term, profile_id=None, max_items=30):
    """Prepend a search term to the active profile's history (deduplicated)."""
    cleaned = (term or "").strip()
    if not cleaned:
        return get_search_history(profile_id=profile_id, limit=max_items)

    bucket = _resolve_bucket_id(profile_id)
    path = _state_path(_SEARCH_HISTORY_FILE)
    doc = load_json(path, default={})
    if not isinstance(doc, dict):
        doc = {}

    existing = doc.get(bucket, [])
    if not isinstance(existing, list):
        existing = []

    low = cleaned.lower()
    deduped = [cleaned] + [
        str(x) for x in existing if isinstance(x, str) and x.strip() and x.strip().lower() != low
    ]
    doc[bucket] = deduped[: max(1, int(max_items))]
    save_json(path, doc)
    return list(doc[bucket])


def clear_search_history(profile_id=None):
    """Clear search history for the active (or specified) server profile."""
    bucket = _resolve_bucket_id(profile_id)
    path = _state_path(_SEARCH_HISTORY_FILE)
    doc = load_json(path, default={})
    if not isinstance(doc, dict):
        return True
    if bucket in doc:
        doc.pop(bucket, None)
        return save_json(path, doc)
    return True


def get_sync_queue():
    """Return pending playback sync events queued for offline/retry delivery."""
    data = load_json(_state_path(_SYNC_QUEUE_FILE), default=[])
    if not isinstance(data, list):
        return []
    return [ev for ev in data if isinstance(ev, dict)]


def save_sync_queue(events):
    """Atomically overwrite the playback sync queue."""
    if not isinstance(events, list):
        raise ValueError("events must be a list")
    cleaned = [ev for ev in events if isinstance(ev, dict)]
    return save_json(_state_path(_SYNC_QUEUE_FILE), cleaned)


def enqueue_sync_event(event, max_events=200):
    """Append a playback sync event to the persistent queue."""
    if not isinstance(event, dict):
        raise ValueError("event must be a dict")
    queue = get_sync_queue()
    item = dict(event)
    item.setdefault("queued_at", int(time.time()))
    queue.append(item)
    if len(queue) > max_events:
        queue = queue[-int(max_events):]
    save_sync_queue(queue)
    return queue


def save_series_pref_resolution(series_id, res_tier, profile_id=None):
    """Persist preferred resolution tier for a TV series (plus '_last' global fallback)."""
    try:
        tier = int(res_tier or 0)
    except (TypeError, ValueError):
        return False
    if tier <= 0:
        return False

    bucket = _resolve_bucket_id(profile_id)
    path = _state_path(_SERIES_VERSION_PREFS_FILE)
    doc = load_json(path, default={})
    if not isinstance(doc, dict):
        doc = {}

    prefs = doc.get(bucket)
    if not isinstance(prefs, dict):
        prefs = {}
    sid = str(series_id or "").strip()
    if sid:
        prefs[sid] = tier
    prefs["_last"] = tier
    doc[bucket] = prefs
    return save_json(path, doc)


def get_series_pref_resolution(series_id, profile_id=None):
    """Return remembered preferred resolution tier for a series (or '_last' fallback, or 0)."""
    bucket = _resolve_bucket_id(profile_id)
    doc = load_json(_state_path(_SERIES_VERSION_PREFS_FILE), default={})
    if not isinstance(doc, dict):
        return 0
    prefs = doc.get(bucket)
    if not isinstance(prefs, dict):
        return 0

    sid = str(series_id or "").strip()
    if sid and sid in prefs:
        try:
            val = int(prefs[sid])
            if val > 0:
                return val
        except (TypeError, ValueError):
            pass

    if "_last" in prefs:
        try:
            val = int(prefs["_last"])
            if val > 0:
                return val
        except (TypeError, ValueError):
            pass
    return 0
