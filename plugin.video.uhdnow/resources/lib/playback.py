# -*- coding: utf-8 -*-
"""Playback orchestration, 2-line multi-version picker, subtitle & danmu mounting."""

import json
import os
import re
import ssl
import time
import urllib.parse
import urllib.request
import uuid

import xbmc
import xbmcgui
import xbmcplugin
import xbmcvfs

from resources.lib import config
from resources.lib import constants
from resources.lib import danmu
from resources.lib import domains
from resources.lib import state
from resources.lib import stream_proxy
from resources.lib.catalog import default_fanart, default_icon
from resources.lib.errors import (
    AuthError,
    DomainError,
    ForbiddenError,
    NetworkError,
    RateLimitError,
    UhdError,
)
from resources.lib.i18n import L, log

SUB_LANG_PREFS = {
    0: ("zh-hans", "zh-cn", "chs", "sc", "zh", "chi", "zho"),
    1: ("zh-hant", "zh-tw", "zh-hk", "cht", "tc", "zh", "chi", "zho"),
    2: ("en", "eng", "en-us", "en-gb"),
    3: (),
}

TEXT_SUB_FORMATS = ("srt", "ass", "ssa", "vtt", "sub")


# ---------------------------------------------------------------------------
# Version formatting & scoring
# ---------------------------------------------------------------------------

def normalize_resolution_tier(asset):
    """Normalize a video asset's resolution into standard tiers (4320/2160/1440/1080/720/...)."""
    if not isinstance(asset, dict):
        return 0
    try:
        res = int(asset.get("resolution") or 0)
    except (TypeError, ValueError):
        res = 0
    try:
        height = int(asset.get("height") or 0)
    except (TypeError, ValueError):
        height = 0
    val = res if res > 0 else height
    if val >= 4320:
        return 4320
    if val >= 2160:
        return 2160
    if val >= 1440:
        return 1440
    if val >= 1080:
        return 1080
    if val >= 720:
        return 720
    return val if val > 0 else 0


def select_next_episode_version(videos, preferred_resolution=0):
    """Pick version matching preferred_resolution with highest bitrate; else highest res + bitrate."""
    if not videos:
        return None
    try:
        pref = int(preferred_resolution or 0)
    except (TypeError, ValueError):
        pref = 0

    def _bitrate_key(v):
        return (
            int(v.get("bit_rate") or 0),
            int(v.get("file_size") or 0),
            str(v.get("asset_id") or ""),
        )

    if pref > 0:
        same_res = [v for v in videos if normalize_resolution_tier(v) == pref]
        if same_res:
            return max(same_res, key=_bitrate_key)

    return max(
        videos,
        key=lambda v: (
            normalize_resolution_tier(v),
            int(v.get("bit_rate") or 0),
            int(v.get("file_size") or 0),
            str(v.get("asset_id") or ""),
        ),
    )


def format_resolution(asset):
    res = int(asset.get("resolution") or 0)
    height = int(asset.get("height") or 0)
    val = res if res > 0 else height
    if val >= 4320:
        return "8K"
    if val >= 2160:
        return "4K"
    if val > 0:
        return "%dp" % val
    return ""


def format_hdr(asset):
    dv = asset.get("dolby_vision")
    vrange = str(asset.get("video_range") or "").strip()
    transfer = str(asset.get("color_transfer") or "").lower()
    if isinstance(dv, dict) and (dv.get("rpu_present") or dv.get("profile")):
        prof = dv.get("profile")
        base = "DV P%s" % prof if prof is not None else "DV"
        if dv.get("bl_compat_id") == 1 or "hdr" in vrange.lower():
            return "%s/HDR10" % base
        return base
    if vrange and vrange.upper() != "SDR":
        if vrange.upper() == "HDR" and "arib-std-b67" in transfer:
            return "HLG"
        return vrange.upper()
    if "arib-std-b67" in transfer:
        return "HLG"
    if "smpte2084" in transfer:
        return "HDR10"
    return "SDR"


