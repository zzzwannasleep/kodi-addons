# -*- coding: utf-8 -*-
"""Zero-dependency HTTP transport for the official Emby REST API."""

import collections
import copy
import gzip
import http.client
import json
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .. import config
from ..constants import CLIENT_NAME, CLIENT_VERSION, DEFAULT_TIMEOUT, DEVICE_NAME
from ..errors import AuthError, NetworkError, ServerError
from ..i18n import log

_TRANSIENT_HTTP_CODES = frozenset((429, 502, 503, 504))
_REDIRECT_HTTP_CODES = frozenset((301, 302, 303, 307, 308))
_MAX_REDIRECTS = 5
_SENSITIVE_HEADERS = ("X-Emby-Token", "X-Emby-Authorization", "Authorization", "Cookie")
_SENSITIVE_HEADERS_LOWER = frozenset(h.lower() for h in _SENSITIVE_HEADERS)

_POOL_MAX_PER_HOST = 6
_POOL_IDLE_TTL_SECONDS = 45.0

_GET_CACHE_MAX_ENTRIES = 128
_GET_CACHE_TTL_SECONDS = 120.0
_GET_CACHE = collections.OrderedDict()
_GET_CACHE_LOCK = threading.Lock()
_CACHEABLE_PATH_SEGMENTS = (
    "/views",
    "/items",
    "/genres",
    "/years",
    "/tags",
    "/seasons",
    "/episodes",
    "/resume",
    "/nextup",
    "/latest",
    "/similar",
)


class _ConnPool(object):
    """Thread-safe HTTP/1.1 Keep-Alive connection pool keyed by (scheme, host, port, verify_ssl)."""

    def __init__(self, max_per_host=_POOL_MAX_PER_HOST, idle_ttl=_POOL_IDLE_TTL_SECONDS):
        self._max_per_host = max(1, int(max_per_host))
        self._idle_ttl = float(idle_ttl)
        self._lock = threading.Lock()
        self._pools = {}

    @staticmethod
    def close_conn(conn):
        if conn is None:
            return
        try:
            conn.close()
        except Exception:
            pass

    def acquire(self, key, timeout, ssl_context=None):
        """Return `(conn, reused)` from the pool or create a fresh connection."""
        scheme, host, port, _verify_ssl = key
        now = time.monotonic()
        with self._lock:
            bucket = self._pools.get(key)
            while bucket:
                conn, last_used = bucket.pop()
                if (now - last_used) > self._idle_ttl:
                    self.close_conn(conn)
                    continue
                try:
                    conn.timeout = timeout
                    if getattr(conn, "sock", None) is not None:
                        conn.sock.settimeout(timeout)
                    return conn, True
                except Exception:
                    self.close_conn(conn)
                    continue

        if scheme == "https":
            conn = http.client.HTTPSConnection(
                host, port, timeout=timeout, context=ssl_context
            )
        else:
            conn = http.client.HTTPConnection(host, port, timeout=timeout)
        return conn, False

    def release(self, key, conn):
        """Return a healthy keep-alive connection to the pool."""
        if conn is None:
            return
        now = time.monotonic()
        evict = None
        with self._lock:
            bucket = self._pools.setdefault(key, [])
            # Drop expired entries first
            kept = []
            for old_conn, ts in bucket:
                if (now - ts) > self._idle_ttl:
                    self.close_conn(old_conn)
                else:
                    kept.append((old_conn, ts))
            if len(kept) >= self._max_per_host:
                evict = conn
            else:
                kept.append((conn, now))
            self._pools[key] = kept
        if evict is not None:
            self.close_conn(evict)

    def clear(self):
        """Close and remove all pooled connections."""
        with self._lock:
            all_buckets = list(self._pools.values())
            self._pools.clear()
        for bucket in all_buckets:
            for conn, _ts in bucket:
                self.close_conn(conn)


_CONN_POOL = _ConnPool()
_SSL_CONTEXT_CACHE = {}
_SSL_CONTEXT_LOCK = threading.Lock()


def clear_pool():
    """Close and clear all pooled HTTP/1.1 Keep-Alive connections."""
    _CONN_POOL.clear()


def clear_cache():
    """Clear the process-wide short-TTL Emby metadata GET cache."""
    with _GET_CACHE_LOCK:
        _GET_CACHE.clear()


