# -*- coding: utf-8 -*-
"""Backend-agnostic view models for the reusable Kodi UX Kit (`kodi_ux_kit`).

Designed so the exact same WindowXMLDialog detail pages, SmartViewManager, and
FilterBar can be reused cleanly across `plugin.video.embykodi` and
`plugin.video.uhdnow` without coupling UI components to any single backend.
"""
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class DetailVersion:
    """Selectable media version / stream variant."""
    version_id: str
    label: str
    sublabel: str = ""
    badges: List[str] = field(default_factory=list)
    bitrate: int = 0
    size_bytes: int = 0
    raw: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class DetailCast:
    """Cast or crew member shown in the detail page people row."""
    person_id: str
    name: str
    role: str = ""
    thumb: str = ""
    person_type: str = "Actor"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class DetailSeason:
    """Season tab entry for a TV series."""
    season_id: str
    season_number: int
    title: str
    episode_count: int = 0
    unplayed_count: int = 0
    poster: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class DetailEpisode:
    """Episode card entry inside a TV series detail dialog."""
    episode_id: str
    title: str
    season_number: int = 0
    episode_number: int = 0
    overview: str = ""
    thumb: str = ""
    runtime_sec: int = 0
    resume_sec: int = 0
    is_watched: bool = False
    rating: float = 0.0
    aired: str = ""
    badges: List[str] = field(default_factory=list)
    raw: Dict[str, Any] = field(default_factory=dict)

    @property
    def progress_pct(self) -> int:
        if self.is_watched:
            return 100
        if self.runtime_sec <= 0 or self.resume_sec <= 0:
            return 0
        pct = int((float(self.resume_sec) / float(self.runtime_sec)) * 100.0)
        return max(1, min(99, pct))

    @property
    def code_label(self) -> str:
        if self.season_number > 0 or self.episode_number > 0:
            return "S%02dE%02d" % (self.season_number, self.episode_number)
        return ""

    @property
    def runtime_label(self) -> str:
        if self.runtime_sec <= 0:
            return ""
        mins = max(1, int(round(self.runtime_sec / 60.0)))
        return "%dm" % mins

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class DetailMedia:
    """Unified Movie / TV Series detail model for WindowXMLDialog pages."""
    item_id: str
    media_type: str  # "movie" or "tvshow"
    title: str
    original_title: str = ""
    year: str = ""
    rating: float = 0.0
    mpaa: str = ""
    overview: str = ""
    tagline: str = ""
    poster: str = ""
    fanart: str = ""
    clearlogo: str = ""
    runtime_sec: int = 0
    resume_sec: int = 0
    is_favorite: bool = False
    is_watched: bool = False
    genres: List[str] = field(default_factory=list)
    studios: List[str] = field(default_factory=list)
    badges: List[str] = field(default_factory=list)
    versions: List[DetailVersion] = field(default_factory=list)
    cast: List[DetailCast] = field(default_factory=list)
    similar: List["DetailMedia"] = field(default_factory=list)
    seasons: List[DetailSeason] = field(default_factory=list)
    next_episode: Optional[DetailEpisode] = None
    raw: Dict[str, Any] = field(default_factory=dict)

    @property
    def runtime_label(self) -> str:
        if self.runtime_sec <= 0:
            return ""
        mins = max(1, int(round(self.runtime_sec / 60.0)))
        if mins >= 60:
            return "%dh %02dm" % (mins // 60, mins % 60)
        return "%dm" % mins

    @property
    def progress_pct(self) -> int:
        if self.is_watched:
            return 100
        if self.runtime_sec <= 0 or self.resume_sec <= 0:
            return 0
        return max(1, min(99, int((float(self.resume_sec) / float(self.runtime_sec)) * 100.0)))

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class DetailProvider(object):
    """Abstract adapter interface consumed by ShowDetailDialog & MovieDetailDialog."""

    def load_detail(self, item_id: str, media_type: str) -> DetailMedia:
        raise NotImplementedError

    def load_seasons(self, series_id: str) -> List[DetailSeason]:
        return []

    def load_episodes(self, series_id: str, season_id: str) -> List[DetailEpisode]:
        return []

    def load_similar(self, item_id: str, limit: int = 12) -> List[DetailMedia]:
        return []

    def load_versions(self, item_id: str, media_type: str = "movie") -> List[DetailVersion]:
        return []

    def toggle_favorite(self, item_id: str, current: bool) -> bool:
        return not current

    def toggle_watched(self, item_id: str, current: bool) -> bool:
        return not current
