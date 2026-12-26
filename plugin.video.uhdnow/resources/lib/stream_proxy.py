# -*- coding: utf-8 -*-
"""Local HTTP/1.1 Range streaming proxy for Kodi 21.

Works around Kodi 21's libcurl HTTP/2 CURLE_PARTIAL_FILE (18) stalls on
Cloudflare-fronted CDNs by serving Kodi over localhost HTTP/1.1 while fetching
upstream ranges over pure Python HTTP/1.1 with seamless auto-resume on drops.
"""
import hmac
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import socket
import ssl
import threading
import time
import urllib.parse
import uuid

try:
    import xbmc
    import xbmcgui
except ImportError:
    xbmc = None
    xbmcgui = None

from resources.lib import constants

CHUNK_SIZE = 65536
MAX_RETRIES = 8
RETRY_BACKOFF_SEC = 0.2
MAX_REDIRECTS = 5
MAX_REGISTERED_STREAMS = 64
UPSTREAM_TIMEOUT_SEC = 20.0
DEFAULT_UA = "UHDNow-Kodi/1.0"

_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$", re.IGNORECASE)
_CONTENT_RANGE_TOTAL_RE = re.compile(r"/(\d+)$")


def _log(msg, level=None):
    if xbmc is not None:
        lvl = xbmc.LOGINFO if level is None else level
        xbmc.log("[UHDNow.Proxy] %s" % msg, lvl)


def _append_token_query(url, token):
    if not token:
        return url
    parsed = urllib.parse.urlsplit(url)
    if "token=" in parsed.query:
        return url
    sep = "&" if parsed.query else "?"
    return "%s%stoken=%s" % (url, sep, urllib.parse.quote(token, safe=""))


def _make_upstream_conn(parsed, verify_ssl=True, timeout=UPSTREAM_TIMEOUT_SEC):
    host = parsed.hostname
    if not host:
        raise ValueError("Invalid upstream URL: missing hostname")
    scheme = (parsed.scheme or "https").lower()
    port = parsed.port
    if scheme == "https":
        ctx = ssl.create_default_context()
        if not verify_ssl:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        return http.client.HTTPSConnection(host, port or 443, timeout=timeout, context=ctx)
    if scheme == "http":
        return http.client.HTTPConnection(host, port or 80, timeout=timeout)
    raise ValueError("Unsupported upstream scheme: %s" % scheme)


def _request_target(parsed):
    path = parsed.path or "/"
    if parsed.query:
        return "%s?%s" % (path, parsed.query)
    return path


def _same_origin(parsed_a, parsed_b):
    scheme_a = (parsed_a.scheme or "").lower()
    scheme_b = (parsed_b.scheme or "").lower()
    host_a = (parsed_a.hostname or "").lower()
    host_b = (parsed_b.hostname or "").lower()
    port_a = parsed_a.port or (443 if scheme_a == "https" else 80)
    port_b = parsed_b.port or (443 if scheme_b == "https" else 80)
    return (scheme_a, host_a, port_a) == (scheme_b, host_b, port_b)


def _open_upstream(url, method, token="", verify_ssl=True, ua=DEFAULT_UA, range_header=None,
                   timeout=UPSTREAM_TIMEOUT_SEC):
    """Open an HTTP/1.1 upstream connection, following up to MAX_REDIRECTS redirects."""
    current_url = _append_token_query(url, token)
    initial_parsed = urllib.parse.urlsplit(current_url)

    for _hop in range(MAX_REDIRECTS + 1):
        parsed = urllib.parse.urlsplit(current_url)
        headers = {
            "User-Agent": ua or DEFAULT_UA,
            "Accept": "*/*",
            "Accept-Encoding": "identity",
            "Connection": "close",
        }
        if token and _same_origin(initial_parsed, parsed):
            headers["Authorization"] = token
        if range_header:
            headers["Range"] = range_header

        conn = _make_upstream_conn(parsed, verify_ssl=verify_ssl, timeout=timeout)
        try:
            conn.request(method, _request_target(parsed), headers=headers)
            resp = conn.getresponse()
        except Exception:
            try:
                conn.close()
            except Exception:
                pass
            raise

        if resp.status in (301, 302, 303, 307, 308):
            location = resp.getheader("Location")
            try:
                resp.read()
            except Exception:
                pass
            conn.close()
            if not location:
                raise http.client.HTTPException("Redirect without Location header")
            current_url = urllib.parse.urljoin(current_url, location)
            continue

        return conn, resp, current_url

    raise http.client.HTTPException("Too many upstream redirects")


