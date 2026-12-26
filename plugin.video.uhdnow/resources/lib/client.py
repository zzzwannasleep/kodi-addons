# -*- coding: utf-8 -*-
"""Pure-stdlib HTTP client and native Stream API wrapper for plugin.video.uhdnow."""
import gzip
import json
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

from resources.lib import config, i18n, state
from resources.lib.constants import (
    API_PREFIX,
    DEFAULT_TIMEOUT,
    MAX_POSITION_MS,
    USER_AGENT,
)
from resources.lib.errors import (
    AuthError,
    BadRequestError,
    ConflictError,
    DomainError,
    ForbiddenError,
    NetworkError,
    NotFoundError,
    RateLimitError,
    UhdError,
)

_RETRYABLE_STATUSES = (502, 503, 504)
_RETRY_BACKOFFS = (0.5, 1.0)
_SENSITIVE_HEADERS = ("authorization", "cookie", "proxy-authorization")


def _origin_tuple(url):
    parsed = urllib.parse.urlsplit(url)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port
    if port is None:
        port = 443 if scheme == "https" else (80 if scheme == "http" else None)
    return (scheme, host, port)


class SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Redirect handler that strips sensitive headers on cross-origin hops."""

    max_redirections = 5

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed_new = urllib.parse.urlsplit(newurl)
        if (parsed_new.scheme or "").lower() not in ("http", "https"):
            raise urllib.error.HTTPError(
                newurl, code, "Blocked redirect to disallowed scheme", headers, fp
            )

        new_req = urllib.request.HTTPRedirectHandler.redirect_request(
            self, req, fp, code, msg, headers, newurl
        )
        if new_req is None:
            return None

        if _origin_tuple(req.full_url) != _origin_tuple(new_req.full_url):
            for hdr_dict in (new_req.headers, new_req.unredirected_hdrs):
                to_del = [
                    k for k in list(hdr_dict.keys())
                    if k.lower() in _SENSITIVE_HEADERS
                ]
                for k in to_del:
                    del hdr_dict[k]
        return new_req


def build_ssl_context(verify=True):
    """Create an SSLContext matching the verify_ssl preference."""
    if verify:
        return ssl.create_default_context()
    return ssl._create_unverified_context()


def build_opener(verify=True):
    """Create a urllib opener with SafeRedirectHandler and SSL context."""
    ctx = build_ssl_context(verify=verify)
    return urllib.request.build_opener(
        SafeRedirectHandler(),
        urllib.request.HTTPSHandler(context=ctx),
    )


def _quote_seg(val):
    return urllib.parse.quote(str(val), safe="")


def _clean_params(params):
    if not params:
        return []
    items = []
    for k, v in params.items():
        if v is None or v == "":
            continue
        if isinstance(v, bool):
            items.append((k, "true" if v else "false"))
        else:
            items.append((k, str(v)))
    return items


def _read_body_bytes(resp):
    raw = resp.read()
    if not raw:
        return b""
    encoding = ""
    try:
        encoding = (resp.headers.get("Content-Encoding") or "").lower()
    except Exception:
        encoding = ""
    if "gzip" in encoding or (len(raw) >= 2 and raw[:2] == b"\x1f\x8b"):
        try:
            return gzip.decompress(raw)
        except Exception:
            return raw
    return raw


def _parse_json_safe(raw_bytes):
    if not raw_bytes:
        return None
    try:
        return json.loads(raw_bytes.decode("utf-8", errors="replace"))
    except (ValueError, TypeError):
        return None


def _parse_retry_after(headers):
    if not headers:
        return None
    val = headers.get("Retry-After")
    if not val:
        return None
    try:
        return float(val)
    except (ValueError, TypeError):
        return None


class UhdClient(object):
    """HTTP client for UHD native streaming APIs (/api/v1/stream/*)."""

    def __init__(self, access_domain=None, token=None, verify_ssl=None,
                 timeout=None, user_agent=None):
        self._access_domain = (
            config.normalize_base_url(access_domain)
            if access_domain is not None
            else None
        )
        self._token = token
        self._verify_ssl = verify_ssl
        self._timeout = timeout
        self.user_agent = user_agent or USER_AGENT

    @property
    def access_domain(self):
        if self._access_domain is not None:
            return self._access_domain
        return config.get_access_domain()

    @access_domain.setter
    def access_domain(self, value):
        self._access_domain = config.normalize_base_url(value)

    @property
    def token(self):
        if self._token is not None:
            return self._token
        return state.get_token()

    @token.setter
    def token(self, value):
        self._token = "" if value is None else str(value)

    @property
    def verify_ssl(self):
        if self._verify_ssl is not None:
            return bool(self._verify_ssl)
        return config.verify_ssl()

    @property
    def timeout(self):
        if self._timeout is not None:
            return int(self._timeout)
        return config.get_timeout() or DEFAULT_TIMEOUT

    def _build_url(self, path, params=None, base_url=None):
        if path.startswith("http://") or path.startswith("https://"):
            url = path
        else:
            base = (
                config.normalize_base_url(base_url)
                if base_url is not None
                else self.access_domain
            )
            if not base:
                raise DomainError("Access domain is not configured")
            rel = path if path.startswith("/") else "/" + path
            url = base + rel

        cleaned = _clean_params(params)
        if cleaned:
            sep = "&" if "?" in url else "?"
            url = url + sep + urllib.parse.urlencode(cleaned)
        return url

    def open_raw(self, method, url, headers=None, body=None, timeout=None):
        """Open a raw HTTP response using SafeRedirectHandler and SSL config."""
        req_headers = {
            "User-Agent": self.user_agent,
        }
        if headers:
            req_headers.update(headers)

        data = None
        if body is not None:
            if isinstance(body, (bytes, bytearray)):
                data = bytes(body)
            elif isinstance(body, str):
                data = body.encode("utf-8")
            else:
                data = json.dumps(body, ensure_ascii=False).encode("utf-8")
                req_headers.setdefault(
                    "Content-Type", "application/json; charset=utf-8"
                )

        req = urllib.request.Request(
            url, data=data, headers=req_headers, method=method.upper()
        )
        opener = build_opener(verify=self.verify_ssl)
        return opener.open(req, timeout=timeout or self.timeout)

    def _raise_http_error(self, status, payload, headers, auth_used):
        msg = ""
        error_code = None
        if isinstance(payload, dict):
            msg = str(payload.get("msg") or payload.get("message") or "")
            error_code = payload.get("error_code") or payload.get("code")
        if not msg:
            msg = "HTTP %s" % status

        if status == 401:
            # Redline: only HTTP 401 invalidates the cached auth token.
            if auth_used:
                self._token = ""
                state.clear_token()
            raise AuthError(
                msg, status_code=401, error_code=error_code, payload=payload
            )
        if status == 403:
            # Redline: NEVER clear token on 403!
            raise ForbiddenError(
                msg, status_code=403, error_code=error_code, payload=payload
            )
        if status == 404:
            raise NotFoundError(
                msg, status_code=404, error_code=error_code, payload=payload
            )
        if status == 409:
            raise ConflictError(
                msg, status_code=409, error_code=error_code, payload=payload
            )
        if status == 429:
            raise RateLimitError(
                msg,
                status_code=429,
                error_code=error_code,
                payload=payload,
                retry_after=_parse_retry_after(headers),
            )
        if status == 400:
            raise BadRequestError(
                msg, status_code=400, error_code=error_code, payload=payload
            )
        if status >= 500:
            raise NetworkError(
                msg, status_code=status, error_code=error_code, payload=payload
            )
        raise UhdError(
            msg, status_code=status, error_code=error_code, payload=payload
        )

    def request(self, method, path, params=None, body=None, auth=True,
                retry=True, base_url=None, unwrap=True, headers=None,
                timeout=None):
        """Send an HTTP request to the UHD native Stream API."""
        verb = method.upper()
        url = self._build_url(path, params=params, base_url=base_url)

        req_headers = {
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
            "User-Agent": self.user_agent,
        }
        if headers:
            req_headers.update(headers)

        if auth:
            tok = self.token
            if not tok:
                raise AuthError("Authentication token is missing", status_code=401)
            # Redline: raw token only, NO 'Bearer ' prefix.
            req_headers["Authorization"] = tok

        # Redline: only idempotent GET requests may auto-retry.
        can_retry = bool(retry) and verb == "GET"
        max_attempts = (len(_RETRY_BACKOFFS) + 1) if can_retry else 1

        last_err = None
        for attempt in range(max_attempts):
            try:
                resp = self.open_raw(
                    verb, url, headers=req_headers, body=body, timeout=timeout
                )
                try:
                    status = getattr(resp, "status", None) or resp.getcode() or 200
                    raw_bytes = _read_body_bytes(resp)
                    resp_headers = resp.headers
                finally:
                    resp.close()

                parsed = _parse_json_safe(raw_bytes)
                if status >= 400:
                    self._raise_http_error(status, parsed, resp_headers, auth)

                if not unwrap:
                    return parsed if parsed is not None else raw_bytes

                if isinstance(parsed, dict) and "ok" in parsed:
                    if not parsed.get("ok"):
                        msg = str(parsed.get("msg") or "API request failed")
                        err_code = parsed.get("error_code")
                        raise UhdError(
                            msg,
                            status_code=status,
                            error_code=err_code,
                            payload=parsed,
                        )
                    return parsed.get("data")
                return parsed

            except urllib.error.HTTPError as exc:
                status = exc.code
                raw_err = b""
                try:
                    raw_err = _read_body_bytes(exc)
                except Exception:
                    pass
                err_headers = exc.headers
                try:
                    exc.close()
                except Exception:
                    pass

                if can_retry and status in _RETRYABLE_STATUSES and attempt < max_attempts - 1:
                    time.sleep(_RETRY_BACKOFFS[attempt])
                    continue

                payload = _parse_json_safe(raw_err)
                self._raise_http_error(status, payload, err_headers, auth)

            except (urllib.error.URLError, socket.timeout, TimeoutError,
                    ConnectionError, OSError) as exc:
                last_err = exc
                if can_retry and attempt < max_attempts - 1:
                    time.sleep(_RETRY_BACKOFFS[attempt])
                    continue
                raise NetworkError("Network error: %s" % exc)

        raise NetworkError("Network error: %s" % last_err)

    def get(self, path, params=None, auth=True, retry=True, **kwargs):
        return self.request(
            "GET", path, params=params, auth=auth, retry=retry, **kwargs
        )

    def post(self, path, body=None, params=None, auth=True, retry=False, **kwargs):
        return self.request(
            "POST", path, params=params, body=body, auth=auth, retry=retry, **kwargs
        )

    def put(self, path, body=None, params=None, auth=True, retry=False, **kwargs):
        return self.request(
            "PUT", path, params=params, body=body, auth=auth, retry=retry, **kwargs
        )

    def delete(self, path, params=None, auth=True, retry=False, **kwargs):
        return self.request(
            "DELETE", path, params=params, auth=auth, retry=retry, **kwargs
        )

    # ------------------------------------------------------------------
    # URL builders (strict dual-domain separation)
    # ------------------------------------------------------------------

    def image_url(self, path):
        """Build an unauthenticated Access Domain image URL (no Emby params)."""
        if not path:
            return ""
        text = str(path).strip()
        if not text:
            return ""
        if text.startswith("http://") or text.startswith("https://"):
            url = text
        else:
            base = self.access_domain
            if not base:
                return ""
            url = urllib.parse.urljoin(base + "/", text.lstrip("/"))
        if not self.verify_ssl:
            url += "|verifypeer=false"
        return url

    def delivery_url(self, url_or_path, delivery_host=None,
                     include_auth_header=True):
        """Build a Delivery Domain playback/subtitle URL with Kodi pipe headers."""
        if not url_or_path:
            return ""
        text = str(url_or_path).strip()
        if text.startswith("http://") or text.startswith("https://"):
            raw_url = text
        else:
            host = config.normalize_base_url(delivery_host or "")
            if not host:
                raise DomainError("Delivery host is required for relative media URL")
            raw_url = urllib.parse.urljoin(host + "/", text.lstrip("/"))

        pipe_opts = []
        if include_auth_header and self.token:
            pipe_opts.append(
                "Authorization=%s" % urllib.parse.quote(self.token, safe="")
            )
            pipe_opts.append(
                "User-Agent=%s" % urllib.parse.quote(self.user_agent, safe="")
            )
        if not self.verify_ssl:
            pipe_opts.append("verifypeer=false")

        if pipe_opts:
            return "%s|%s" % (raw_url, "&".join(pipe_opts))
        return raw_url

    # ------------------------------------------------------------------
    # Account, subscription, traffic & library preferences
    # ------------------------------------------------------------------

    def get_me(self):
        """Fetch account library preferences & candidate collections."""
        return self.get("%s/me/library" % API_PREFIX)

    def get_library_prefs(self):
        return self.get("%s/me/library" % API_PREFIX)

    def update_library_prefs(self, mode, collection_ids=None):
        body = {"mode": mode}
        if collection_ids is not None:
            body["collection_ids"] = list(collection_ids)
        return self.put("%s/me/library" % API_PREFIX, body=body)

    def get_traffic(self):
        return self.get("%s/traffic/me" % API_PREFIX)

    def get_subscription(self):
        return self.get("%s/subscriptions/me" % API_PREFIX)

    # ------------------------------------------------------------------
    # Catalog & discovery
    # ------------------------------------------------------------------

    def get_home(self, mode=None):
        active_mode = mode or config.get_mode()
        return self.get(
            "%s/library/collections" % API_PREFIX,
            params={"mode": active_mode},
        )

    def list_collections(self, mode=None):
        return self.get_home(mode=mode)

    def list_collection_items(self, collection_id, media_type=None,
                              sort_by=None, sort_order=None, limit=40,
                              cursor=None):
        params = {
            "type": media_type,
            "sort_by": sort_by,
            "sort_order": sort_order,
            "limit": limit,
            "cursor": cursor,
        }
        return self.get(
            "%s/library/collections/%s/items" % (API_PREFIX, _quote_seg(collection_id)),
            params=params,
        )

    def list_movies(self, collection_id=None, mode=None, sort_by="release_date",
                    sort_order="desc", limit=40, cursor=None):
        if collection_id:
            return self.list_collection_items(
                collection_id,
                media_type="movie",
                sort_by=sort_by,
                sort_order=sort_order,
                limit=limit,
                cursor=cursor,
            )
        home = self.get_home(mode=mode)
        cols = (home.get("items") if isinstance(home, dict) else home) or []
        for col in cols:
            if isinstance(col, dict) and col.get("media_type") == "movie":
                return self.list_collection_items(
                    col["id"],
                    media_type="movie",
                    sort_by=sort_by,
                    sort_order=sort_order,
                    limit=limit,
                    cursor=cursor,
                )
        return self.get_hot(mode=mode, media_type="movie", limit=limit)

    def list_tv(self, collection_id=None, mode=None, sort_by="release_date",
                sort_order="desc", limit=40, cursor=None):
        if collection_id:
            return self.list_collection_items(
                collection_id,
                media_type="tv",
                sort_by=sort_by,
                sort_order=sort_order,
                limit=limit,
                cursor=cursor,
            )
        home = self.get_home(mode=mode)
        cols = (home.get("items") if isinstance(home, dict) else home) or []
        for col in cols:
            if isinstance(col, dict) and col.get("media_type") == "tv":
                return self.list_collection_items(
                    col["id"],
                    media_type="tv",
                    sort_by=sort_by,
                    sort_order=sort_order,
                    limit=limit,
                    cursor=cursor,
                )
        return self.get_hot(mode=mode, media_type="tv", limit=limit)

    def get_movie_detail(self, movie_id):
        return self.get("%s/movies/%s" % (API_PREFIX, _quote_seg(movie_id)))

    def get_tv_detail(self, tv_id):
        return self.get("%s/tv/%s" % (API_PREFIX, _quote_seg(tv_id)))

    def get_tv_playback_state(self, tv_id):
        return self.get(
            "%s/tv/%s/playback-state" % (API_PREFIX, _quote_seg(tv_id))
        )

    def get_tv_seasons(self, tv_id):
        return self.get("%s/tv/%s/seasons" % (API_PREFIX, _quote_seg(tv_id)))

    def get_season_episodes(self, tv_id, season_id, page=1, page_size=50):
        return self.get(
            "%s/tv/%s/seasons/%s/episodes"
            % (API_PREFIX, _quote_seg(tv_id), _quote_seg(season_id)),
            params={"page": page, "page_size": page_size},
        )

    def get_episode_detail(self, episode_id):
        return self.get("%s/episodes/%s" % (API_PREFIX, _quote_seg(episode_id)))

    def get_hot(self, mode=None, media_type=None, limit=100):
        active_mode = mode or config.get_mode()
        return self.get(
            "%s/library/hot" % API_PREFIX,
            params={"mode": active_mode, "type": media_type, "limit": limit},
        )

    def get_calendar(self, mode=None, weekday=None):
        active_mode = mode or config.get_mode()
        if weekday is None:
            return self.get(
                "%s/library/calendar/days" % API_PREFIX,
                params={"mode": active_mode},
            )
        return self.get(
            "%s/library/calendar/items" % API_PREFIX,
            params={"mode": active_mode, "weekday": int(weekday)},
        )

    def list_genres(self):
        return self.get("%s/library/genres" % API_PREFIX)

    def get_person(self, person_id):
        return self.get(
            "%s/library/persons/%s" % (API_PREFIX, _quote_seg(person_id))
        )

    def get_person_works(self, person_id, media_type=None, sort_by=None,
                         sort_order=None, limit=40, cursor=None):
        return self.get(
            "%s/library/persons/%s/works" % (API_PREFIX, _quote_seg(person_id)),
            params={
                "type": media_type,
                "sort_by": sort_by,
                "sort_order": sort_order,
                "limit": limit,
                "cursor": cursor,
            },
        )

    def get_credits(self, media_id, role=None, limit=40, cursor=None):
        return self.get(
            "%s/media/%s/credits" % (API_PREFIX, _quote_seg(media_id)),
            params={"role": role, "limit": limit, "cursor": cursor},
        )

    def search(self, q=None, mode=None, media_type=None, tmdb_id=None, limit=100):
        params = {"type": media_type}
        if tmdb_id is not None and str(tmdb_id).strip() != "":
            params["tmdb_id"] = int(tmdb_id)
        else:
            params["q"] = (q or "").strip()
            params["mode"] = mode or config.get_mode()
            params["limit"] = limit
        return self.get("%s/library/search" % API_PREFIX, params=params)

    # ------------------------------------------------------------------
    # Favorites, continue watching & played state (POST / DELETE)
    # ------------------------------------------------------------------

    def list_favorites(self, item_type="movie", limit=40, cursor=None):
        return self.get(
            "%s/me/favorites" % API_PREFIX,
            params={"type": item_type, "limit": limit, "cursor": cursor},
        )

    def add_favorite(self, item_type, item_id):
        return self.post(
            "%s/me/favorites" % API_PREFIX,
            body={"item_type": str(item_type), "item_id": str(item_id)},
        )

    def remove_favorite(self, item_type, item_id):
        return self.delete(
            "%s/me/favorites/%s/%s"
            % (API_PREFIX, _quote_seg(item_type), _quote_seg(item_id))
        )

    def list_continue_watching(self, limit=20):
        return self.get(
            "%s/me/playback-states" % API_PREFIX,
            params={"limit": limit},
        )

    def mark_played(self, item_type, item_id):
        return self.post(
            "%s/me/played" % API_PREFIX,
            body={"item_type": str(item_type), "item_id": str(item_id)},
        )

    def unmark_played(self, item_type, item_id):
        return self.delete(
            "%s/me/played/%s/%s"
            % (API_PREFIX, _quote_seg(item_type), _quote_seg(item_id))
        )

    # ------------------------------------------------------------------
    # Playback assets & progress reporting
    # ------------------------------------------------------------------

    def get_movie_assets(self, movie_id):
        return self.get(
            "%s/movies/%s/assets" % (API_PREFIX, _quote_seg(movie_id))
        )

    def get_episode_assets(self, episode_id):
        return self.get(
            "%s/episodes/%s/assets" % (API_PREFIX, _quote_seg(episode_id))
        )

    def _playback_payload(self, item_type, item_id, asset_id, position_ms):
        pos = int(position_ms or 0)
        if pos < 0:
            pos = 0
        elif pos > MAX_POSITION_MS:
            pos = MAX_POSITION_MS
        return {
            "item_type": str(item_type),
            "item_id": str(item_id),
            "asset_id": str(asset_id),
            "position_ms": pos,
        }

    def report_progress(self, item_type, item_id, asset_id, position_ms):
        return self.post(
            "%s/playback/progress" % API_PREFIX,
            body=self._playback_payload(item_type, item_id, asset_id, position_ms),
        )

    def report_stopped(self, item_type, item_id, asset_id, position_ms, timeout=None):
        return self.post(
            "%s/playback/stopped" % API_PREFIX,
            body=self._playback_payload(item_type, item_id, asset_id, position_ms),
            timeout=timeout,
        )

    def report_finished(self, item_type, item_id, asset_id, position_ms, timeout=None):
        return self.post(
            "%s/playback/finished" % API_PREFIX,
            body=self._playback_payload(item_type, item_id, asset_id, position_ms),
            timeout=timeout,
        )
