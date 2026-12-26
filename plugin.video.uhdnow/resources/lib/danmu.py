# -*- coding: utf-8 -*-
"""Native Danmu client, rate limiter, pure-stdlib ASS converter, and subtitle merger."""
import gzip
import hashlib
import json
import os
import re
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from resources.lib import i18n
from resources.lib.client import build_opener
from resources.lib.constants import (
    DANMU_BUCKET_CAPACITY,
    DANMU_BUCKET_REFILL_SEC,
    DANMU_PREFIX,
    DANMU_STARTUP_BUDGET,
    USER_AGENT,
)
from resources.lib.errors import RateLimitError

_MAPPING_POSITIVE_TTL = 7 * 24 * 3600
_MAPPING_NEGATIVE_TTL = 30 * 60
_RAW_CACHE_TTL = 24 * 3600
_ASS_CANVAS_W = 1920
_ASS_CANVAS_H = 1080
_FIXED_DURATION = 4.5
_SCROLL_GAP_PX = 36.0
_DENSITY_MAP = {0: 3, 1: 6, 2: 12, 3: 0}


def _atomic_write_text(path, text):
    parent = os.path.dirname(path)
    os.makedirs(parent, exist_ok=True)
    tmp_path = None
    try:
        fd, tmp_path = tempfile.mkstemp(prefix=".tmp-", suffix=".tmp", dir=parent)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _read_json_file(path, default):
    if not path or not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, type(default)):
            return data
    except Exception:
        pass
    return default


def _write_json_file(path, data):
    _atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2))


class DanmuRateLimiter(object):
    """Token-bucket rate limiter (10 req capacity, 1 req per 6s refill) + 429 cooldown."""

    def __init__(self, capacity=DANMU_BUCKET_CAPACITY,
                 refill_seconds=DANMU_BUCKET_REFILL_SEC,
                 state_path=None, clock=None):
        self.capacity = float(capacity)
        self.refill_seconds = float(refill_seconds)
        self.state_path = state_path
        self._clock = clock or time.time
        self._tokens = float(capacity)
        self._last_refill = self._clock()
        self._cooldown_until = 0.0
        self._load()

    def _load(self):
        if not self.state_path:
            return
        data = _read_json_file(self.state_path, {})
        if not data:
            return
        try:
            self._tokens = min(self.capacity, max(0.0, float(data.get("tokens", self.capacity))))
            self._last_refill = float(data.get("last_refill", self._clock()))
            self._cooldown_until = float(data.get("cooldown_until", 0.0))
        except (ValueError, TypeError):
            pass

    def _save(self):
        if not self.state_path:
            return
        try:
            _write_json_file(self.state_path, {
                "tokens": self._tokens,
                "last_refill": self._last_refill,
                "cooldown_until": self._cooldown_until,
            })
        except Exception:
            pass

    def _refill(self):
        now = self._clock()
        elapsed = max(0.0, now - self._last_refill)
        if elapsed > 0 and self.refill_seconds > 0:
            added = elapsed / self.refill_seconds
            self._tokens = min(self.capacity, self._tokens + added)
            self._last_refill = now
        return now

    def remaining_tokens(self):
        now = self._refill()
        if now < self._cooldown_until:
            return 0.0
        return self._tokens

    def can_acquire(self):
        now = self._refill()
        if now < self._cooldown_until:
            return False
        return self._tokens >= 1.0

    def acquire(self):
        now = self._refill()
        if now < self._cooldown_until:
            return False
        if self._tokens < 1.0:
            return False
        self._tokens -= 1.0
        self._save()
        return True

    def record_429(self, retry_after=None):
        now = self._clock()
        wait = float(retry_after) if retry_after is not None else self.refill_seconds
        wait = max(self.refill_seconds, wait)
        self._tokens = 0.0
        self._last_refill = now
        self._cooldown_until = now + wait
        self._save()


def parse_danmu_payload(raw_bytes, content_type=""):
    """Parse raw Danmu JSON or Bilibili XML into normalized tuples.

    Returns list of (time_sec: float, mode: int, color_rgb: int, text: str).
    """
    if not raw_bytes:
        return []
    text = raw_bytes.decode("utf-8", errors="replace").lstrip("\ufeff \t\r\n")
    if not text:
        return []

    ct = (content_type or "").lower()
    if text.startswith("<") or "xml" in ct:
        return _parse_danmu_xml(text)
    return _parse_danmu_json(text)


