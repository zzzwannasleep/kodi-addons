# -*- coding: utf-8 -*-
"""Library browsing, filtering, search, and user-state service for Emby OpenAPI."""

from ..constants import DEFAULT_LIST_FIELDS, DETAIL_ITEM_FIELDS, SKIPPED_COLLECTION_TYPES
from ..errors import ServerError
from .transport import quote_segment


def _extract_items_list(data):
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict):
        items = data.get("Items")
        if isinstance(items, list):
            return [item for item in items if isinstance(item, dict)]
    return []


def _extract_query_result(data):
    items = _extract_items_list(data)
    total = len(items)
    if isinstance(data, dict):
        raw_total = data.get("TotalRecordCount")
        if isinstance(raw_total, int) and raw_total >= len(items):
            total = raw_total
    return {"Items": items, "TotalRecordCount": total}


class LibraryService(object):
    """Wraps Emby Views, Items, TV Shows, Filters, Search, and UserLibrary endpoints."""

    def __init__(self, transport, user_id):
        self.transport = transport
        self.user_id = str(user_id or "")

    def _uid(self):
        uid = self.user_id or self.transport.user_id or ""
        if not uid:
            raise ServerError("Emby user_id is required for library requests")
        return quote_segment(uid)

    def get_user_views(self, include_external_content=None, include_all_types=False):
        """Return user media library views (GET /Users/{UserId}/Views)."""
        params = {}
        if include_external_content is not None:
            params["IncludeExternalContent"] = bool(include_external_content)
        data = self.transport.get("/Users/{0}/Views".format(self._uid()), params=params)
        items = _extract_items_list(data)
        if include_all_types:
            return items
        return [
            view
            for view in items
            if str(view.get("CollectionType") or "").lower() not in SKIPPED_COLLECTION_TYPES
        ]

    def get_items(
        self,
        parent_id=None,
        include_item_types=None,
        recursive=True,
        sort_by="SortName",
        sort_order="Ascending",
        filters=None,
        genres=None,
        years=None,
        tags=None,
        studios=None,
        person_ids=None,
        start_index=0,
        limit=50,
        search_term=None,
        name_starts_with=None,
        name_less_than=None,
        fields=None,
    ):
        """Query library items with multi-dimensional filters and pagination."""
        params = {
            "Recursive": bool(recursive),
            "StartIndex": max(0, int(start_index or 0)),
            "Limit": max(1, int(limit or 50)),
            "SortBy": sort_by or "SortName",
            "SortOrder": sort_order or "Ascending",
            "Fields": fields if fields is not None else DEFAULT_LIST_FIELDS,
            "EnableImages": True,
            "EnableUserData": True,
            "ImageTypeLimit": 1,
        }
        if parent_id:
            params["ParentId"] = str(parent_id)
        if include_item_types:
            params["IncludeItemTypes"] = include_item_types
        if filters:
            params["Filters"] = filters
        if genres:
            params["Genres"] = genres
        if years:
            params["Years"] = years
        if tags:
            params["Tags"] = tags
        if studios:
            params["Studios"] = studios
        if person_ids:
            params["PersonIds"] = person_ids
        if search_term:
            params["SearchTerm"] = str(search_term)
        if name_starts_with:
            params["NameStartsWith"] = str(name_starts_with)
        if name_less_than:
            params["NameLessThan"] = str(name_less_than)

        data = self.transport.get("/Users/{0}/Items".format(self._uid()), params=params)
        return _extract_query_result(data)

    def get_item(self, item_id, fields=None):
        """Fetch full metadata for a single item (GET /Users/{UserId}/Items/{Id})."""
        params = {
            "Fields": fields if fields is not None else DETAIL_ITEM_FIELDS,
            "EnableImages": True,
            "EnableUserData": True,
        }
        path = "/Users/{0}/Items/{1}".format(self._uid(), quote_segment(item_id))
        data = self.transport.get(path, params=params)
        if not isinstance(data, dict):
            raise ServerError("Unexpected item detail payload for {0}".format(item_id))
        return data

    def get_resume(self, limit=24, media_types="Video", parent_id=None):
        """Fetch continue-watching items (GET /Users/{UserId}/Items/Resume)."""
        params = {
            "Limit": max(1, int(limit or 24)),
            "MediaTypes": media_types or "Video",
            "Recursive": True,
            "Fields": DEFAULT_LIST_FIELDS,
            "EnableImages": True,
            "EnableUserData": True,
        }
        if parent_id:
            params["ParentId"] = str(parent_id)
        data = self.transport.get("/Users/{0}/Items/Resume".format(self._uid()), params=params)
        return _extract_items_list(data)

    def get_next_up(self, limit=24, series_id=None, parent_id=None):
        """Fetch next-up episodes (GET /Shows/NextUp)."""
        params = {
            "UserId": self.user_id or self.transport.user_id,
            "Limit": max(1, int(limit or 24)),
            "Fields": DEFAULT_LIST_FIELDS,
            "EnableImages": True,
            "EnableUserData": True,
        }
        if series_id:
            params["SeriesId"] = str(series_id)
        if parent_id:
            params["ParentId"] = str(parent_id)
        data = self.transport.get("/Shows/NextUp", params=params)
        return _extract_items_list(data)

    def get_latest(self, parent_id=None, limit=24, include_item_types=None):
        """Fetch recently added items (GET /Users/{UserId}/Items/Latest - bare list)."""
        params = {
            "Limit": max(1, int(limit or 24)),
            "Fields": DEFAULT_LIST_FIELDS,
            "EnableImages": True,
            "EnableUserData": True,
        }
        if parent_id:
            params["ParentId"] = str(parent_id)
        if include_item_types:
            params["IncludeItemTypes"] = include_item_types
        data = self.transport.get("/Users/{0}/Items/Latest".format(self._uid()), params=params)
        return _extract_items_list(data)

    def get_seasons(self, series_id):
        """Fetch seasons for a TV series (GET /Shows/{Id}/Seasons)."""
        params = {
            "UserId": self.user_id or self.transport.user_id,
            "Fields": DEFAULT_LIST_FIELDS,
            "EnableImages": True,
            "EnableUserData": True,
        }
        path = "/Shows/{0}/Seasons".format(quote_segment(series_id))
        data = self.transport.get(path, params=params)
        return _extract_items_list(data)

    def get_episodes(self, series_id, season_id=None, start_index=0, limit=200):
        """Fetch episodes for a TV series or season (GET /Shows/{Id}/Episodes)."""
        params = {
            "UserId": self.user_id or self.transport.user_id,
            "StartIndex": max(0, int(start_index or 0)),
            "Limit": max(1, int(limit or 200)),
            "Fields": DEFAULT_LIST_FIELDS,
            "EnableImages": True,
            "EnableUserData": True,
        }
        if season_id:
            params["SeasonId"] = str(season_id)
        path = "/Shows/{0}/Episodes".format(quote_segment(series_id))
        data = self.transport.get(path, params=params)
        return _extract_query_result(data)

    def get_similar(self, item_id, limit=12):
        """Fetch similar items (GET /Items/{Id}/Similar)."""
        params = {
            "UserId": self.user_id or self.transport.user_id,
            "Limit": max(1, int(limit or 12)),
            "Fields": DEFAULT_LIST_FIELDS,
            "EnableImages": True,
            "EnableUserData": True,
        }
        path = "/Items/{0}/Similar".format(quote_segment(item_id))
        data = self.transport.get(path, params=params)
        return _extract_items_list(data)

    def get_genres(self, parent_id=None):
        """Fetch genres for a library or globally (GET /Genres with /Items/Filters2 fallback)."""
        params = {
            "UserId": self.user_id or self.transport.user_id,
            "SortBy": "SortName",
            "SortOrder": "Ascending",
            "Recursive": True,
        }
        if parent_id:
            params["ParentId"] = str(parent_id)
        try:
            data = self.transport.get("/Genres", params=params)
            items = _extract_items_list(data)
            if items:
                return items
        except ServerError:
            pass
        fallback_params = {
            "UserId": self.user_id or self.transport.user_id,
            "Recursive": True,
        }
        if parent_id:
            fallback_params["ParentId"] = str(parent_id)
        for endpoint in ("/Items/Filters2", "/Items/Filters"):
            try:
                filt = self.transport.get(endpoint, params=fallback_params)
            except ServerError:
                continue
            if isinstance(filt, dict) and isinstance(filt.get("Genres"), list):
                out = []
                for g in filt["Genres"]:
                    if isinstance(g, dict) and g.get("Name"):
                        out.append({"Name": str(g["Name"]), "Id": str(g.get("Id") or g["Name"])})
                    elif isinstance(g, str) and g.strip():
                        out.append({"Name": g.strip(), "Id": g.strip()})
                if out:
                    return out
        return []

    def get_years(self, parent_id=None):
        """Fetch available production years via GET /Years with Filters2/Filters fallback, sorted descending."""
        params = {
            "UserId": self.user_id or self.transport.user_id,
            "Recursive": True,
        }
        if parent_id:
            params["ParentId"] = str(parent_id)

        years = []
        try:
            data = self.transport.get("/Years", params=params)
            for item in _extract_items_list(data):
                name = item.get("Name")
                try:
                    years.append(int(name))
                except (TypeError, ValueError):
                    continue
        except ServerError:
            pass

        if not years:
            for endpoint in ("/Items/Filters2", "/Items/Filters"):
                try:
                    data = self.transport.get(endpoint, params=params)
                except ServerError:
                    continue
                if isinstance(data, dict) and isinstance(data.get("Years"), list):
                    for yr in data["Years"]:
                        val = yr.get("Name") if isinstance(yr, dict) else yr
                        try:
                            years.append(int(val))
                        except (TypeError, ValueError):
                            continue
                    if years:
                        break
        return sorted(set(years), reverse=True)

    def get_tags(self, parent_id=None):
        """Fetch available tags via GET /Tags with /Items/Filters2 and /Items/Filters fallbacks."""
        params = {
            "UserId": self.user_id or self.transport.user_id,
            "Recursive": True,
        }
        if parent_id:
            params["ParentId"] = str(parent_id)

        tags = []
        try:
            data = self.transport.get("/Tags", params=params)
            for item in _extract_items_list(data):
                if item.get("Name"):
                    tags.append(str(item["Name"]).strip())
        except ServerError:
            pass

        if not tags:
            for endpoint in ("/Items/Filters2", "/Items/Filters"):
                try:
                    data = self.transport.get(endpoint, params=params)
                except ServerError:
                    continue
                if isinstance(data, dict) and isinstance(data.get("Tags"), list):
                    for entry in data["Tags"]:
                        if isinstance(entry, dict) and entry.get("Name"):
                            tags.append(str(entry["Name"]).strip())
                        elif isinstance(entry, str) and entry.strip():
                            tags.append(entry.strip())
                    if tags:
                        break

        return sorted(set(t for t in tags if t))

    def search_hints(self, term, limit=30):
        """Search via GET /Search/Hints with automatic fallback to /Users/{UserId}/Items."""
        cleaned = (term or "").strip()
        if not cleaned:
            return []

        params = {
            "SearchTerm": cleaned,
            "UserId": self.user_id or self.transport.user_id,
            "IncludeMedia": True,
            "IncludePeople": False,
            "IncludeGenres": False,
            "IncludeStudios": False,
            "Limit": max(1, int(limit or 30)),
        }
        try:
            data = self.transport.get("/Search/Hints", params=params)
            if isinstance(data, dict):
                hints = data.get("SearchHints")
                if isinstance(hints, list) and hints:
                    return [h for h in hints if isinstance(h, dict)]
        except ServerError:
            pass

        result = self.get_items(
            search_term=cleaned,
            include_item_types="Movie,Series,Episode,Video,MusicVideo,BoxSet",
            recursive=True,
            limit=limit,
        )
        return result["Items"]

    def mark_favorite(self, item_id, is_fav):
        """Mark or unmark an item as favorite."""
        path = "/Users/{0}/FavoriteItems/{1}".format(self._uid(), quote_segment(item_id))
        if is_fav:
            return self.transport.post(path, retry=False)
        return self.transport.delete(path, retry=False)

    def mark_played(self, item_id, is_played):
        """Mark an item as played or unplayed."""
        path = "/Users/{0}/PlayedItems/{1}".format(self._uid(), quote_segment(item_id))
        if is_played:
            return self.transport.post(path, retry=False)
        return self.transport.delete(path, retry=False)
