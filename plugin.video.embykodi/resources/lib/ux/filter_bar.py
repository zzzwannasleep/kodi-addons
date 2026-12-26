# -*- coding: utf-8 -*-
"""Multi-facet FilterBar & FilterState for modern library browsing."""
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

try:
    import xbmcgui
except ImportError:
    xbmcgui = None

from ..i18n import L

# (emby_sort_by, string_id)
SORT_OPTIONS = (
    ("DateCreated", 30401),
    ("SortName", 30402),
    ("PremiereDate", 30403),
    ("CommunityRating", 30404),
    ("Runtime", 30405),
    ("Random", 30406),
)

WATCHED_OPTIONS = (
    ("", 30410),
    ("IsUnplayed", 30411),
    ("IsPlayed", 30412),
    ("IsFavorite", 30413),
)

AZ_LETTERS = ("", "#") + tuple(chr(c) for c in range(ord("A"), ord("Z") + 1))


@dataclass
class FilterState:
    """Serializable multi-facet filter & sort state for library routes."""
    genre: str = ""
    year: str = ""
    watched: str = ""  # "", "IsUnplayed", "IsPlayed", "IsFavorite"
    sort_by: str = "DateCreated"
    sort_order: str = "Descending"
    starts_with: str = ""

    @classmethod
    def from_params(cls, params: Dict[str, str], default_sort_idx: int = 0,
                    default_desc: bool = True) -> "FilterState":
        idx = max(0, min(len(SORT_OPTIONS) - 1, int(default_sort_idx)))
        default_sort = SORT_OPTIONS[idx][0]
        default_order = "Descending" if default_desc else "Ascending"
        return cls(
            genre=params.get("f_genre", ""),
            year=params.get("f_year", ""),
            watched=params.get("f_watched", ""),
            sort_by=params.get("f_sort", default_sort) or default_sort,
            sort_order=params.get("f_order", default_order) or default_order,
            starts_with=params.get("f_az", ""),
        )

    def to_params(self) -> Dict[str, str]:
        out = {
            "f_sort": self.sort_by,
            "f_order": self.sort_order,
        }
        if self.genre:
            out["f_genre"] = self.genre
        if self.year:
            out["f_year"] = self.year
        if self.watched:
            out["f_watched"] = self.watched
        if self.starts_with:
            out["f_az"] = self.starts_with
        return out

    def is_filtered(self) -> bool:
        return bool(self.genre or self.year or self.watched or self.starts_with)

    def reset_filters(self) -> None:
        self.genre = ""
        self.year = ""
        self.watched = ""
        self.starts_with = ""

    def sort_label(self) -> str:
        for key, sid in SORT_OPTIONS:
            if key == self.sort_by:
                return L(sid)
        return self.sort_by

    def watched_label(self) -> str:
        for key, sid in WATCHED_OPTIONS:
            if key == self.watched:
                return L(sid)
        return L(30410)

    def summary_label(self) -> str:
        parts = []  # type: List[str]
        if self.genre:
            parts.append(self.genre)
        if self.year:
            parts.append(self.year)
        if self.watched:
            parts.append(self.watched_label())
        if self.starts_with:
            parts.append(self.starts_with)
        filter_str = " · ".join(parts) if parts else L(30410)
        arrow = "↓" if self.sort_order == "Descending" else "↑"
        return L(30420, filter_str, "%s %s" % (self.sort_label(), arrow))

    def to_emby_query(self) -> Dict[str, str]:
        q = {
            "SortBy": self.sort_by,
            "SortOrder": self.sort_order,
        }
        if self.genre:
            q["Genres"] = self.genre
        if self.year:
            q["Years"] = self.year
        if self.watched:
            q["Filters"] = self.watched
        if self.starts_with:
            if self.starts_with == "#":
                q["NameLessThan"] = "A"
            else:
                q["NameStartsWith"] = self.starts_with
        return q


class FilterBar(object):
    """Interactive multi-facet filter & sort controller for Kodi libraries."""

    @staticmethod
    def open_dialog(
        current: FilterState,
        genres: Optional[List[str]] = None,
        years: Optional[List[str]] = None,
    ) -> Optional[FilterState]:
        """Open an interactive filter/sort menu. Returns updated FilterState or None."""
        state = FilterState(
            genre=current.genre,
            year=current.year,
            watched=current.watched,
            sort_by=current.sort_by,
            sort_order=current.sort_order,
            starts_with=current.starts_with,
        )
        genre_choices = sorted(set(str(g) for g in (genres or []) if g))
        year_choices = sorted(set(str(y) for y in (years or []) if y), reverse=True)
        dlg = xbmcgui.Dialog()

        while True:
            order_label = L(30415) if state.sort_order == "Descending" else L(30416)
            rows = [
                "%s: %s" % (L(30421), state.genre or L(30410)),
                "%s: %s" % (L(30422), state.year or L(30410)),
                "%s: %s" % (L(30423), state.watched_label()),
                "%s: %s" % (L(30424), state.starts_with or L(30410)),
                "%s: %s" % (L(30425), state.sort_label()),
                "%s: %s" % (L(30426), order_label),
                L(30427),
                "[B]%s[/B]" % L(30428),
            ]
            idx = dlg.select(L(30429), rows)
            if idx < 0:
                return None
            if idx == 0:
                opts = [L(30410)] + genre_choices
                sel = dlg.select(L(30421), opts)
                if sel == 0:
                    state.genre = ""
                elif sel > 0:
                    state.genre = genre_choices[sel - 1]
            elif idx == 1:
                opts = [L(30410)] + year_choices
                sel = dlg.select(L(30422), opts)
                if sel == 0:
                    state.year = ""
                elif sel > 0:
                    state.year = year_choices[sel - 1]
            elif idx == 2:
                opts = [L(sid) for _k, sid in WATCHED_OPTIONS]
                sel = dlg.select(L(30423), opts)
                if sel >= 0:
                    state.watched = WATCHED_OPTIONS[sel][0]
            elif idx == 3:
                opts = [L(30410)] + list(AZ_LETTERS[1:])
                sel = dlg.select(L(30424), opts)
                if sel == 0:
                    state.starts_with = ""
                elif sel > 0:
                    state.starts_with = AZ_LETTERS[sel]
            elif idx == 4:
                opts = [L(sid) for _k, sid in SORT_OPTIONS]
                sel = dlg.select(L(30425), opts)
                if sel >= 0:
                    state.sort_by = SORT_OPTIONS[sel][0]
            elif idx == 5:
                state.sort_order = (
                    "Ascending" if state.sort_order == "Descending" else "Descending"
                )
            elif idx == 6:
                state.reset_filters()
            elif idx == 7:
                return state