def map_kodi_hdr_type(asset):
    dv = asset.get("dolby_vision")
    if isinstance(dv, dict) and (dv.get("rpu_present") or dv.get("profile")):
        return "dolbyvision"
    transfer = str(asset.get("color_transfer") or "").lower()
    vrange = str(asset.get("video_range") or "").upper()
    if "arib-std-b67" in transfer or "hlg" in transfer:
        return "hlg"
    if "smpte2084" in transfer or "HDR" in vrange:
        return "hdr10"
    return ""


def format_video_codec(asset):
    enc = str(asset.get("encoding") or "").lower()
    mapping = {
        "hevc": "HEVC",
        "h265": "HEVC",
        "h264": "H.264",
        "avc": "H.264",
        "av1": "AV1",
        "vp9": "VP9",
        "mpeg2video": "MPEG2",
    }
    label = mapping.get(enc, enc.upper() if enc else "")
    bit_depth = int(asset.get("bit_depth") or 0)
    if label and bit_depth in (10, 12):
        label = "%s %dbit" % (label, bit_depth)
    return label


def map_kodi_video_codec(encoding):
    enc = str(encoding or "").lower()
    return {
        "hevc": "hevc",
        "h265": "hevc",
        "h264": "h264",
        "avc": "h264",
        "av1": "av1",
        "vp9": "vp9",
    }.get(enc, enc)


def _pick_primary_audio(audio_tracks):
    if not isinstance(audio_tracks, list) or not audio_tracks:
        return None
    for tr in audio_tracks:
        if isinstance(tr, dict) and tr.get("is_default"):
            return tr
    return audio_tracks[0] if isinstance(audio_tracks[0], dict) else None


def format_audio(asset):
    tr = _pick_primary_audio(asset.get("audio_tracks"))
    if not tr:
        return ""
    profile = str(tr.get("profile") or "").strip()
    codec = str(tr.get("codec_name") or "").lower()
    codec_map = {
        "truehd": "TrueHD",
        "eac3": "EAC3",
        "ac3": "AC3",
        "dts": "DTS",
        "aac": "AAC",
        "flac": "FLAC",
        "opus": "Opus",
    }
    name = profile or codec_map.get(codec, codec.upper())
    channels = int(tr.get("channels") or 0)
    ch_map = {8: "7.1", 6: "5.1", 2: "2.0", 1: "1.0"}
    ch_str = ch_map.get(channels, "%dch" % channels if channels > 0 else "")
    lang = str(tr.get("language") or "").strip()
    parts = [p for p in (name, ch_str, lang) if p]
    return " ".join(parts)


def format_file_size(num_bytes):
    try:
        size = float(num_bytes or 0)
    except (TypeError, ValueError):
        return ""
    if size <= 0:
        return ""
    gib = 1024.0 ** 3
    mib = 1024.0 ** 2
    if size >= gib:
        return "%.1f GB" % (size / gib)
    if size >= 10.0 * mib:
        return "%.0f MB" % (size / mib)
    return "%.1f MB" % (size / mib)


def format_version_lines(asset):
    """Return (line1, line2) for Kodi Dialog.select(..., useDetails=True)."""
    parts1 = [
        format_resolution(asset),
        format_hdr(asset),
        format_video_codec(asset),
        format_audio(asset),
        format_file_size(asset.get("file_size")),
        str(asset.get("container") or "").upper(),
    ]
    line1 = " · ".join([p for p in parts1 if p]) or str(asset.get("asset_id") or "")

    display_name = str(asset.get("display_name") or asset.get("name") or "")
    extra = []
    bit_rate = int(asset.get("bit_rate") or 0)
    if bit_rate > 0:
        extra.append("%.1f Mbps" % (bit_rate / 1000000.0))
    sub_tracks = asset.get("subtitle_tracks") or []
    if isinstance(sub_tracks, list) and sub_tracks:
        extra.append("SUB×%d" % len(sub_tracks))
    line2 = display_name
    if extra:
        line2 = "%s  [%s]" % (display_name, " · ".join(extra)) if display_name else " · ".join(extra)
    return line1, line2


def _is_hdr_or_dv(asset):
    return bool(map_kodi_hdr_type(asset))


def _sort_versions_for_display(videos):
    return sorted(
        videos,
        key=lambda a: (
            int(a.get("resolution") or a.get("height") or 0),
            int(a.get("bit_rate") or 0),
            int(a.get("file_size") or 0),
            str(a.get("asset_id") or ""),
        ),
        reverse=True,
    )