def parse_range_header(range_header, total_length):
    """Parse HTTP Range header -> (start, end) inclusive, or None if no Range, or False if invalid."""
    if not range_header:
        return None
    m = _RANGE_RE.match(range_header.strip())
    if not m:
        return False
    start_s, end_s = m.group(1), m.group(2)
    if not start_s and not end_s:
        return False
    if total_length is None or total_length <= 0:
        if start_s:
            start = int(start_s)
            end = int(end_s) if end_s else None
            if end is not None and end < start:
                return False
            return (start, end)
        return False

    if not start_s:
        # Suffix range: bytes=-N
        suffix = int(end_s)
        if suffix <= 0:
            return False
        start = max(0, total_length - suffix)
        end = total_length - 1
        return (start, end)

    start = int(start_s)
    if start >= total_length:
        return False
    if end_s:
        end = min(int(end_s), total_length - 1)
    else:
        end = total_length - 1
    if end < start:
        return False
    return (start, end)


class _StreamEntry(object):
    def __init__(self, stream_id, url, token="", verify_ssl=True, ua=DEFAULT_UA, asset_id=""):
        self.stream_id = stream_id
        self.url = url
        self.token = token
        self.verify_ssl = bool(verify_ssl)
        self.ua = ua or DEFAULT_UA
        self.asset_id = str(asset_id or "")
        self.created_at = time.monotonic()
        self.probe_lock = threading.Lock()
        self.probed = False
        self.total_length = None
        self.content_type = "application/octet-stream"
        self.resolved_url = url


class _ProxyHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address, handler_cls, secret, stop_event):
        self.secret = secret
        self.stop_event = stop_event
        self.streams_lock = threading.Lock()
        self.streams = {}  # stream_id -> _StreamEntry
        super(_ProxyHTTPServer, self).__init__(server_address, handler_cls)

    def register_entry(self, url, token="", verify_ssl=True, ua=DEFAULT_UA, asset_id=""):
        stream_id = uuid.uuid4().hex
        entry = _StreamEntry(
            stream_id=stream_id,
            url=url,
            token=token,
            verify_ssl=verify_ssl,
            ua=ua,
            asset_id=asset_id,
        )
        with self.streams_lock:
            if len(self.streams) >= MAX_REGISTERED_STREAMS:
                oldest_id = min(
                    self.streams.keys(),
                    key=lambda sid: self.streams[sid].created_at,
                )
                self.streams.pop(oldest_id, None)
            self.streams[stream_id] = entry
        return entry

    def get_entry(self, stream_id):
        with self.streams_lock:
            return self.streams.get(stream_id)


