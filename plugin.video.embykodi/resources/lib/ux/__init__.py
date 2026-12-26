# -*- coding: utf-8 -*-
"""Backend-agnostic Kodi UX Kit (`kodi_ux_kit`) for Emby-Ver.Kodi and reuse in other addons."""
from .models import (
    DetailCast,
    DetailEpisode,
    DetailMedia,
    DetailProvider,
    DetailSeason,
    DetailVersion,
)
from .smart_view import (
    CONTENT_BUCKETS,
    SmartViewManager,
    normalize_bucket,
    resolve_bucket_for_path,
)
from .filter_bar import FilterBar, FilterState
from .detail_dialog import MovieDetailDialog, ShowDetailDialog

__all__ = [
    "CONTENT_BUCKETS",
    "DetailCast",
    "DetailEpisode",
    "DetailMedia",
    "DetailProvider",
    "DetailSeason",
    "DetailVersion",
    "FilterBar",
    "FilterState",
    "MovieDetailDialog",
    "ShowDetailDialog",
    "SmartViewManager",
    "normalize_bucket",
    "resolve_bucket_for_path",
]
