# -*- coding: utf-8 -*-
"""Playback negotiation, multi-version selection, subtitles, intro detection, and playstate reporting."""

import re
import uuid

from .. import config
from ..constants import (
    DEFAULT_MAX_BITRATE_BPS,
    GRAPHIC_SUBTITLE_CODECS,
    SHUTDOWN_TIMEOUT,
    SUBTITLE_EXT_MAP,
    ticks_to_seconds,
)
from ..errors import ServerError
from .transport import quote_segment

_INTRO_NAME_RE = re.compile(r"^(intro|opening|op|片头|片頭)$", re.IGNORECASE)
_CHINESE_LANGS = frozenset(("chi", "zho", "chs", "cht", "zh", "zh-cn", "zh-tw", "zh-hans", "zh-hant"))


def _safe_int(val, default=0):
    if val is None:
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _safe_str(val):
    if val is None:
        return ""
    return str(val).strip()


def _format_resolution(video_stream):
    width = _safe_int(video_stream.get("Width"))
    height = _safe_int(video_stream.get("Height"))
    if width >= 3800 or height >= 2100:
        return "4K"
    if width >= 2500 or height >= 1400:
        return "2K"
    if width >= 1900 or height >= 1000:
        return "1080p"
    if width >= 1200 or height >= 700:
        return "720p"
    if height > 0:
        return "{0}p".format(height)
    return "SD"


def _format_hdr(video_stream):
    range_type = _safe_str(video_stream.get("VideoRangeType")).upper()
    video_range = _safe_str(video_stream.get("VideoRange")).upper()
    transfer = _safe_str(video_stream.get("ColorTransfer")).lower()

    if "DOVI" in range_type:
        if "HDR10PLUS" in range_type:
            return "DoVi/HDR10+"
        if "HDR10" in range_type:
            return "DoVi/HDR10"
        return "DoVi"
    if "HDR10PLUS" in range_type:
        return "HDR10+"
    if "HDR10" in range_type:
        return "HDR10"
    if "HLG" in range_type or transfer == "arib-std-b67":
        return "HLG"
    if "HDR" in video_range or transfer == "smpte2084":
        return "HDR"
    return "SDR"


def _format_video_codec(video_stream):
    codec = _safe_str(video_stream.get("Codec")).upper()
    if codec == "H265":
        codec = "HEVC"
    elif codec == "H264":
        codec = "H.264"
    bit_depth = _safe_int(video_stream.get("BitDepth"))
    if codec and bit_depth >= 10:
        return "{0} {1}-bit".format(codec, bit_depth)
    return codec


def _format_audio_track(audio_stream):
    if not audio_stream:
        return ""
    codec = _safe_str(audio_stream.get("Codec")).upper()
    profile = _safe_str(audio_stream.get("Profile"))
    if codec == "TRUEHD" and "atmos" in profile.lower():
        codec = "TrueHD Atmos"
    elif codec == "EAC3" and "atmos" in profile.lower():
        codec = "DD+ Atmos"
    elif codec == "EAC3":
        codec = "DD+"
    elif codec == "AC3":
        codec = "DD"

    layout = _safe_str(audio_stream.get("ChannelLayout"))
    if not layout:
        channels = _safe_int(audio_stream.get("Channels"))
        if channels == 8:
            layout = "7.1"
        elif channels == 6:
            layout = "5.1"
        elif channels == 2:
            layout = "2.0"
        elif channels == 1:
            layout = "1.0"
        elif channels > 0:
            layout = "{0}ch".format(channels)
    return " ".join(p for p in (codec, layout) if p)


def _format_size(size_bytes):
    size = _safe_int(size_bytes)
    if size <= 0:
        return ""
    gib = float(1024 ** 3)
    mib = float(1024 ** 2)
    if size >= gib:
        return "{0:.1f} GB".format(size / gib)
    return "{0:.0f} MB".format(max(1.0, size / mib))


def _format_bitrate(bitrate_bps):
    bps = _safe_int(bitrate_bps)
    if bps <= 0:
        return ""
    return "{0:.1f} Mbps".format(bps / 1000000.0)