def _auto_select_version(videos):
    strategy = config.get_int("prefer_version", 0)
    prefer_sdr = config.get_bool("prefer_sdr_fallback", False)

    def score(asset):
        res = int(asset.get("resolution") or asset.get("height") or 0)
        br = int(asset.get("bit_rate") or 0)
        size = int(asset.get("file_size") or 0)
        sdr_bonus = 1 if (prefer_sdr and not _is_hdr_or_dv(asset)) else 0
        aid = str(asset.get("asset_id") or "")

        if strategy == 1:
            # Prefer 1080p (closest <= 1080, otherwise closest above)
            tier = 2 if res == 1080 else (1 if 0 < res < 1080 else 0)
            dist = -abs(res - 1080)
            return (sdr_bonus, tier, dist, br, aid)
        if strategy == 2:
            # Smallest file size
            inv_size = -size if size > 0 else -(10 ** 15)
            return (sdr_bonus, inv_size, -br, aid)
        # Default 0: highest quality (4K first)
        return (sdr_bonus, res, br, size, aid)

    return max(videos, key=score)


def choose_version(videos, ask=False, asset_id=None, preferred_resolution=0):
    """Select a VideoAsset according to explicit flags and user preferences."""
    if not videos:
        return None
    if asset_id:
        for v in videos:
            if str(v.get("asset_id") or "") == str(asset_id):
                return v
    if len(videos) == 1 and not ask:
        return videos[0]
    if not ask and preferred_resolution and int(preferred_resolution) > 0:
        return select_next_episode_version(videos, preferred_resolution=int(preferred_resolution))
    should_ask = ask or config.get_bool("ask_version", False)
    if not should_ask:
        return _auto_select_version(videos)

    ordered = _sort_versions_for_display(videos)
    items = []
    for v in ordered:
        line1, line2 = format_version_lines(v)
        li = xbmcgui.ListItem(label=line1, label2=line2)
        li.setArt({"icon": default_icon(), "thumb": default_icon()})
        items.append(li)

    idx = xbmcgui.Dialog().select(L(30440), items, useDetails=True)
    if idx < 0:
        return None
    return ordered[idx]


# ---------------------------------------------------------------------------
# Delivery URL, stream details, external subtitles & danmu
# ---------------------------------------------------------------------------

def build_kodi_stream_url(delivery_host, play_url, token, verify_ssl_flag):
    """Return (kodi_url_with_pipe, normalized_fingerprint)."""
    raw_url = urllib.parse.urljoin(
        delivery_host.rstrip("/") + "/",
        str(play_url or "").lstrip("/"),
    )
    parsed = urllib.parse.urlsplit(raw_url)
    fingerprint = "%s://%s%s" % (parsed.scheme, parsed.netloc, parsed.path)

    stream_url = raw_url
    if token and "token=" not in parsed.query:
        sep = "&" if parsed.query else "?"
        stream_url = "%s%stoken=%s" % (raw_url, sep, urllib.parse.quote(token, safe=""))

    pipe_parts = []
    if token:
        pipe_parts.append("Authorization=%s" % urllib.parse.quote(token, safe=""))
    pipe_parts.append("User-Agent=UHDNow-Kodi%2F1.0")
    pipe_parts.append("connection-timeout=30")
    pipe_parts.append("seekable=1")
    if not verify_ssl_flag:
        pipe_parts.append("verifypeer=false")
    return "%s|%s" % (stream_url, "&".join(pipe_parts)), fingerprint


def wrap_with_local_proxy(delivery_host, play_url, token, verify_ssl_flag, asset_id=""):
    """Register upstream URL with local HTTP/1.1 proxy if running, else fallback to direct URL.

    Returns (kodi_url, normalized_fingerprint, proxy_stream_id).
    """
    direct_url, fingerprint = build_kodi_stream_url(delivery_host, play_url, token, verify_ssl_flag)
    raw_url = urllib.parse.urljoin(
        delivery_host.rstrip("/") + "/",
        str(play_url or "").lstrip("/"),
    )
    reg = stream_proxy.register_stream(
        url=raw_url,
        token=token,
        verify_ssl=verify_ssl_flag,
        ua="UHDNow-Kodi/1.0",
        asset_id=asset_id,
    )
    if reg:
        proxy_url, stream_id = reg
        return proxy_url, fingerprint, stream_id
    return direct_url, fingerprint, ""