class _ProxyRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        # Suppress default stderr logging
        pass

    def _send_simple(self, status, body=b"", content_type="text/plain; charset=utf-8", extra_headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            if body and self.command != "HEAD":
                self.wfile.write(body)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    def _verify_secret(self, candidate):
        if not candidate or not self.server.secret:
            return False
        return hmac.compare_digest(str(candidate), str(self.server.secret))

    def do_POST(self):
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path != "/register":
            self._send_simple(404, b"Not Found")
            return
        if not self._verify_secret(self.headers.get("X-Proxy-Secret", "")):
            self._send_simple(403, b"Forbidden")
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > 65536:
            self._send_simple(400, b"Bad Request")
            return
        try:
            raw = self.rfile.read(length)
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            self._send_simple(400, b"Invalid JSON")
            return
        if not isinstance(payload, dict) or not payload.get("url"):
            self._send_simple(400, b"Missing url")
            return

        entry = self.server.register_entry(
            url=str(payload["url"]),
            token=str(payload.get("token") or ""),
            verify_ssl=bool(payload.get("verify_ssl", True)),
            ua=str(payload.get("ua") or DEFAULT_UA),
            asset_id=str(payload.get("asset_id") or ""),
        )
        host, port = self.server.server_address[:2]
        proxy_url = "http://%s:%d/stream/%s?s=%s" % (
            host,
            port,
            entry.stream_id,
            urllib.parse.quote(self.server.secret, safe=""),
        )
        resp_body = json.dumps({
            "stream_id": entry.stream_id,
            "proxy_url": proxy_url,
        }).encode("utf-8")
        self._send_simple(200, resp_body, content_type="application/json")

    def _resolve_stream_request(self):
        parsed = urllib.parse.urlsplit(self.path)
        if not parsed.path.startswith("/stream/"):
            self._send_simple(404, b"Not Found")
            return None
        qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        sec = (qs.get("s") or [""])[0]
        if not self._verify_secret(sec):
            self._send_simple(403, b"Forbidden")
            return None
        stream_id = parsed.path[len("/stream/"):].strip("/")
        entry = self.server.get_entry(stream_id)
        if entry is None:
            self._send_simple(404, b"Stream Not Found")
            return None
        return entry

    def _probe_entry(self, entry):
        if entry.probed:
            return True
        with entry.probe_lock:
            if entry.probed:
                return True
            # Prefer GET Range: bytes=0-0 (widely supported by CDNs/Cloudflare)
            for method, rng in (("GET", "bytes=0-0"), ("HEAD", None)):
                conn = None
                try:
                    conn, resp, final_url = _open_upstream(
                        entry.url,
                        method=method,
                        token=entry.token,
                        verify_ssl=entry.verify_ssl,
                        ua=entry.ua,
                        range_header=rng,
                    )
                    status = resp.status
                    ctype = resp.getheader("Content-Type") or entry.content_type
                    crange = resp.getheader("Content-Range") or ""
                    clen = resp.getheader("Content-Length") or ""
                    if method == "GET":
                        try:
                            resp.read(16)
                        except Exception:
                            pass
                    conn.close()
                    conn = None

                    if status in (200, 206):
                        total = None
                        if status == 206 and crange:
                            m = _CONTENT_RANGE_TOTAL_RE.search(crange)
                            if m:
                                total = int(m.group(1))
                        if total is None and status == 200 and clen.isdigit():
                            total = int(clen)
                        entry.total_length = total
                        entry.content_type = ctype
                        entry.resolved_url = final_url
                        entry.probed = True
                        return True
                except Exception as exc:
                    if conn is not None:
                        try:
                            conn.close()
                        except Exception:
                            pass
                    _log("Upstream probe (%s) failed: %s" % (method, exc),
                         xbmc.LOGWARNING if xbmc else None)
            return False

    def do_HEAD(self):
        entry = self._resolve_stream_request()
        if entry is None:
            return
        if not self._probe_entry(entry):
            self._send_simple(502, b"Bad Gateway")
            return

        range_hdr = self.headers.get("Range")
        parsed_range = parse_range_header(range_hdr, entry.total_length)
        if parsed_range is False:
            total_str = str(entry.total_length) if entry.total_length is not None else "*"
            self._send_simple(416, b"", extra_headers={"Content-Range": "bytes */%s" % total_str})
            return

        extra = {"Accept-Ranges": "bytes"}
        if parsed_range is not None and entry.total_length is not None:
            start, end = parsed_range
            extra["Content-Range"] = "bytes %d-%d/%d" % (start, end, entry.total_length)
            length = end - start + 1
            status = 206
        else:
            length = entry.total_length
            status = 200

        try:
            self.send_response(status)
            self.send_header("Content-Type", entry.content_type)
            self.send_header("Accept-Ranges", "bytes")
            if "Content-Range" in extra:
                self.send_header("Content-Range", extra["Content-Range"])
            if length is not None:
                self.send_header("Content-Length", str(length))
            self.send_header("Connection", "close")
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    def do_GET(self):
        entry = self._resolve_stream_request()
        if entry is None:
            return
        if not self._probe_entry(entry):
            self._send_simple(502, b"Bad Gateway")
            return

        total = entry.total_length
        range_hdr = self.headers.get("Range")
        parsed_range = parse_range_header(range_hdr, total)
        if parsed_range is False:
            total_str = str(total) if total is not None else "*"
            self._send_simple(416, b"", extra_headers={"Content-Range": "bytes */%s" % total_str})
            return

        if parsed_range is not None:
            start, end = parsed_range
            if end is None and total is not None:
                end = total - 1
            status = 206
        else:
            start = 0
            end = (total - 1) if total is not None else None
            status = 200

        expected_len = (end - start + 1) if (end is not None) else None

        try:
            self.send_response(status)
            self.send_header("Content-Type", entry.content_type)
            self.send_header("Accept-Ranges", "bytes")
            if status == 206 and end is not None and total is not None:
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, total))
            if expected_len is not None:
                self.send_header("Content-Length", str(expected_len))
            self.send_header("Connection", "close")
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            return

        self._stream_range(entry, start, end)

    def _stream_range(self, entry, start, end):
        current = start
        retries = 0
        stop_event = self.server.stop_event

        while not stop_event.is_set():
            if end is not None and current > end:
                return

            rng = "bytes=%d-%d" % (current, end) if end is not None else "bytes=%d-" % current
            conn = None
            bytes_this_attempt = 0
            try:
                conn, resp, _final_url = _open_upstream(
                    entry.url,
                    method="GET",
                    token=entry.token,
                    verify_ssl=entry.verify_ssl,
                    ua=entry.ua,
                    range_header=rng,
                )
                if resp.status not in (200, 206):
                    raise http.client.HTTPException("Upstream HTTP %d" % resp.status)
                if resp.status == 200 and current > 0:
                    # Server ignored Range header on resume; do not corrupt client stream
                    return

                while not stop_event.is_set():
                    if end is not None:
                        remaining = end - current + 1
                        if remaining <= 0:
                            return
                        to_read = min(CHUNK_SIZE, remaining)
                    else:
                        to_read = CHUNK_SIZE

                    chunk = resp.read(to_read)
                    if not chunk:
                        break
                    try:
                        self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                        # Client (Kodi) closed socket (seek or stop) -> exit cleanly
                        return
                    current += len(chunk)
                    bytes_this_attempt += len(chunk)
                    if retries > 0 and bytes_this_attempt >= CHUNK_SIZE:
                        retries = 0

                if end is None or current > end:
                    # Completed cleanly
                    return

                # Premature EOF before expected end -> reconnect from current offset
                raise http.client.IncompleteRead(b"", expected=(end - current + 1))

            except (
                http.client.IncompleteRead,
                http.client.HTTPException,
                ConnectionResetError,
                ConnectionAbortedError,
                socket.timeout,
                OSError,
            ) as exc:
                if stop_event.is_set():
                    return
                if retries >= MAX_RETRIES:
                    _log(
                        "Upstream stream exhausted retries at offset %d: %s" % (current, exc),
                        xbmc.LOGWARNING if xbmc else None,
                    )
                    return
                retries += 1
                _log(
                    "Upstream drop at offset %d (retry %d/%d): %s" % (current, retries, MAX_RETRIES, exc),
                    xbmc.LOGDEBUG if xbmc else None,
                )
                stop_event.wait(RETRY_BACKOFF_SEC)
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass


class StreamProxyServer(object):
    """Lifecycle wrapper for the daemonized local HTTP/1.1 streaming proxy."""

    def __init__(self, host="127.0.0.1", port=0, publish_window=True):
        self._host = host
        self._requested_port = int(port)
        self._publish_window = bool(publish_window)
        self._secret = uuid.uuid4().hex
        self._stop_event = threading.Event()
        self._httpd = None
        self._thread = None

    @property
    def port(self):
        if self._httpd is None:
            return 0
        return int(self._httpd.server_address[1])

    @property
    def secret(self):
        return self._secret

    def start(self):
        if self._httpd is not None:
            return self.port
        self._stop_event.clear()
        self._httpd = _ProxyHTTPServer(
            (self._host, self._requested_port),
            _ProxyRequestHandler,
            secret=self._secret,
            stop_event=self._stop_event,
        )
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            kwargs={"poll_interval": 0.2},
            name="uhdnow-stream-proxy",
            daemon=True,
        )
        self._thread.start()
        if self._publish_window and xbmcgui is not None:
            try:
                win = xbmcgui.Window(10000)
                win.setProperty(constants.PROXY_PORT_PROP, str(self.port))
                win.setProperty(constants.PROXY_SECRET_PROP, self._secret)
            except Exception:
                pass
        _log("Local HTTP/1.1 stream proxy listening on %s:%d" % (self._host, self.port))
        return self.port

    def stop(self):
        self._stop_event.set()
        if self._publish_window and xbmcgui is not None:
            try:
                win = xbmcgui.Window(10000)
                win.clearProperty(constants.PROXY_PORT_PROP)
                win.clearProperty(constants.PROXY_SECRET_PROP)
            except Exception:
                pass
        httpd = self._httpd
        self._httpd = None
        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception:
                pass
            try:
                httpd.server_close()
            except Exception:
                pass
        thread = self._thread
        self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        _log("Local HTTP/1.1 stream proxy stopped")