def _is_cacheable_get_path(path):
    """Return True if a GET path is a read-only metadata endpoint safe for short-TTL caching."""
    low = (path or "").split("?", 1)[0].rstrip("/").lower()
    if not low:
        return False
    if "/playbackinfo" in low or "/sessions" in low or "/authenticate" in low:
        return False
    for seg in _CACHEABLE_PATH_SEGMENTS:
        if low.endswith(seg) or (seg + "/") in low:
            return True
    return False


def _cache_get(key):
    now = time.monotonic()
    with _GET_CACHE_LOCK:
        entry = _GET_CACHE.get(key)
        if entry is None:
            return False, None
        expires_at, value = entry
        if now >= expires_at:
            _GET_CACHE.pop(key, None)
            return False, None
        _GET_CACHE.move_to_end(key)
        return True, copy.deepcopy(value)


def _cache_set(key, value):
    expires_at = time.monotonic() + _GET_CACHE_TTL_SECONDS
    snapshot = copy.deepcopy(value)
    with _GET_CACHE_LOCK:
        _GET_CACHE[key] = (expires_at, snapshot)
        _GET_CACHE.move_to_end(key)
        while len(_GET_CACHE) > _GET_CACHE_MAX_ENTRIES:
            _GET_CACHE.popitem(last=False)


def normalize_server_url(raw):
    """Normalize Emby server base URL, stripping trailing slashes and /emby."""
    return config.normalize_server_url(raw)


def quote_segment(value):
    """URL-encode a single path segment safely."""
    return urllib.parse.quote(str(value), safe="")


def sanitize_header_value(value, fallback="kodi"):
    """Remove control characters and quotes from HTTP header values."""
    cleaned = "".join(
        ch for ch in str(value or "") if 32 <= ord(ch) <= 126 and ch not in ('"', "\r", "\n")
    ).strip()
    return cleaned or fallback


def _origin_key(url):
    parts = urllib.parse.urlsplit(url or "")
    scheme = (parts.scheme or "").lower()
    host = (parts.hostname or "").lower()
    port = parts.port
    if port is None:
        if scheme == "https":
            port = 443
        elif scheme == "http":
            port = 80
    return (scheme, host, port)


def same_origin(url_a, url_b):
    """Return True if two URLs share identical (scheme, host, port)."""
    if not url_a or not url_b:
        return False
    return _origin_key(url_a) == _origin_key(url_b)


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Prevent HTTPS downgrade, POST-to-GET rewrite, and cross-origin token leaks."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old_url = req.full_url
        method = (req.get_method() or "GET").upper()
        resolved = urllib.parse.urljoin(old_url, newurl)

        old_scheme = urllib.parse.urlsplit(old_url).scheme.lower()
        new_scheme = urllib.parse.urlsplit(resolved).scheme.lower()
        if old_scheme == "https" and new_scheme == "http":
            raise NetworkError("Blocked unsafe HTTPS-to-HTTP redirect")

        if method not in ("GET", "HEAD") and code in (301, 302, 303):
            raise NetworkError(
                "Blocked HTTP {0} redirect on {1} request".format(code, method)
            )

        new_req = urllib.request.HTTPRedirectHandler.redirect_request(
            self, req, fp, code, msg, headers, resolved
        )
        if new_req is None:
            return None

        if not same_origin(old_url, resolved):
            sensitive_low = frozenset(h.lower() for h in _SENSITIVE_HEADERS)
            for key in list(new_req.headers.keys()):
                if key.lower() in sensitive_low:
                    new_req.headers.pop(key, None)
            for key in list(new_req.unredirected_hdrs.keys()):
                if key.lower() in sensitive_low:
                    new_req.unredirected_hdrs.pop(key, None)
        return new_req