def _parse_danmu_json(text):
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return []

    comments = data.get("comments") if isinstance(data, dict) else data
    if not isinstance(comments, list):
        return []

    out = []
    for item in comments:
        if isinstance(item, (list, tuple)) and len(item) >= 4:
            try:
                out.append((float(item[0]), int(item[1]), int(item[2]), str(item[3])))
            except (ValueError, TypeError):
                continue
            continue
        if not isinstance(item, dict):
            continue
        msg = str(item.get("m") or item.get("text") or "").strip()
        if not msg:
            continue
        p = str(item.get("p") or "")
        parts = p.split(",")
        try:
            t_sec = float(parts[0]) if len(parts) > 0 and parts[0] else float(item.get("time", 0.0))
            mode = int(parts[1]) if len(parts) > 1 and parts[1] else int(item.get("mode", 1))
            color = int(parts[2]) if len(parts) > 2 and parts[2] else int(item.get("color", 16777215))
        except (ValueError, TypeError):
            continue
        out.append((t_sec, mode, color, msg))
    return out


def _parse_danmu_xml(text):
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return []

    out = []
    for elem in root.findall(".//d"):
        msg = (elem.text or "").strip()
        if not msg:
            continue
        p = elem.get("p") or ""
        parts = p.split(",")
        if len(parts) < 4:
            continue
        try:
            t_sec = float(parts[0])
            mode = int(parts[1])
            color = int(parts[3])
        except (ValueError, TypeError):
            continue
        out.append((t_sec, mode, color, msg))
    return out