def _sort_subtitles_by_pref(subtitles):
    pref_idx = config.get_int("prefer_sub_lang", 0)
    prefs = SUB_LANG_PREFS.get(pref_idx, ())
    if not prefs:
        return list(subtitles)

    def rank(sub):
        langs = sub.get("languages") or []
        if isinstance(langs, str):
            langs = [langs]
        norm = [str(x).lower() for x in langs]
        for i, p in enumerate(prefs):
            if any(n == p or n.startswith(p + "-") for n in norm):
                return i
        return len(prefs) + 1

    return sorted(subtitles, key=rank)


def _safe_filename(name):
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(name or "sub")).strip("._")
    return cleaned[:48] or "sub"


def _download_subtitle(delivery_host, sub, token, dest_dir, idx, verify_ssl_flag):
    play_url = sub.get("play_url") or sub.get("download_url") or ""
    if not play_url:
        return None
    full_url = urllib.parse.urljoin(
        delivery_host.rstrip("/") + "/",
        str(play_url).lstrip("/"),
    )
    langs = sub.get("languages") or []
    lang = str(langs[0]) if isinstance(langs, list) and langs else "und"
    fmt = str(sub.get("format") or "srt").lower().lstrip(".")
    safe_name = _safe_filename(sub.get("display_name") or sub.get("name") or sub.get("asset_id"))
    filename = "%02d.%s.%s.%s" % (idx, _safe_filename(lang), safe_name, fmt)
    dest_path = os.path.join(dest_dir, filename)

    req = urllib.request.Request(full_url)
    if token:
        req.add_header("Authorization", token)
    req.add_header("User-Agent", "Kodi/21.0 (%s/1.0.0)" % constants.ADDON_ID)
    ctx = None
    if not verify_ssl_flag:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    try:
        with urllib.request.urlopen(req, timeout=8, context=ctx) as resp:
            data = resp.read(10 * 1024 * 1024 + 1)
            if len(data) > 10 * 1024 * 1024:
                # Too large for local staging; fallback to query-token URL
                sep = "&" if "?" in full_url else "?"
                fallback_url = "%s%stoken=%s" % (full_url, sep, urllib.parse.quote(token, safe=""))
                if not verify_ssl_flag:
                    fallback_url += "|verifypeer=false"
                return fallback_url
        os.makedirs(dest_dir, exist_ok=True)
        tmp_path = dest_path + ".tmp"
        with open(tmp_path, "wb") as fh:
            fh.write(data)
        os.replace(tmp_path, dest_path)
        return dest_path
    except Exception as exc:
        log("External subtitle download failed (%s): %s" % (filename, exc), xbmc.LOGWARNING)
        return None


def _apply_stream_details(tag, asset):
    width = int(asset.get("width") or 0)
    height = int(asset.get("height") or 0)
    if width <= 0 or height <= 0:
        res = int(asset.get("resolution") or 0)
        if res > 0:
            height = res
            width = int(round(res * 16.0 / 9.0))
    duration_sec = int(asset.get("duration") or 0)
    if width > 0 and height > 0:
        tag.addVideoStream(
            xbmc.VideoStreamDetail(
                width=width,
                height=height,
                aspect=(float(width) / float(height)) if height else 1.78,
                duration=duration_sec,
                codec=map_kodi_video_codec(asset.get("encoding")),
                hdrtype=map_kodi_hdr_type(asset),
            )
        )
    for tr in (asset.get("audio_tracks") or []):
        if not isinstance(tr, dict):
            continue
        codec = str(tr.get("codec_name") or "").lower()
        profile = str(tr.get("profile") or "").lower()
        if codec == "dts" and "hd ma" in profile:
            codec = "dtshd_ma"
        tag.addAudioStream(
            xbmc.AudioStreamDetail(
                channels=int(tr.get("channels") or 2),
                codec=codec,
                language=str(tr.get("language") or ""),
            )
        )
    for st in (asset.get("subtitle_tracks") or []):
        if not isinstance(st, dict):
            continue
        tag.addSubtitleStream(
            xbmc.SubtitleStreamDetail(language=str(st.get("language") or ""))
        )


