# -*- coding: utf-8 -*-
"""Shared constants and tick conversion utilities for Emby-Ver.Kodi (feat.Lin)."""

ADDON_ID = "plugin.video.embykodi"
CLIENT_NAME = "Emby-Ver.Kodi (feat.Lin)"
CLIENT_VERSION = "2.0.0"
DEVICE_NAME = "Kodi"

TICKS_PER_SECOND = 10000000

PLAY_SESSION_PROP = "embykodi.active_session"
REOPEN_DETAIL_PROP = "embykodi.reopen_detail"

DEFAULT_TIMEOUT = 15
SHUTDOWN_TIMEOUT = 4
DEFAULT_MAX_BITRATE_BPS = 140000000

DEFAULT_LIST_FIELDS = (
    "Overview,Genres,ProductionYear,CommunityRating,OfficialRating,"
    "RunTimeTicks,PremiereDate,ChildCount,RecursiveItemCount"
)

DETAIL_ITEM_FIELDS = (
    "MediaSources,MediaStreams,Chapters,Overview,Genres,ProductionYear,"
    "CommunityRating,OfficialRating,RunTimeTicks,People,Studios,Taglines,"
    "ProviderIds,PremiereDate,ChildCount,RecursiveItemCount,ParentId,"
    "SeriesId,SeasonId"
)

SKIPPED_COLLECTION_TYPES = frozenset(
    ("music", "books", "audiobooks", "photos", "playlists")
)

GRAPHIC_SUBTITLE_CODECS = frozenset(
    (
        "pgssub",
        "pgs",
        "hdmv_pgs_subtitle",
        "dvdsub",
        "dvd_subtitle",
        "vobsub",
        "dvbsub",
        "dvb_subtitle",
        "xsub",
        "s_hdmv/pgs",
    )
)

SUBTITLE_EXT_MAP = {
    "subrip": "srt",
    "srt": "srt",
    "ass": "ass",
    "ssa": "ssa",
    "webvtt": "vtt",
    "vtt": "vtt",
    "sub": "sub",
    "smi": "smi",
    "sami": "smi",
    "ttml": "ttml",
}


def ticks_to_seconds(ticks):
    """Convert Emby 100-nanosecond ticks to float seconds."""
    if ticks is None:
        return 0.0
    try:
        val = float(ticks)
    except (TypeError, ValueError):
        return 0.0
    if val <= 0.0:
        return 0.0
    return val / float(TICKS_PER_SECOND)


def seconds_to_ticks(seconds):
    """Convert seconds (int or float) to integer Emby ticks."""
    if seconds is None:
        return 0
    try:
        val = float(seconds)
    except (TypeError, ValueError):
        return 0
    if val <= 0.0:
        return 0
    return int(round(val * TICKS_PER_SECOND))