class DanmuClient(object):
    """Client for UHD forwarded Danmu API (/api/v1/danmu/{token}/...).

    REDLINES:
    - Path token authentication ONLY (no Authorization header).
    - Raw upstream JSON/XML responses (NO {ok, data} wrapper).
    - Enforces 10 req / 6s token bucket and 3-request startup budget.
    """

    def __init__(self, access_domain, token, cache_dir=None, verify_ssl=True,
                 timeout=8, rate_limiter=None, max_requests=DANMU_STARTUP_BUDGET):
        base = (access_domain or "").strip().rstrip("/")
        if base and "://" not in base:
            base = "https://" + base
        self.access_domain = base
        self.token = str(token or "")
        self.cache_dir = cache_dir or ""
        self.verify_ssl = bool(verify_ssl)
        self.timeout = min(int(timeout or 8), 8)
        self.max_requests = int(max_requests)
        self._requests_used = 0

        rl_path = (
            os.path.join(self.cache_dir, "danmu_ratelimit.json")
            if self.cache_dir
            else None
        )
        self.rate_limiter = rate_limiter or DanmuRateLimiter(state_path=rl_path)

    def reset_budget(self, max_requests=None):
        self._requests_used = 0
        if max_requests is not None:
            self.max_requests = int(max_requests)

    def _base_prefix(self):
        if not self.access_domain or not self.token:
            return ""
        return "%s%s/%s" % (
            self.access_domain,
            DANMU_PREFIX,
            urllib.parse.quote(self.token, safe=""),
        )

    def _request_raw(self, method, sub_path, params=None, body=None):
        if self._requests_used >= self.max_requests:
            raise RateLimitError("Danmu startup request budget exhausted")
        if not self.rate_limiter.acquire():
            raise RateLimitError("Danmu local rate limit active")

        prefix = self._base_prefix()
        if not prefix:
            return b"", ""

        rel = sub_path if sub_path.startswith("/") else "/" + sub_path
        url = prefix + rel
        if params:
            cleaned = [
                (k, str(v)) for k, v in params.items()
                if v is not None and v != ""
            ]
            if cleaned:
                url += "?" + urllib.parse.urlencode(cleaned)

        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json, application/xml, */*",
            "Accept-Encoding": "gzip",
        }
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"

        self._requests_used += 1
        req = urllib.request.Request(
            url, data=data, headers=headers, method=method.upper()
        )
        opener = build_opener(verify=self.verify_ssl)
        try:
            resp = opener.open(req, timeout=self.timeout)
            try:
                raw = resp.read()
                ct = resp.headers.get("Content-Type") or ""
                enc = (resp.headers.get("Content-Encoding") or "").lower()
            finally:
                resp.close()
            if "gzip" in enc or (len(raw) >= 2 and raw[:2] == b"\x1f\x8b"):
                try:
                    raw = gzip.decompress(raw)
                except Exception:
                    pass
            return raw, ct
        except urllib.error.HTTPError as exc:
            code = exc.code
            retry_after = None
            try:
                ra = exc.headers.get("Retry-After")
                if ra:
                    retry_after = float(ra)
            except Exception:
                pass
            try:
                exc.close()
            except Exception:
                pass
            if code == 429:
                self.rate_limiter.record_429(retry_after=retry_after)
                raise RateLimitError("Danmu API rate limited (429)", retry_after=retry_after)
            i18n.log("Danmu HTTP %s for %s" % (code, sub_path))
            return b"", ""
        except Exception as exc:
            i18n.log("Danmu request failed for %s: %s" % (sub_path, exc))
            return b"", ""

    def match(self, file_name, video_duration=0):
        body = {"fileName": str(file_name or "")}
        if video_duration and int(video_duration) > 0:
            body["videoDuration"] = int(video_duration)
        raw, _ct = self._request_raw("POST", "/api/v2/match", body=body)
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8", errors="replace"))
        except (ValueError, TypeError):
            return {}

    def search_anime(self, keyword):
        raw, _ct = self._request_raw(
            "GET", "/api/v2/search/anime", params={"keyword": str(keyword or "").strip()}
        )
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8", errors="replace"))
        except (ValueError, TypeError):
            return {}

    def search_episodes(self, keyword):
        raw, _ct = self._request_raw(
            "GET", "/api/v2/search/episodes", params={"anime": str(keyword or "").strip()}
        )
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8", errors="replace"))
        except (ValueError, TypeError):
            return {}

    def get_bangumi(self, anime_id):
        seg = urllib.parse.quote(str(anime_id), safe="")
        raw, _ct = self._request_raw("GET", "/api/v2/bangumi/%s" % seg)
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8", errors="replace"))
        except (ValueError, TypeError):
            return {}

    def get_comments(self, comment_id, use_cache=True):
        cid = str(comment_id or "").strip()
        if not cid:
            return []

        raw_cache_path = ""
        if self.cache_dir:
            raw_cache_path = os.path.join(self.cache_dir, "raw", "%s.json" % cid)
            if use_cache and os.path.exists(raw_cache_path):
                try:
                    age = time.time() - os.path.getmtime(raw_cache_path)
                    if age <= _RAW_CACHE_TTL:
                        cached = _read_json_file(raw_cache_path, [])
                        if isinstance(cached, list) and cached:
                            return [
                                (float(c[0]), int(c[1]), int(c[2]), str(c[3]))
                                for c in cached
                                if isinstance(c, (list, tuple)) and len(c) >= 4
                            ]
                except OSError:
                    pass

        seg = urllib.parse.quote(cid, safe="")
        raw, ct = self._request_raw("GET", "/api/v2/comment/%s" % seg)
        items = parse_danmu_payload(raw, content_type=ct)
        if items and raw_cache_path:
            try:
                _write_json_file(
                    raw_cache_path,
                    [[t, m, c, txt] for (t, m, c, txt) in items],
                )
            except Exception:
                pass
        return items

    def load_mappings(self):
        if not self.cache_dir:
            return {}
        return _read_json_file(os.path.join(self.cache_dir, "mappings.json"), {})

    def save_mapping(self, media_key, entry):
        if not self.cache_dir or not media_key:
            return
        mappings = self.load_mappings()
        rec = dict(entry)
        rec["updated_at"] = int(time.time())
        mappings[str(media_key)] = rec
        try:
            _write_json_file(os.path.join(self.cache_dir, "mappings.json"), mappings)
        except Exception as exc:
            i18n.log("Failed to save danmu mapping: %s" % exc)


# ----------------------------------------------------------------------
# Pure-stdlib Danmu -> ASS converter
# ----------------------------------------------------------------------

def rgb_int_to_ass_bgr(color_int):
    """Convert decimal RGB int (0xRRGGBB) to ASS BGR color tag (&HBBGGRR&)."""
    c = int(color_int) & 0xFFFFFF
    r = (c >> 16) & 0xFF
    g = (c >> 8) & 0xFF
    b = c & 0xFF
    return "&H%02X%02X%02X&" % (b, g, r)


def opacity_to_ass_alpha(opacity_pct):
    """Convert opacity percentage (0..100) to ASS alpha (&H00& opaque .. &HFF& hidden)."""
    pct = max(0, min(100, int(opacity_pct)))
    alpha = int(round((100 - pct) / 100.0 * 255.0))
    return "&H%02X&" % alpha


def sanitize_ass_text(text):
    """Escape characters that could break ASS override tags or line layout."""
    s = str(text or "")
    s = s.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    s = s.replace("{", "\uff5b").replace("}", "\uff5d").replace("\\", "\uff3c")
    return s.strip()


def estimate_text_width(text, font_size):
    """Estimate rendered pixel width without external font libraries."""
    width = 0.0
    for ch in text:
        width += 0.55 if ord(ch) < 128 else 1.0
    return width * float(font_size)


def format_ass_time(seconds):
    """Format seconds as ASS timestamp H:MM:SS.cc."""
    sec = max(0.0, float(seconds))
    total_cs = int(round(sec * 100.0))
    cs = total_cs % 100
    total_s = total_cs // 100
    s = total_s % 60
    total_m = total_s // 60
    m = total_m % 60
    h = total_m // 60
    return "%d:%02d:%02d.%02d" % (h, m, s, cs)


class DanmuConverter(object):
    """Converts normalized danmu tuples into ASS subtitle content."""

    def __init__(self, font_size=38, opacity=75, area=50, speed=10,
                 max_density=1, block_top=False, block_bottom=False,
                 bottom_margin=120, top_margin=20, font_name="Sans"):
        self.font_size = max(16, int(font_size))
        self.opacity = max(10, min(100, int(opacity)))
        area_val = float(area)
        self.area_ratio = area_val / 100.0 if area_val > 1.0 else area_val
        self.area_ratio = max(0.15, min(1.0, self.area_ratio))
        self.speed = max(3.0, float(speed))
        if isinstance(max_density, int) and max_density in _DENSITY_MAP:
            self.density_cap = _DENSITY_MAP[max_density]
        else:
            self.density_cap = max(0, int(max_density or 0))
        self.block_top = bool(block_top)
        self.block_bottom = bool(block_bottom)
        self.bottom_margin = max(0, int(bottom_margin))
        self.top_margin = max(0, int(top_margin))
        self.font_name = font_name or "Sans"

    def style_hash(self):
        sig = "%s|%s|%.2f|%.1f|%s|%s|%s|%s|%s" % (
            self.font_size,
            self.opacity,
            self.area_ratio,
            self.speed,
            self.density_cap,
            self.block_top,
            self.block_bottom,
            self.bottom_margin,
            self.font_name,
        )
        return hashlib.sha1(sig.encode("utf-8")).hexdigest()[:8]

    def build_header(self, extra_styles=None):
        alpha_byte = int(round((100 - self.opacity) / 100.0 * 255.0))
        primary_col = "&H%02XFFFFFF" % alpha_byte
        outline_col = "&H%02X000000" % alpha_byte
        lines = [
            "[Script Info]",
            "ScriptType: v4.00+",
            "PlayResX: %d" % _ASS_CANVAS_W,
            "PlayResY: %d" % _ASS_CANVAS_H,
            "WrapStyle: 2",
            "ScaledBorderAndShadow: yes",
            "",
            "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
            "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
            "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
            "Alignment, MarginL, MarginR, MarginV, Encoding",
            "Style: Danmu,%s,%d,%s,&H000000FF,%s,&H00000000,1,0,0,0,"
            "100,100,0,0,1,2,0,7,10,10,10,1"
            % (self.font_name, self.font_size, primary_col, outline_col),
        ]
        if extra_styles:
            lines.extend(extra_styles)
        lines.extend([
            "",
            "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        ])
        return "\n".join(lines)

    def build_events(self, comments):
        """Allocate collision-free tracks and return ASS Dialogue lines."""
        sorted_items = sorted(comments or [], key=lambda x: float(x[0]))
        line_h = max(16, int(self.font_size * 1.25))
        scroll_h = int(_ASS_CANVAS_H * self.area_ratio)
        num_scroll = max(1, (scroll_h - self.top_margin) // line_h)
        num_top = max(1, int(_ASS_CANVAS_H * 0.35) // line_h)
        num_bottom = max(1, int(_ASS_CANVAS_H * 0.30) // line_h)

        # Each scroll track stores (t_prev, w_prev, v_prev) or None
        scroll_tracks = [None] * num_scroll
        top_tracks = [0.0] * num_top
        bottom_tracks = [0.0] * num_bottom

        alpha_tag = opacity_to_ass_alpha(self.opacity)
        sec_counts = {}
        events = []

        for raw_item in sorted_items:
            t_start = float(raw_item[0])
            mode = int(raw_item[1])
            color_rgb = int(raw_item[2])
            text = sanitize_ass_text(raw_item[3])
            if not text or t_start < 0:
                continue

            if mode == 5 and self.block_top:
                continue
            if mode == 4 and self.block_bottom:
                continue

            if self.density_cap > 0:
                bucket = int(t_start)
                cnt = sec_counts.get(bucket, 0)
                if cnt >= self.density_cap:
                    continue
                sec_counts[bucket] = cnt + 1

            color_tag = rgb_int_to_ass_bgr(color_rgb)

            if mode == 5:
                # Top fixed danmu
                chosen = -1
                for k in range(num_top):
                    if t_start >= top_tracks[k]:
                        chosen = k
                        break
                if chosen < 0:
                    continue
                t_end = t_start + _FIXED_DURATION
                top_tracks[chosen] = t_end
                y = self.top_margin + chosen * line_h
                events.append(
                    "Dialogue: 0,%s,%s,Danmu,,0,0,0,,{\\an8\\pos(%d,%d)\\c%s\\alpha%s}%s"
                    % (
                        format_ass_time(t_start),
                        format_ass_time(t_end),
                        _ASS_CANVAS_W // 2,
                        y,
                        color_tag,
                        alpha_tag,
                        text,
                    )
                )
            elif mode == 4:
                # Bottom fixed danmu (above subtitle safe margin)
                chosen = -1
                for k in range(num_bottom):
                    if t_start >= bottom_tracks[k]:
                        chosen = k
                        break
                if chosen < 0:
                    continue
                t_end = t_start + _FIXED_DURATION
                bottom_tracks[chosen] = t_end
                y = _ASS_CANVAS_H - self.bottom_margin - chosen * line_h
                if y < line_h:
                    continue
                events.append(
                    "Dialogue: 0,%s,%s,Danmu,,0,0,0,,{\\an2\\pos(%d,%d)\\c%s\\alpha%s}%s"
                    % (
                        format_ass_time(t_start),
                        format_ass_time(t_end),
                        _ASS_CANVAS_W // 2,
                        y,
                        color_tag,
                        alpha_tag,
                        text,
                    )
                )
            else:
                # Scrolling danmu (modes 1, 2, 3, etc.)
                w_cur = estimate_text_width(text, self.font_size)
                v_cur = (_ASS_CANVAS_W + w_cur) / self.speed
                chosen = -1
                for k in range(num_scroll):
                    prev = scroll_tracks[k]
                    if prev is None:
                        chosen = k
                        break
                    t_prev, w_prev, v_prev = prev
                    # Condition 1: previous tail fully entered screen + gap
                    entry_ok = t_start >= t_prev + (w_prev + _SCROLL_GAP_PX) / v_prev
                    # Condition 2: current head does not overtake previous tail before exit
                    exit_ok = (t_start + _ASS_CANVAS_W / v_cur) >= (t_prev + self.speed)
                    if entry_ok and exit_ok:
                        chosen = k
                        break
                if chosen < 0:
                    continue
                scroll_tracks[chosen] = (t_start, w_cur, v_cur)
                t_end = t_start + self.speed
                y = self.top_margin + chosen * line_h + line_h // 2
                x_end = -int(round(w_cur)) - 20
                events.append(
                    "Dialogue: 0,%s,%s,Danmu,,0,0,0,,{\\an4\\move(%d,%d,%d,%d)\\c%s\\alpha%s}%s"
                    % (
                        format_ass_time(t_start),
                        format_ass_time(t_end),
                        _ASS_CANVAS_W,
                        y,
                        x_end,
                        y,
                        color_tag,
                        alpha_tag,
                        text,
                    )
                )
        return events

    def convert(self, comments, extra_styles=None, extra_events=None):
        """Build a complete ASS document string from danmu comments."""
        parts = [self.build_header(extra_styles=extra_styles)]
        parts.extend(self.build_events(comments))
        if extra_events:
            parts.extend(extra_events)
        return "\n".join(parts) + "\n"


# ----------------------------------------------------------------------
# Pure-stdlib SRT / VTT / ASS external subtitle merger
# ----------------------------------------------------------------------

_SRT_TIME_RE = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})"
)
_VTT_SHORT_TIME_RE = re.compile(
    r"(\d{2}):(\d{2})\.(\d{1,3})\s*-->\s*(\d{2}):(\d{2})\.(\d{1,3})"
)
_TAG_STRIP_RE = re.compile(r"</?(?:font|span|c|v|b|i|u)[^>]*>", re.IGNORECASE)

_SUBLANG_STYLE = (
    "Style: SubLang,Sans,52,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,"
    "0,0,0,0,100,100,0,0,1,2.5,1,2,40,40,36,1"
)


def _hms_ms_to_sec(h, m, s, ms):
    ms_str = str(ms).ljust(3, "0")[:3]
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms_str) / 1000.0


def _convert_inline_html_to_ass(text):
    out = re.sub(r"<i>", r"{\\i1}", text, flags=re.IGNORECASE)
    out = re.sub(r"</i>", r"{\\i0}", out, flags=re.IGNORECASE)
    out = re.sub(r"<b>", r"{\\b1}", out, flags=re.IGNORECASE)
    out = re.sub(r"</b>", r"{\\b0}", out, flags=re.IGNORECASE)
    out = re.sub(r"<u>", r"{\\u1}", out, flags=re.IGNORECASE)
    out = re.sub(r"</u>", r"{\\u0}", out, flags=re.IGNORECASE)
    out = _TAG_STRIP_RE.sub("", out)
    out = out.replace("\r\n", "\n").replace("\r", "\n")
    lines = [ln.strip() for ln in out.split("\n") if ln.strip()]
    return r"\N".join(lines)


class SubtitleMerger(object):
    """Merges an external text subtitle (SRT/VTT/ASS) with Danmu ASS into one .ass file."""

    def parse_srt_or_vtt(self, text):
        """Parse SRT or WebVTT text into Layer=1 SubLang Dialogue lines."""
        cleaned = (text or "").lstrip("\ufeff")
        blocks = re.split(r"\r?\n\r?\n+", cleaned)
        events = []
        for block in blocks:
            lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
            if not lines:
                continue
            if lines[0].upper().startswith("WEBVTT") or lines[0].upper().startswith("NOTE"):
                continue

            t_start = None
            t_end = None
            text_start_idx = 0
            for idx, ln in enumerate(lines):
                m = _SRT_TIME_RE.search(ln)
                if m:
                    t_start = _hms_ms_to_sec(m.group(1), m.group(2), m.group(3), m.group(4))
                    t_end = _hms_ms_to_sec(m.group(5), m.group(6), m.group(7), m.group(8))
                    text_start_idx = idx + 1
                    break
                m2 = _VTT_SHORT_TIME_RE.search(ln)
                if m2:
                    t_start = _hms_ms_to_sec(0, m2.group(1), m2.group(2), m2.group(3))
                    t_end = _hms_ms_to_sec(0, m2.group(4), m2.group(5), m2.group(6))
                    text_start_idx = idx + 1
                    break

            if t_start is None or t_end is None:
                continue
            body = _convert_inline_html_to_ass("\n".join(lines[text_start_idx:]))
            if not body:
                continue
            events.append(
                "Dialogue: 1,%s,%s,SubLang,,0,0,0,,%s"
                % (format_ass_time(t_start), format_ass_time(t_end), body)
            )
        return events

    def parse_ass_events(self, text):
        """Extract styles and Dialogue events from an existing ASS/SSA subtitle."""
        styles = []
        events = []
        in_styles = False
        in_events = False
        for raw_ln in (text or "").lstrip("\ufeff").splitlines():
            ln = raw_ln.strip()
            low = ln.lower()
            if low.startswith("["):
                in_styles = low in ("[v4+ styles]", "[v4 styles]")
                in_events = low == "[events]"
                continue
            if in_styles and low.startswith("style:"):
                # Avoid clashing with Danmu style name
                if not low.startswith("style: danmu,") and not low.startswith("style:danmu,"):
                    styles.append(ln)
            elif in_events and low.startswith("dialogue:"):
                # Elevate layer to at least 1 so language subtitles sit above danmu
                rest = ln[len("Dialogue:"):].lstrip()
                parts = rest.split(",", 1)
                if len(parts) == 2:
                    try:
                        layer = max(1, int(parts[0].strip()))
                    except ValueError:
                        layer = 1
                    events.append("Dialogue: %d,%s" % (layer, parts[1]))
                else:
                    events.append(ln)
        return styles, events

    def merge(self, danmu_ass_text, base_sub_path=None, base_sub_text=None,
              base_sub_format=None):
        """Merge external subtitle content into a Danmu ASS document string."""
        sub_text = base_sub_text
        sub_fmt = (base_sub_format or "").lower().lstrip(".")
        if sub_text is None and base_sub_path and os.path.exists(base_sub_path):
            with open(base_sub_path, "r", encoding="utf-8", errors="replace") as fh:
                sub_text = fh.read()
            if not sub_fmt:
                _, ext = os.path.splitext(base_sub_path)
                sub_fmt = ext.lower().lstrip(".")

        if not sub_text:
            return danmu_ass_text

        extra_styles = []
        extra_events = []
        if sub_fmt in ("ass", "ssa") or "[Events]" in sub_text:
            extra_styles, extra_events = self.parse_ass_events(sub_text)
        else:
            extra_styles = [_SUBLANG_STYLE]
            extra_events = self.parse_srt_or_vtt(sub_text)

        if not extra_events:
            return danmu_ass_text

        lines = danmu_ass_text.splitlines()
        out = []
        inserted_styles = False
        for ln in lines:
            if not inserted_styles and ln.strip().lower() == "[events]":
                if extra_styles:
                    out.extend(extra_styles)
                    out.append("")
                inserted_styles = True
            out.append(ln)
        out.extend(extra_events)
        return "\n".join(out) + "\n"


# ----------------------------------------------------------------------
# End-to-end Danmu match + fetch + ASS build orchestrator
# ----------------------------------------------------------------------

def _build_match_filename(title, episode_index=None, media_meta=None):
    meta = media_meta if isinstance(media_meta, dict) else {}
    clean_title = str(meta.get("series_title") or title or "").strip()
    season = meta.get("season_number")
    ep = episode_index if episode_index is not None else meta.get("episode_number")
    if ep is not None:
        ep_num = int(ep)
        if season is not None and int(season) == 0:
            return "%s SP%02d.mkv" % (clean_title, ep_num)
        s_num = int(season) if season is not None else 1
        return "%s S%02dE%02d.mkv" % (clean_title, s_num, ep_num)
    year = meta.get("release_year") or meta.get("year")
    if year:
        return "%s (%s).mkv" % (clean_title, year)
    return "%s.mkv" % clean_title


def _pick_episode_from_bangumi(bangumi_data, episode_index=None):
    bangumi = bangumi_data.get("bangumi") if isinstance(bangumi_data, dict) else None
    episodes = (
        (bangumi.get("episodes") if isinstance(bangumi, dict) else None)
        or (bangumi_data.get("episodes") if isinstance(bangumi_data, dict) else None)
        or []
    )
    if not episodes:
        return None
    if episode_index is None:
        return episodes[0]
    idx = int(episode_index)
    for ep in episodes:
        if not isinstance(ep, dict):
            continue
        ep_no = ep.get("episodeNumber")
        if ep_no is not None:
            try:
                if int(ep_no) == idx:
                    return ep
            except (ValueError, TypeError):
                pass
    if 1 <= idx <= len(episodes):
        return episodes[idx - 1]
    return episodes[0]


def fetch_and_build_danmu_ass(access_domain, token, cache_dir, title,
                              episode_index=None, media_meta=None,
                              base_sub_path=None, config=None):
    """Match, fetch, convert, and optionally merge Danmu into a local .ass file.

    Returns the path to the generated .ass file, or None on graceful degradation.
    """
    if not access_domain or not token or not title:
        return None

    cfg = config if isinstance(config, dict) else {}
    meta = media_meta if isinstance(media_meta, dict) else {}
    media_key = str(
        meta.get("media_key")
        or (
            "%s:%s" % (meta.get("item_type", "media"), meta.get("item_id"))
            if meta.get("item_id")
            else "%s#%s" % (title, episode_index or "")
        )
    )

    danmu_dir = os.path.join(cache_dir, "danmu") if cache_dir else tempfile.gettempdir()
    os.makedirs(danmu_dir, exist_ok=True)

    client = DanmuClient(
        access_domain=access_domain,
        token=token,
        cache_dir=danmu_dir,
        verify_ssl=cfg.get("verify_ssl", True),
        timeout=cfg.get("timeout", 8),
    )

    # 1. Check local mapping cache first
    mappings = client.load_mappings()
    existing = mappings.get(media_key)
    comment_id = ""
    now = time.time()
    if isinstance(existing, dict):
        if existing.get("disabled"):
            return None
        updated = float(existing.get("updated_at") or 0)
        pinned = bool(existing.get("pinned_by_user"))
        cid = str(existing.get("comment_id") or "")
        if cid and (pinned or (now - updated) <= _MAPPING_POSITIVE_TTL):
            comment_id = cid
        elif not cid and (now - updated) <= _MAPPING_NEGATIVE_TTL:
            return None

    # 2. Match cascade (capped by DanmuClient 3-request startup budget)
    if not comment_id:
        try:
            file_name = _build_match_filename(title, episode_index=episode_index, media_meta=meta)
            duration = int(meta.get("duration") or 0)
            match_res = client.match(file_name, video_duration=duration)
            matches = (
                match_res.get("matches") if isinstance(match_res, dict) else None
            ) or []
            if matches and isinstance(matches[0], dict) and matches[0].get("episodeId"):
                comment_id = str(matches[0]["episodeId"])
                client.save_mapping(media_key, {
                    "comment_id": comment_id,
                    "anime_id": str(matches[0].get("animeId") or ""),
                    "anime_title": str(matches[0].get("animeTitle") or title),
                    "episode_title": str(matches[0].get("episodeTitle") or ""),
                    "pinned_by_user": False,
                    "disabled": False,
                })
            else:
                # Fallback: search/anime -> bangumi/{animeId}
                search_kw = str(meta.get("series_title") or title).strip()
                search_res = client.search_anime(search_kw)
                animes = (
                    search_res.get("animes") if isinstance(search_res, dict) else None
                ) or []
                if animes and isinstance(animes[0], dict) and animes[0].get("animeId"):
                    anime_id = str(animes[0]["animeId"])
                    bangumi = client.get_bangumi(anime_id)
                    picked = _pick_episode_from_bangumi(bangumi, episode_index=episode_index)
                    if isinstance(picked, dict) and picked.get("episodeId"):
                        comment_id = str(picked["episodeId"])
                        client.save_mapping(media_key, {
                            "comment_id": comment_id,
                            "anime_id": anime_id,
                            "anime_title": str(animes[0].get("animeTitle") or title),
                            "episode_title": str(picked.get("episodeTitle") or ""),
                            "pinned_by_user": False,
                            "disabled": False,
                        })
        except RateLimitError as exc:
            i18n.log("Danmu match skipped due to rate limit: %s" % exc)
            return None
        except Exception as exc:
            i18n.log("Danmu match failed: %s" % exc)
            return None

    if not comment_id:
        client.save_mapping(media_key, {
            "comment_id": "",
            "pinned_by_user": False,
            "disabled": False,
        })
        return None

    # 3. Fetch comments (hits raw cache if fresh, else uses remaining budget)
    try:
        comments = client.get_comments(comment_id, use_cache=True)
    except RateLimitError as exc:
        i18n.log("Danmu comment fetch skipped due to rate limit: %s" % exc)
        return None
    except Exception as exc:
        i18n.log("Danmu comment fetch failed: %s" % exc)
        return None

    if not comments:
        return None

    # 4. Render ASS (+ optional external subtitle merge)
    converter = DanmuConverter(
        font_size=cfg.get("danmu_font_size", 38),
        opacity=cfg.get("danmu_opacity", 75),
        area=cfg.get("danmu_area", 50),
        speed=cfg.get("danmu_speed", 10),
        max_density=cfg.get("danmu_max_density", 1),
        block_top=cfg.get("danmu_block_top", False),
        block_bottom=cfg.get("danmu_block_bottom", False),
        bottom_margin=cfg.get("danmu_bottom_margin", 120),
    )

    sub_hash = "nosub"
    if base_sub_path and os.path.exists(base_sub_path):
        try:
            st = os.stat(base_sub_path)
            sub_sig = "%s|%s|%s" % (base_sub_path, st.st_size, int(st.st_mtime))
            sub_hash = hashlib.sha1(sub_sig.encode("utf-8")).hexdigest()[:8]
        except OSError:
            sub_hash = "sub"

    ass_name = "%s_%s_%s.ass" % (comment_id, sub_hash, converter.style_hash())
    ass_path = os.path.join(danmu_dir, "ass", ass_name)
    if os.path.exists(ass_path):
        return ass_path

    ass_text = converter.convert(comments)
    if base_sub_path and os.path.exists(base_sub_path):
        merger = SubtitleMerger()
        ass_text = merger.merge(ass_text, base_sub_path=base_sub_path)

    _atomic_write_text(ass_path, ass_text)
    return ass_path