def _resolve_delivery_host(client):
    domain_id = config.get_delivery_domain_id()
    host = domains.get_active_delivery_host(client, domain_id=domain_id or None)
    if not host:
        raise DomainError("Empty resolved delivery host")
    return host


def resolve_and_build_listitem(client, item_type, item_id, video_asset, subtitles=None, media_meta=None, resume_ms=0):
    """Resolve delivery host, mount subtitles/danmu, and return (ListItem, session_payload)."""
    delivery_host = _resolve_delivery_host(client)
    token = state.get_token() or ""
    verify_flag = config.verify_ssl()

    play_url = video_asset.get("play_url") or ""
    asset_id = str(video_asset.get("asset_id") or "")
    kodi_url, fingerprint, proxy_stream_id = wrap_with_local_proxy(
        delivery_host, play_url, token, verify_flag, asset_id=asset_id
    )

    media_meta = media_meta or {}
    title = media_meta.get("title") or video_asset.get("display_name") or item_id
    li = xbmcgui.ListItem(label=title, path=kodi_url)
    li.setContentLookup(False)
    li.setProperty("IsPlayable", "true")

    poster = media_meta.get("poster") or default_icon()
    fanart = media_meta.get("fanart") or default_fanart()
    li.setArt({"poster": poster, "thumb": poster, "icon": poster, "fanart": fanart})

    tag = li.getVideoInfoTag()
    tag.setMediaType("episode" if item_type == "episode" else "movie")
    tag.setTitle(title)
    duration_sec = int(video_asset.get("duration") or media_meta.get("duration") or 0)
    if duration_sec > 0:
        tag.setDuration(duration_sec)
    if resume_ms and int(resume_ms) > 0:
        tag.setResumePoint(int(resume_ms) / 1000.0, float(duration_sec))
    _apply_stream_details(tag, video_asset)

    # Stage external subtitles
    sub_paths = []
    primary_text_sub = None
    if config.get_bool("auto_ext_sub", True) and subtitles:
        ordered_subs = _sort_subtitles_by_pref(subtitles)
        temp_root = xbmcvfs.translatePath("special://temp/uhdnow_subs/%s" % _safe_filename(item_id))
        for idx, sub in enumerate(ordered_subs, start=1):
            local = _download_subtitle(delivery_host, sub, token, temp_root, idx, verify_flag)
            if local:
                sub_paths.append(local)
                fmt = str(sub.get("format") or "").lower().lstrip(".")
                if primary_text_sub is None and fmt in TEXT_SUB_FORMATS and os.path.isfile(local):
                    primary_text_sub = local

    # Optional native Danmu ASS generation (non-blocking on failure)
    if config.get_bool("danmu_enabled", True) and config.get_bool("danmu_auto_match", True):
        try:
            merge_path = primary_text_sub if config.get_bool("danmu_merge_sub", True) else None
            danmu_cfg = {
                "verify_ssl": verify_flag,
                "timeout": min(8, config.get_int("timeout", constants.DEFAULT_TIMEOUT)),
                "danmu_font_size": config.get_int("danmu_font_size", 38),
                "danmu_opacity": config.get_int("danmu_opacity", 75),
                "danmu_area": config.get_int("danmu_area", 50),
                "danmu_speed": config.get_int("danmu_speed", 10),
                "danmu_max_density": config.get_int("danmu_max_density", 1),
                "danmu_block_top": config.get_bool("danmu_block_top", False),
                "danmu_block_bottom": config.get_bool("danmu_block_bottom", False),
                "danmu_bottom_margin": config.get_int("danmu_bottom_margin", 120),
            }
            danmu_meta = dict(media_meta)
            danmu_meta["item_type"] = item_type
            danmu_meta["item_id"] = str(item_id)
            danmu_meta["duration"] = duration_sec
            ass_path = danmu.fetch_and_build_danmu_ass(
                access_domain=client.access_domain,
                token=token,
                cache_dir=config.cache_dir(),
                title=title,
                episode_index=media_meta.get("episode_number"),
                media_meta=danmu_meta,
                base_sub_path=merge_path,
                config=danmu_cfg,
            )
            if ass_path:
                # Put merged or standalone danmu first so Kodi activates it when desired
                sub_paths.insert(0, ass_path)
        except RateLimitError:
            xbmcgui.Dialog().notification("UHDNow", L(30807), xbmcgui.NOTIFICATION_INFO, 3000)
        except Exception as exc:
            log("Danmu skipped for %s/%s: %s" % (item_type, item_id, exc), xbmc.LOGWARNING)

    if sub_paths:
        li.setSubtitles(sub_paths)

    session_payload = {
        "schema": 1,
        "session_nonce": uuid.uuid4().hex,
        "item_type": item_type,
        "item_id": str(item_id),
        "media_id": str(video_asset.get("media_id") or media_meta.get("media_id") or item_id),
        "asset_id": str(video_asset.get("asset_id") or ""),
        "duration_sec": duration_sec,
        "stream_fingerprint": fingerprint,
        "proxy_stream_id": proxy_stream_id,
        "created_at": time.time(),
    }
    return li, session_payload