def extract_source_resolution_tier(source):
    """Return standardized vertical resolution tier (4320, 2160, 1440, 1080, 720, 480, etc.)."""
    if not isinstance(source, dict):
        return 0
    streams = source.get("MediaStreams")
    if not isinstance(streams, list):
        return 0
    video = next((s for s in streams if isinstance(s, dict) and s.get("Type") == "Video"), None)
    if not video:
        return 0
    width = _safe_int(video.get("Width"))
    height = _safe_int(video.get("Height"))
    if width >= 7600 or height >= 4200:
        return 4320
    if width >= 3800 or height >= 2100:
        return 2160
    if width >= 2500 or height >= 1400:
        return 1440
    if width >= 1900 or height >= 1000:
        return 1080
    if width >= 1200 or height >= 700:
        return 720
    if width >= 700 or height >= 450:
        return 480
    return height if height > 0 else 0


def select_version_by_resolution_fallback(sources, preferred_resolution=0):
    """Pick same-resolution highest-bitrate version, falling back to highest-res highest-bitrate."""
    valid = [s for s in (sources or []) if isinstance(s, dict)]
    if not valid:
        return None
    pref = _safe_int(preferred_resolution, 0)
    if pref > 0:
        matched = [s for s in valid if extract_source_resolution_tier(s) == pref]
        if matched:
            return max(
                matched,
                key=lambda s: (
                    _safe_int(s.get("Bitrate")),
                    _safe_int(s.get("Size")),
                    _safe_str(s.get("Id")),
                ),
            )
    return max(
        valid,
        key=lambda s: (
            extract_source_resolution_tier(s),
            _safe_int(s.get("Bitrate")),
            _safe_int(s.get("Size")),
            _safe_str(s.get("Id")),
        ),
    )


def _source_quality_key(source):
    streams = source.get("MediaStreams") if isinstance(source.get("MediaStreams"), list) else []
    video = next((s for s in streams if isinstance(s, dict) and s.get("Type") == "Video"), {})
    return (
        _safe_int(video.get("Width")),
        _safe_int(video.get("Height")),
        _safe_int(source.get("Bitrate")),
        _safe_int(source.get("Size")),
    )