def register_stream(url, token="", verify_ssl=True, ua=DEFAULT_UA, asset_id="", timeout=3.0):
    """Register an upstream stream with the running local proxy.

    Returns (proxy_url, stream_id) on success, or None if proxy is unavailable.
    """
    if xbmcgui is None:
        return None
    try:
        win = xbmcgui.Window(10000)
        port_raw = win.getProperty(constants.PROXY_PORT_PROP) or ""
        secret = win.getProperty(constants.PROXY_SECRET_PROP) or ""
    except Exception:
        return None
    if not port_raw or not secret:
        return None
    try:
        port = int(port_raw)
    except ValueError:
        return None
    if port <= 0:
        return None

    return register_stream_direct(
        port=port,
        secret=secret,
        url=url,
        token=token,
        verify_ssl=verify_ssl,
        ua=ua,
        asset_id=asset_id,
        timeout=timeout,
    )


def register_stream_direct(port, secret, url, token="", verify_ssl=True, ua=DEFAULT_UA,
                           asset_id="", timeout=3.0):
    """POST /register directly to a known local proxy port and secret."""
    body = json.dumps({
        "url": str(url),
        "token": str(token or ""),
        "verify_ssl": bool(verify_ssl),
        "ua": str(ua or DEFAULT_UA),
        "asset_id": str(asset_id or ""),
    }).encode("utf-8")

    conn = None
    try:
        conn = http.client.HTTPConnection("127.0.0.1", int(port), timeout=timeout)
        conn.request(
            "POST",
            "/register",
            body=body,
            headers={
                "Content-Type": "application/json",
                "Content-Length": str(len(body)),
                "X-Proxy-Secret": str(secret),
                "Connection": "close",
            },
        )
        resp = conn.getresponse()
        raw = resp.read()
        if resp.status != 200:
            return None
        data = json.loads(raw.decode("utf-8"))
        proxy_url = data.get("proxy_url")
        stream_id = data.get("stream_id")
        if proxy_url and stream_id:
            return str(proxy_url), str(stream_id)
        return None
    except Exception as exc:
        _log("Failed to register stream with local proxy: %s" % exc,
             xbmc.LOGWARNING if xbmc else None)
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