def _fail_play(handle, message=None, icon=xbmcgui.NOTIFICATION_WARNING):
    if message:
        xbmcgui.Dialog().notification("UHDNow", message, icon, 4000)
    xbmcplugin.setResolvedUrl(handle, False, xbmcgui.ListItem())


def route_play(handle, client, params):
    """Resolve movie or episode assets, pick version, stage session, and start playback."""
    item_type = params.get("item_type") or params.get("type") or "movie"
    item_id = params.get("item_id") or params.get("id") or ""
    media_id = params.get("media_id") or item_id
    ask = params.get("choose_version") == "1" or params.get("ask") == "1"
    explicit_asset_id = params.get("asset_id") or ""
    resume_ms = int(params.get("resume_ms") or 0)

    if not item_id:
        _fail_play(handle, L(30441))
        return

    try:
        if item_type == "episode":
            assets = client.get_episode_assets(item_id)
        else:
            assets = client.get_movie_assets(item_id)
    except AuthError:
        state.clear_token()
        _fail_play(handle, L(30802), xbmcgui.NOTIFICATION_ERROR)
        return
    except ForbiddenError as exc:
        _fail_play(handle, str(exc) or L(30803), xbmcgui.NOTIFICATION_ERROR)
        return
    except RateLimitError:
        _fail_play(handle, L(30806), xbmcgui.NOTIFICATION_WARNING)
        return
    except (NetworkError, UhdError) as exc:
        _fail_play(handle, L(30809, str(exc)), xbmcgui.NOTIFICATION_ERROR)
        return

    videos = (assets or {}).get("videos") or []
    subtitles = (assets or {}).get("subtitles") or []
    if not videos:
        _fail_play(handle, L(30441))
        return

    series_id = params.get("series_id") or (media_id if item_type == "episode" else "")
    pref_res = 0
    if item_type == "episode" and not ask and not explicit_asset_id:
        pref_res = state.get_series_pref_resolution(series_id)

    chosen = choose_version(
        videos,
        ask=ask,
        asset_id=explicit_asset_id or None,
        preferred_resolution=pref_res,
    )
    if chosen is None:
        # User cancelled version picker: fail silently
        _fail_play(handle, None)
        return

    if item_type == "episode":
        tier = normalize_resolution_tier(chosen)
        if tier > 0:
            state.save_series_pref_resolution(series_id, tier)

    media_meta = {"media_id": media_id, "title": params.get("title") or ""}
    try:
        li, session_payload = resolve_and_build_listitem(
            client=client,
            item_type=item_type,
            item_id=item_id,
            video_asset=chosen,
            subtitles=subtitles,
            media_meta=media_meta,
            resume_ms=resume_ms,
        )
    except AuthError:
        state.clear_token()
        _fail_play(handle, L(30802), xbmcgui.NOTIFICATION_ERROR)
        return
    except ForbiddenError as exc:
        _fail_play(handle, str(exc) or L(30803), xbmcgui.NOTIFICATION_ERROR)
        return
    except DomainError as exc:
        _fail_play(handle, str(exc) or L(30804), xbmcgui.NOTIFICATION_ERROR)
        return
    except (NetworkError, UhdError) as exc:
        _fail_play(handle, L(30809, str(exc)), xbmcgui.NOTIFICATION_ERROR)
        return

    # Write PLAY_SESSION_PROP to Home Window BEFORE setResolvedUrl to avoid race with onAVStarted
    xbmcgui.Window(10000).setProperty(
        constants.PLAY_SESSION_PROP,
        json.dumps(session_payload, separators=(",", ":")),
    )
    xbmcplugin.setResolvedUrl(handle, True, li)