class PlaybackService(object):
    """Handles Kodi DeviceProfile negotiation, stream resolution, subtitles, and playstate."""

    def __init__(self, transport, user_id):
        self.transport = transport
        self.user_id = str(user_id or "")

    def _uid(self):
        uid = self.user_id or self.transport.user_id or ""
        if not uid:
            raise ServerError("Emby user_id is required for playback requests")
        return uid

    def build_kodi_device_profile(self, max_bitrate=None, enable_transcoding=False):
        """Construct a Kodi 21 FFmpeg-accurate Dlna.DeviceProfile."""
        bitrate = _safe_int(max_bitrate, 0)
        if bitrate <= 0:
            bitrate = config.get_max_bitrate_bps() or DEFAULT_MAX_BITRATE_BPS

        profile = {
            "Name": "Emby-Ver.Kodi",
            "MaxStreamingBitrate": bitrate,
            "MaxStaticBitrate": bitrate,
            "MusicStreamingTranscodingBitrate": 384000,
            "DirectPlayProfiles": [
                {
                    "Type": "Video",
                    "Container": (
                        "mkv,mp4,m4v,mov,ts,m2ts,webm,avi,asf,wmv,flv,"
                        "ogv,mpg,mpeg,vob,iso"
                    ),
                    "VideoCodec": (
                        "h264,hevc,h265,av1,vp9,vp8,mpeg2video,mpeg4,vc1,msmpeg4v3"
                    ),
                    "AudioCodec": (
                        "aac,ac3,eac3,dts,dca,truehd,mlp,flac,opus,vorbis,"
                        "mp3,mp2,pcm_s16le,pcm_s24le,pcm_bluray,alac"
                    ),
                },
                {
                    "Type": "Audio",
                    "Container": "flac,mp3,aac,m4a,ogg,opus,wav,alac,ape,wv,dsf,dff",
                    "AudioCodec": (
                        "flac,mp3,aac,opus,vorbis,pcm_s16le,pcm_s24le,"
                        "alac,ape,wavpack,dsd_lsbf"
                    ),
                },
            ],
            "SubtitleProfiles": [
                {"Format": "srt", "Method": "External"},
                {"Format": "ass", "Method": "External"},
                {"Format": "ssa", "Method": "External"},
                {"Format": "vtt", "Method": "External"},
                {"Format": "sub", "Method": "External"},
                {"Format": "smi", "Method": "External"},
                {"Format": "pgssub", "Method": "Embed"},
                {"Format": "dvdsub", "Method": "Embed"},
                {"Format": "dvbsub", "Method": "Embed"},
                {"Format": "subrip", "Method": "Embed"},
            ],
        }

        if enable_transcoding:
            profile["TranscodingProfiles"] = [
                {
                    "Type": "Video",
                    "Container": "ts",
                    "Protocol": "hls",
                    "VideoCodec": "h264,hevc",
                    "AudioCodec": "aac,ac3,eac3,mp3",
                    "Context": "Streaming",
                    "MaxAudioChannels": "6",
                    "MinSegments": 2,
                    "SegmentLength": 6,
                    "BreakOnNonKeyFrames": True,
                    "CopyTimestamps": True,
                    "TranscodeSeekInfo": "Auto",
                    "ManifestSubtitles": "vtt",
                }
            ]
        return profile

    def get_playback_info(
        self,
        item_id,
        media_source_id=None,
        max_bitrate=None,
        audio_index=None,
        sub_index=None,
        start_time_ticks=0,
        enable_transcoding=None,
    ):
        """Negotiate playback options with POST /Items/{Id}/PlaybackInfo."""
        uid = self._uid()
        bitrate = _safe_int(max_bitrate, 0)
        if bitrate <= 0:
            bitrate = config.get_max_bitrate_bps() or DEFAULT_MAX_BITRATE_BPS
        transcode_flag = (
            config.get_enable_transcoding()
            if enable_transcoding is None
            else bool(enable_transcoding)
        )

        body = {
            "Id": str(item_id),
            "UserId": uid,
            "MaxStreamingBitrate": bitrate,
            "StartTimeTicks": max(0, _safe_int(start_time_ticks, 0)),
            "EnableDirectPlay": True,
            "EnableDirectStream": True,
            "EnableTranscoding": transcode_flag,
            "AllowVideoStreamCopy": True,
            "AllowAudioStreamCopy": True,
            "IsPlayback": True,
            "AutoOpenLiveStream": True,
            "DirectPlayProtocols": ["Http", "Https"],
            "DeviceProfile": self.build_kodi_device_profile(
                max_bitrate=bitrate,
                enable_transcoding=transcode_flag,
            ),
        }
        if media_source_id:
            body["MediaSourceId"] = str(media_source_id)
        if audio_index is not None:
            body["AudioStreamIndex"] = int(audio_index)
        if sub_index is not None:
            body["SubtitleStreamIndex"] = int(sub_index)

        path = "/Items/{0}/PlaybackInfo".format(quote_segment(item_id))
        data = self.transport.post(path, params={"UserId": uid}, body=body, retry=False)
        if not isinstance(data, dict):
            raise ServerError("Unexpected PlaybackInfo payload for {0}".format(item_id))
        return data

    def format_media_source_label(self, source):
        """Return a 2-line (line1, line2) display tuple for a MediaSourceInfo dict."""
        if not isinstance(source, dict):
            return ("Unknown source", "")

        streams = source.get("MediaStreams")
        if not isinstance(streams, list):
            streams = []

        video_stream = next(
            (s for s in streams if isinstance(s, dict) and s.get("Type") == "Video"),
            None,
        )
        audio_streams = [
            s for s in streams if isinstance(s, dict) and s.get("Type") == "Audio"
        ]
        primary_audio = next(
            (s for s in audio_streams if s.get("IsDefault")),
            audio_streams[0] if audio_streams else None,
        )

        line1_parts = []
        if video_stream:
            res_hdr = " ".join(
                p for p in (_format_resolution(video_stream), _format_hdr(video_stream)) if p
            )
            if res_hdr:
                line1_parts.append(res_hdr)
            vcodec = _format_video_codec(video_stream)
            if vcodec:
                line1_parts.append(vcodec)

        audio_desc = _format_audio_track(primary_audio)
        if audio_desc:
            line1_parts.append(audio_desc)

        size_str = _format_size(source.get("Size"))
        if size_str:
            line1_parts.append(size_str)

        line1 = " · ".join(line1_parts) if line1_parts else (_safe_str(source.get("Name")) or "Default")

        container = _safe_str(source.get("Container")).upper()
        bitrate_str = _format_bitrate(source.get("Bitrate"))
        name = _safe_str(source.get("Name"))
        line2_parts = [p for p in (container, bitrate_str, name) if p]
        line2 = " · ".join(line2_parts)
        return (line1, line2)

    def select_media_source(self, sources, auto_pick=False, picker_fn=None, prefer="highest"):
        """Select a MediaSourceInfo either automatically or via an interactive picker callback."""
        valid = [s for s in (sources or []) if isinstance(s, dict)]
        if not valid:
            return None
        if len(valid) == 1:
            return valid[0]

        if auto_pick or picker_fn is None:
            pref = (prefer or "highest").lower()
            if pref == "highest":
                return select_version_by_resolution_fallback(valid, preferred_resolution=0)
            if pref == "smallest":
                return min(
                    valid,
                    key=lambda s: (
                        _safe_int(s.get("Size"), 10 ** 15),
                        _safe_int(s.get("Bitrate"), 10 ** 15),
                    ),
                )
            return valid[0]

        labels = [self.format_media_source_label(s) for s in valid]
        chosen = picker_fn(valid, labels)
        if chosen is None:
            return None
        if isinstance(chosen, dict):
            return chosen
        if isinstance(chosen, int):
            if 0 <= chosen < len(valid):
                return valid[chosen]
            return None
        return None

    def extract_external_subtitles(self, item_id, source, allow_transcode_external=False):
        """Return prioritized Kodi-ready external text subtitle URLs (skipping embedded/graphic)."""
        if not isinstance(source, dict):
            return []
        streams = source.get("MediaStreams")
        if not isinstance(streams, list):
            return []

        msid = _safe_str(source.get("Id")) or str(item_id)
        candidates = []
        for pos, stream in enumerate(streams):
            if not isinstance(stream, dict):
                continue
            if stream.get("Type") != "Subtitle":
                continue

            is_external = stream.get("IsExternal") is True
            delivery_method = _safe_str(stream.get("DeliveryMethod"))
            if not is_external:
                if not (allow_transcode_external and delivery_method == "External"):
                    continue

            if stream.get("IsTextSubtitleStream") is False:
                continue

            codec = _safe_str(stream.get("Codec")).lower()
            if codec in GRAPHIC_SUBTITLE_CODECS:
                continue

            ext = SUBTITLE_EXT_MAP.get(codec, "srt")
            delivery_url = _safe_str(stream.get("DeliveryUrl"))
            if delivery_url:
                raw_url = delivery_url
            else:
                sub_index = stream.get("Index")
                if sub_index is None:
                    continue
                raw_url = "/Videos/{0}/{1}/Subtitles/{2}/Stream.{3}".format(
                    quote_segment(item_id),
                    quote_segment(msid),
                    quote_segment(sub_index),
                    quote_segment(ext),
                )

            kodi_url = self.transport.build_url(raw_url, for_kodi=True)
            lang = _safe_str(stream.get("Language")).lower()
            is_default = bool(stream.get("IsDefault"))
            is_zh = lang in _CHINESE_LANGS or lang.startswith("zh")
            candidates.append((0 if is_default else 1, 0 if is_zh else 1, pos, kodi_url))

        candidates.sort(key=lambda entry: (entry[0], entry[1], entry[2]))
        return [entry[3] for entry in candidates]

    def extract_intro_range(self, item_or_chapters):
        """Extract (intro_start_sec, intro_end_sec) from Emby markers or chapter names."""
        if isinstance(item_or_chapters, dict):
            chapters = item_or_chapters.get("Chapters")
        elif isinstance(item_or_chapters, list):
            chapters = item_or_chapters
        else:
            chapters = None

        if not isinstance(chapters, list) or not chapters:
            return None

        valid_chapters = [c for c in chapters if isinstance(c, dict)]
        if not valid_chapters:
            return None

        # Priority 1: Official Emby 4.8+ MarkerType (IntroStart / IntroEnd)
        intro_start = None
        intro_end = None
        for ch in valid_chapters:
            marker = _safe_str(ch.get("MarkerType")).lower()
            sec = ticks_to_seconds(ch.get("StartPositionTicks"))
            if marker == "introstart" and intro_start is None:
                intro_start = sec
            elif marker == "introend" and intro_end is None:
                intro_end = sec

        if intro_start is not None and intro_end is not None and intro_end > intro_start:
            return (intro_start, intro_end)

        # Priority 2: Chapter name heuristic with duration guardrail (15s..240s)
        for idx, ch in enumerate(valid_chapters):
            name = _safe_str(ch.get("Name"))
            if not name or not _INTRO_NAME_RE.match(name):
                continue
            start_sec = ticks_to_seconds(ch.get("StartPositionTicks"))
            if idx + 1 < len(valid_chapters):
                end_sec = ticks_to_seconds(valid_chapters[idx + 1].get("StartPositionTicks"))
                duration = end_sec - start_sec
                if 15.0 <= duration <= 240.0:
                    return (start_sec, end_sec)
        return None

    def resolve_stream(
        self,
        item_id,
        media_source_id=None,
        audio_index=None,
        sub_index=None,
        max_bitrate=None,
        enable_transcoding=None,
        item=None,
    ):
        """Resolve DirectPlay -> DirectStream -> HLS fallback and return playback descriptor."""
        bitrate_limit = _safe_int(max_bitrate, 0)
        transcode_enabled = (
            config.get_enable_transcoding()
            if enable_transcoding is None
            else bool(enable_transcoding)
        )

        pb_info = self.get_playback_info(
            item_id=item_id,
            media_source_id=media_source_id,
            max_bitrate=bitrate_limit if bitrate_limit > 0 else None,
            audio_index=audio_index,
            sub_index=sub_index,
            enable_transcoding=transcode_enabled,
        )

        play_session_id = _safe_str(pb_info.get("PlaySessionId")) or uuid.uuid4().hex
        sources = pb_info.get("MediaSources")
        if not isinstance(sources, list):
            sources = []

        selected = None
        if media_source_id:
            selected = next(
                (s for s in sources if isinstance(s, dict) and str(s.get("Id")) == str(media_source_id)),
                None,
            )
        if selected is None and sources:
            selected = next((s for s in sources if isinstance(s, dict)), None)

        play_method = "DirectPlay"
        raw_stream_url = ""
        resolved_msid = str(media_source_id or "")

        if selected is None:
            raw_stream_url = "/Videos/{0}/stream".format(quote_segment(item_id))
            stream_params = {"Static": True, "DeviceId": self.transport.device_id}
            if resolved_msid:
                stream_params["MediaSourceId"] = resolved_msid
            url = self.transport.build_url(raw_stream_url, params=stream_params, for_kodi=True)
        else:
            resolved_msid = _safe_str(selected.get("Id")) or resolved_msid or str(item_id)
            source_bitrate = _safe_int(selected.get("Bitrate"), 0)
            over_bitrate = bitrate_limit > 0 and source_bitrate > bitrate_limit
            direct_stream_url = _safe_str(selected.get("DirectStreamUrl"))
            transcoding_url = _safe_str(selected.get("TranscodingUrl"))
            container = _safe_str(selected.get("Container")).split(",")[0].strip().lower()
            supports_dp = bool(selected.get("SupportsDirectPlay"))
            supports_ds = bool(selected.get("SupportsDirectStream"))

            if over_bitrate and transcode_enabled and transcoding_url:
                play_method = "Transcode"
                url = self.transport.build_url(transcoding_url, for_kodi=True)
            elif direct_stream_url and not over_bitrate:
                play_method = "DirectPlay"
                url = self.transport.build_url(direct_stream_url, for_kodi=True)
            elif supports_dp and not over_bitrate:
                play_method = "DirectPlay"
                suffix = ".{0}".format(quote_segment(container)) if container else ""
                stream_params = {
                    "Static": True,
                    "MediaSourceId": resolved_msid,
                    "DeviceId": self.transport.device_id,
                    "PlaySessionId": play_session_id,
                }
                if audio_index is not None:
                    stream_params["AudioStreamIndex"] = int(audio_index)
                if sub_index is not None:
                    stream_params["SubtitleStreamIndex"] = int(sub_index)
                url = self.transport.build_url(
                    "/Videos/{0}/stream{1}".format(quote_segment(item_id), suffix),
                    params=stream_params,
                    for_kodi=True,
                )
            elif supports_ds and not over_bitrate:
                play_method = "DirectStream"
                stream_params = {
                    "Static": True,
                    "MediaSourceId": resolved_msid,
                    "DeviceId": self.transport.device_id,
                    "PlaySessionId": play_session_id,
                }
                if audio_index is not None:
                    stream_params["AudioStreamIndex"] = int(audio_index)
                if sub_index is not None:
                    stream_params["SubtitleStreamIndex"] = int(sub_index)
                url = self.transport.build_url(
                    "/Videos/{0}/stream".format(quote_segment(item_id)),
                    params=stream_params,
                    for_kodi=True,
                )
            elif transcode_enabled and transcoding_url:
                play_method = "Transcode"
                url = self.transport.build_url(transcoding_url, for_kodi=True)
            else:
                play_method = "DirectPlay"
                stream_params = {
                    "Static": True,
                    "MediaSourceId": resolved_msid,
                    "DeviceId": self.transport.device_id,
                }
                url = self.transport.build_url(
                    "/Videos/{0}/stream".format(quote_segment(item_id)),
                    params=stream_params,
                    for_kodi=True,
                )

        subtitles = self.extract_external_subtitles(
            item_id,
            selected,
            allow_transcode_external=(play_method == "Transcode"),
        )

        item_dict = item if isinstance(item, dict) else {}
        chapters = item_dict.get("Chapters") if isinstance(item_dict.get("Chapters"), list) else []
        if not chapters and isinstance(selected, dict) and isinstance(selected.get("Chapters"), list):
            chapters = selected.get("Chapters")

        intro_range = self.extract_intro_range(chapters)

        runtime_ticks = 0
        if isinstance(selected, dict) and selected.get("RunTimeTicks"):
            runtime_ticks = selected.get("RunTimeTicks")
        elif item_dict.get("RunTimeTicks"):
            runtime_ticks = item_dict.get("RunTimeTicks")

        user_data = item_dict.get("UserData") if isinstance(item_dict.get("UserData"), dict) else {}
        resume_ticks = user_data.get("PlaybackPositionTicks", 0)

        return {
            "url": url,
            "play_method": play_method,
            "play_session_id": play_session_id,
            "media_source_id": resolved_msid,
            "subtitles": subtitles,
            "chapters": chapters,
            "intro_range": intro_range,
            "duration_sec": ticks_to_seconds(runtime_ticks),
            "resume_sec": ticks_to_seconds(resume_ticks),
            "item_id": str(item_id),
        }

    def report_playing(self, payload):
        """Report playback start (POST /Sessions/Playing)."""
        return self.transport.post("/Sessions/Playing", body=dict(payload or {}), retry=False)

    def report_progress(self, payload):
        """Report playback progress/pause/seek (POST /Sessions/Playing/Progress)."""
        return self.transport.post("/Sessions/Playing/Progress", body=dict(payload or {}), retry=False)

    def report_stopped(self, payload, timeout=None):
        """Report playback stopped (POST /Sessions/Playing/Stopped)."""
        return self.transport.post(
            "/Sessions/Playing/Stopped",
            body=dict(payload or {}),
            timeout=timeout,
            retry=False,
        )

    def stop_active_encoding(self, play_session_id, timeout=SHUTDOWN_TIMEOUT):
        """Release active HLS transcoding session on server (DELETE /Videos/ActiveEncodings)."""
        if not play_session_id:
            return None
        params = {
            "DeviceId": self.transport.device_id,
            "PlaySessionId": str(play_session_id),
        }
        return self.transport.delete(
            "/Videos/ActiveEncodings",
            params=params,
            timeout=timeout,
            retry=False,
        )