class EmbyTransport(object):
    """HTTP client implementing Emby OpenAPI headers, TLS controls, and safe retries."""

    def __init__(
        self,
        server_url,
        token=None,
        user_id=None,
        device_id=None,
        verify_ssl=True,
        timeout=DEFAULT_TIMEOUT,
        client_name=CLIENT_NAME,
        device_name=DEVICE_NAME,
        version=CLIENT_VERSION,
        abort_check=None,
    ):
        self.server_url = normalize_server_url(server_url)
        self.api_base = (self.server_url + "/emby") if self.server_url else ""
        self.token = token or None
        self.user_id = user_id or None
        self.device_id = sanitize_header_value(device_id or config.get_device_id(), "kodi")
        self.verify_ssl = bool(verify_ssl)
        self.timeout = max(3, int(timeout or DEFAULT_TIMEOUT))
        self.client_name = sanitize_header_value(client_name, "Emby-Ver.Kodi")
        self.device_name = sanitize_header_value(device_name, "Kodi")
        self.version = sanitize_header_value(version, CLIENT_VERSION)
        self._abort_check = abort_check or (lambda: False)
        self.user_agent = "{0}/{1}".format(self.client_name, self.version)

    def _ssl_context(self):
        key = bool(self.verify_ssl)
        with _SSL_CONTEXT_LOCK:
            ctx = _SSL_CONTEXT_CACHE.get(key)
            if ctx is not None:
                return ctx
            ctx = ssl.create_default_context()
            if not key:
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
            _SSL_CONTEXT_CACHE[key] = ctx
            return ctx

    def _build_opener(self):
        https_handler = urllib.request.HTTPSHandler(context=self._ssl_context())
        return urllib.request.build_opener(_SafeRedirectHandler(), https_handler)

    def build_auth_header(self, include_token=True):
        """Construct the standard Emby X-Emby-Authorization header value."""
        parts = [
            'Client="{0}"'.format(self.client_name),
            'Device="{0}"'.format(self.device_name),
            'DeviceId="{0}"'.format(self.device_id),
            'Version="{0}"'.format(self.version),
        ]
        if include_token and self.token:
            parts.append('Token="{0}"'.format(sanitize_header_value(self.token, "")))
        return "MediaBrowser " + ", ".join(parts)

    def _build_headers(self, auth=True, has_body=False):
        headers = {
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
            "Connection": "keep-alive",
            "User-Agent": self.user_agent,
            "X-Emby-Authorization": self.build_auth_header(include_token=bool(auth)),
        }
        if auth and self.token:
            headers["X-Emby-Token"] = sanitize_header_value(self.token, "")
        if has_body:
            headers["Content-Type"] = "application/json; charset=utf-8"
        return headers

    def _format_params(self, params):
        if not params:
            return []
        pairs = []
        for key, val in params.items():
            if val is None:
                continue
            if isinstance(val, bool):
                pairs.append((str(key), "true" if val else "false"))
            elif isinstance(val, (list, tuple)):
                filtered = [str(v) for v in val if v is not None and str(v) != ""]
                if filtered:
                    pairs.append((str(key), ",".join(filtered)))
            else:
                text = str(val)
                if text != "":
                    pairs.append((str(key), text))
        return pairs

    def _resolve_raw_url(self, path):
        raw = (path or "").strip()
        if not raw:
            return self.api_base
        if raw.startswith(("http://", "https://", "//")):
            base = (self.server_url + "/") if self.server_url else "https://emby.example.invalid/"
            return urllib.parse.urljoin(base, raw)
        if not self.server_url:
            raise NetworkError("Emby server URL is not configured")
        if not raw.startswith("/"):
            raw = "/" + raw
        if raw.lower() == "/emby" or raw.lower().startswith("/emby/"):
            return self.server_url + raw
        return self.api_base + raw

    def build_url(self, path, params=None, for_kodi=False, include_token=None):
        """Build a normalized API or Kodi media URL with same-origin token & TLS pipe options."""
        resolved = self._resolve_raw_url(path)
        base_url, pipe_sep, existing_pipe = resolved.partition("|")

        parts = urllib.parse.urlsplit(base_url)
        query_pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        extra_pairs = self._format_params(params)
        if extra_pairs:
            query_pairs.extend(extra_pairs)

        attach_token = for_kodi if include_token is None else bool(include_token)
        is_same_origin = same_origin(base_url, self.server_url)
        if attach_token and self.token and is_same_origin:
            has_api_key = any(k.lower() == "api_key" for k, _ in query_pairs)
            if not has_api_key:
                query_pairs.append(("api_key", self.token))

        new_query = urllib.parse.urlencode(query_pairs)
        rebuilt = urllib.parse.urlunsplit(
            (parts.scheme, parts.netloc, parts.path, new_query, parts.fragment)
        )

        if for_kodi:
            pipe_opts = (
                dict(urllib.parse.parse_qsl(existing_pipe, keep_blank_values=True))
                if pipe_sep
                else {}
            )
            if (
                not self.verify_ssl
                and parts.scheme.lower() == "https"
                and is_same_origin
            ):
                pipe_opts["verifypeer"] = "false"
            if pipe_opts:
                rebuilt = rebuilt + "|" + urllib.parse.urlencode(pipe_opts)
        elif pipe_sep:
            rebuilt = rebuilt + "|" + existing_pipe

        return rebuilt

    def _decode_body(self, raw_bytes, content_encoding):
        if not raw_bytes:
            return b""
        encoding = (content_encoding or "").lower()
        if "gzip" in encoding:
            try:
                return gzip.decompress(raw_bytes)
            except OSError:
                return raw_bytes
        return raw_bytes

    def clear_cache(self):
        """Clear the short-TTL in-memory metadata GET cache."""
        clear_cache()

    def _send_once_pooled(self, verb, url, headers, data, req_timeout):
        """Send a single HTTP/1.1 request using the Keep-Alive pool with stale-socket recovery."""
        parts = urllib.parse.urlsplit(url)
        scheme = (parts.scheme or "").lower()
        host = parts.hostname
        if not host or scheme not in ("http", "https"):
            raise NetworkError("Invalid URL: {0}".format(url), code="INVALID_URL")
        port = parts.port or (443 if scheme == "https" else 80)
        target = parts.path or "/"
        if parts.query:
            target = "{0}?{1}".format(target, parts.query)

        pool_key = (scheme, host.lower(), port, self.verify_ssl)
        ssl_ctx = self._ssl_context() if scheme == "https" else None

        for stale_try in range(2):
            conn, reused = _CONN_POOL.acquire(pool_key, req_timeout, ssl_context=ssl_ctx)
            try:
                conn.request(verb, target, body=data, headers=headers)
                resp = conn.getresponse()
                raw_bytes = resp.read()
                status = int(resp.status)
                resp_headers = {
                    k.lower(): v for k, v in resp.getheaders()
                }
                conn_hdr = resp_headers.get("connection", "").lower()
                can_reuse = (not getattr(resp, "will_close", False)) and ("close" not in conn_hdr)
                if can_reuse:
                    _CONN_POOL.release(pool_key, conn)
                else:
                    _CONN_POOL.close_conn(conn)
                return status, resp_headers, raw_bytes
            except ssl.SSLError:
                _CONN_POOL.close_conn(conn)
                raise
            except (
                http.client.RemoteDisconnected,
                http.client.BadStatusLine,
                BrokenPipeError,
                ConnectionResetError,
                ConnectionAbortedError,
                OSError,
            ):
                _CONN_POOL.close_conn(conn)
                if reused and stale_try == 0:
                    continue
                raise
            except Exception:
                _CONN_POOL.close_conn(conn)
                raise

        raise NetworkError("Connection failed for {0}".format(url), code="IO_ERROR")

    def _send_with_redirects(self, verb, url, headers, data, req_timeout):
        """Execute pooled HTTP request with safe redirect enforcement (max 5 hops)."""
        current_url = url
        current_verb = verb
        current_headers = dict(headers)
        current_data = data

        for _hop in range(_MAX_REDIRECTS + 1):
            status, resp_headers, raw_bytes = self._send_once_pooled(
                current_verb, current_url, current_headers, current_data, req_timeout
            )
            if status in _REDIRECT_HTTP_CODES and resp_headers.get("location"):
                location = resp_headers["location"]
                resolved = urllib.parse.urljoin(current_url, location)

                old_scheme = urllib.parse.urlsplit(current_url).scheme.lower()
                new_scheme = urllib.parse.urlsplit(resolved).scheme.lower()
                if old_scheme == "https" and new_scheme == "http":
                    raise NetworkError("Blocked unsafe HTTPS-to-HTTP redirect")

                if current_verb not in ("GET", "HEAD") and status in (301, 302, 303):
                    raise NetworkError(
                        "Blocked HTTP {0} redirect on {1} request".format(status, current_verb)
                    )

                if not same_origin(current_url, resolved):
                    current_headers = {
                        k: v
                        for k, v in current_headers.items()
                        if k.lower() not in _SENSITIVE_HEADERS_LOWER
                    }

                current_url = resolved
                continue
            return status, resp_headers, raw_bytes

        raise NetworkError("Too many redirects contacting Emby server", code="REDIRECT_LIMIT")

    def request(
        self,
        method,
        path,
        params=None,
        body=None,
        auth=True,
        timeout=None,
        retry=None,
        expect_json=True,
        cache=True,
    ):
        """Execute an HTTP request against the Emby server and return parsed JSON or None."""
        if not self.server_url:
            raise NetworkError("Emby server URL is not configured")

        verb = (method or "GET").upper()
        if auth and not self.token:
            raise AuthError("Missing Emby access token", status=401)

        if verb in ("POST", "DELETE", "PUT", "PATCH"):
            clear_cache()

        cache_key = None
        if verb == "GET" and cache and expect_json and _is_cacheable_get_path(path):
            sorted_params = tuple(sorted(self._format_params(params)))
            cache_key = (self.server_url, self.user_id or "", str(path or ""), sorted_params)
            hit, cached_val = _cache_get(cache_key)
            if hit:
                return cached_val

        url = self.build_url(path, params=params, for_kodi=False, include_token=False)
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")

        headers = self._build_headers(auth=auth, has_body=(data is not None))
        req_timeout = self.timeout if timeout is None else max(1, float(timeout))
        allow_retry = (verb in ("GET", "HEAD")) if retry is None else bool(retry)
        max_attempts = 3 if allow_retry else 1

        last_error = None

        for attempt in range(max_attempts):
            if attempt > 0:
                if self._abort_check():
                    raise NetworkError("Request aborted")
                time.sleep(0.4 * attempt)

            try:
                status, resp_headers, raw_bytes = self._send_with_redirects(
                    verb, url, headers, data, req_timeout
                )
                content_encoding = resp_headers.get("content-encoding", "")

                if status >= 400:
                    err_body = self._decode_body(raw_bytes, content_encoding).decode(
                        "utf-8", errors="replace"
                    )[:300]
                    if status in (401, 403):
                        raise AuthError(
                            "Authentication failed (HTTP {0})".format(status),
                            status=status,
                            details=err_body,
                        )
                    if status in _TRANSIENT_HTTP_CODES and attempt + 1 < max_attempts:
                        last_error = ServerError(
                            "Transient HTTP {0} for {1}".format(status, path),
                            status=status,
                            details=err_body,
                        )
                        continue
                    raise ServerError(
                        "Emby server returned HTTP {0} for {1}".format(status, path),
                        status=status,
                        details=err_body,
                    )

                decoded = self._decode_body(raw_bytes, content_encoding)
                if status == 204 or not decoded or not decoded.strip():
                    return None
                if not expect_json:
                    return decoded.decode("utf-8", errors="replace")
                try:
                    parsed = json.loads(decoded.decode("utf-8"))
                except (ValueError, UnicodeDecodeError) as exc:
                    raise ServerError(
                        "Invalid JSON response from Emby server",
                        status=status,
                        details=str(exc),
                    )
                if cache_key is not None:
                    _cache_set(cache_key, parsed)
                return parsed
            except (AuthError, ServerError, NetworkError):
                raise
            except ssl.SSLError as exc:
                raise NetworkError(
                    "TLS certificate verification failed: {0}".format(exc),
                    code="SSL_ERROR",
                )
            except (socket.timeout, TimeoutError, http.client.HTTPException, OSError) as exc:
                last_error = NetworkError(
                    "Connection error contacting Emby server: {0}".format(exc),
                    code="TIMEOUT" if isinstance(exc, (socket.timeout, TimeoutError)) else "IO_ERROR",
                )
                if attempt + 1 < max_attempts:
                    continue
                raise last_error

        if last_error is not None:
            log("Emby request failed for {0}: {1}".format(url, last_error), "warning")
            raise last_error
        return None

    def get(self, path, params=None, auth=True, **kwargs):
        """Execute an HTTP GET request."""
        return self.request("GET", path, params=params, body=None, auth=auth, **kwargs)

    def post(self, path, params=None, body=None, auth=True, **kwargs):
        """Execute an HTTP POST request."""
        return self.request("POST", path, params=params, body=body, auth=auth, **kwargs)

    def delete(self, path, params=None, auth=True, **kwargs):
        """Execute an HTTP DELETE request."""
        return self.request("DELETE", path, params=params, body=None, auth=auth, **kwargs)