def play_direct(client, item_type, item_id, media_id="", asset_id="", ask=False, title="", resume_ms=0, series_id=""):
    """Resolve assets and launch playback directly via xbmc.Player().play() (for Detail dialogs)."""
    if not item_id:
        xbmcgui.Dialog().notification("UHDNow", L(30441), xbmcgui.NOTIFICATION_WARNING, 4000)
        return False

    try:
        if item_type == "episode":
            assets = client.get_episode_assets(item_id)
        else:
            assets = client.get_movie_assets(item_id)
    except AuthError:
        state.clear_token()
        xbmcgui.Dialog().notification("UHDNow", L(30802), xbmcgui.NOTIFICATION_ERROR, 4000)
        return False
    except ForbiddenError as exc:
        xbmcgui.Dialog().notification("UHDNow", str(exc) or L(30803), xbmcgui.NOTIFICATION_ERROR, 4000)
        return False
    except RateLimitError:
        xbmcgui.Dialog().notification("UHDNow", L(30806), xbmcgui.NOTIFICATION_WARNING, 4000)
        return False
    except (NetworkError, UhdError) as exc:
        xbmcgui.Dialog().notification("UHDNow", L(30809, str(exc)), xbmcgui.NOTIFICATION_ERROR, 4000)
        return False

    videos = (assets or {}).get("videos") or []
    subtitles = (assets or {}).get("subtitles") or []
    if not videos:
        xbmcgui.Dialog().notification("UHDNow", L(30441), xbmcgui.NOTIFICATION_WARNING, 4000)
        return False

    eff_series_id = series_id or (media_id if item_type == "episode" else "")
    pref_res = 0
    if item_type == "episode" and not ask and not asset_id:
        pref_res = state.get_series_pref_resolution(eff_series_id)

    if asset_id:
        chosen = choose_version(videos, ask=False, asset_id=asset_id)
    elif ask:
        chosen = choose_version(videos, ask=True)
    elif item_type == "episode":
        chosen = select_next_episode_version(videos, preferred_resolution=pref_res)
    else:
        chosen = _auto_select_version(videos)
    if chosen is None:
        return False

    if item_type == "episode":
        tier = normalize_resolution_tier(chosen)
        if tier > 0:
            state.save_series_pref_resolution(eff_series_id, tier)

    media_meta = {"media_id": media_id or item_id, "title": title or ""}
    try:
        li, session_payload = resolve_and_build_listitem(
            client=client,
            item_type=item_type,
            item_id=item_id,
            video_asset=chosen,
            subtitles=subtitles,
            media_meta=media_meta,
            resume_ms=resume_ms,
        )
    except AuthError:
        state.clear_token()
        xbmcgui.Dialog().notification("UHDNow", L(30802), xbmcgui.NOTIFICATION_ERROR, 4000)
        return False
    except ForbiddenError as exc:
        xbmcgui.Dialog().notification("UHDNow", str(exc) or L(30803), xbmcgui.NOTIFICATION_ERROR, 4000)
        return False
    except DomainError as exc:
        xbmcgui.Dialog().notification("UHDNow", str(exc) or L(30804), xbmcgui.NOTIFICATION_ERROR, 4000)
        return False
    except (NetworkError, UhdError) as exc:
        xbmcgui.Dialog().notification("UHDNow", L(30809, str(exc)), xbmcgui.NOTIFICATION_ERROR, 4000)
        return False

    xbmcgui.Window(10000).setProperty(
        constants.PLAY_SESSION_PROP,
        json.dumps(session_payload, separators=(",", ":")),
    )
    kodi_url = li.getPath() if hasattr(li, "getPath") else getattr(li, "path", "")
    xbmc.Player().play(kodi_url, li)
    return True
