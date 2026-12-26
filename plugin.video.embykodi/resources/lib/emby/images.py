# -*- coding: utf-8 -*-
"""Emby media image URL builder and Kodi ListItem artwork resolver."""

from .. import config
from .transport import quote_segment


class ImageService(object):
    """Generates Kodi-safe Emby image URLs with cache tags and TLS pipe suffix."""

    def __init__(self, transport, quality=None):
        self.transport = transport
        self.quality = quality

    def _quality(self):
        if self.quality is not None:
            return max(40, min(100, int(self.quality)))
        return config.get_image_quality()

    def _build(self, item_id, image_type, tag=None, index=None, max_width=None, quality=None):
        if not item_id:
            return ""
        path = "/Items/{0}/Images/{1}".format(
            quote_segment(item_id),
            quote_segment(image_type),
        )
        if index is not None:
            path = "{0}/{1}".format(path, int(index))

        q = self._quality() if quality is None else max(40, min(100, int(quality)))
        params = {"Quality": q}
        if tag:
            params["Tag"] = str(tag)
        if max_width:
            params["MaxWidth"] = int(max_width)

        return self.transport.build_url(
            path,
            params=params,
            for_kodi=True,
            include_token=False,
        )

    def primary(self, item_id, tag=None, max_width=360, quality=None):
        """Build Primary (poster / episode still) image URL."""
        return self._build(item_id, "Primary", tag=tag, max_width=max_width, quality=quality)

    def backdrop(self, item_id, tag=None, index=0, max_width=1280, quality=None):
        """Build Backdrop (fanart) image URL."""
        return self._build(
            item_id, "Backdrop", tag=tag, index=index, max_width=max_width, quality=quality
        )

    def thumb(self, item_id, tag=None, max_width=480, quality=None):
        """Build Thumb (16:9 landscape) image URL."""
        return self._build(item_id, "Thumb", tag=tag, max_width=max_width, quality=quality)

    def logo(self, item_id, tag=None, max_width=600, quality=None):
        """Build Logo (clearlogo) image URL."""
        return self._build(item_id, "Logo", tag=tag, max_width=max_width, quality=quality)

    def banner(self, item_id, tag=None, max_width=800, quality=None):
        """Build Banner image URL."""
        return self._build(item_id, "Banner", tag=tag, max_width=max_width, quality=quality)

    def item_art_dict(self, item, list_mode=False):
        """Build a Kodi ListItem.setArt() dictionary from an Emby BaseItemDto.

        When `list_mode=True`, uses compact dimensions/quality and skips heavy
        optional art (`banner`, `clearlogo`, extra `landscape`) so 50-item
        directories don't saturate Kodi's TextureCache.
        """
        if not isinstance(item, dict):
            return {}

        item_id = item.get("Id")
        if not item_id:
            return {}

        item_type = str(item.get("Type") or "")
        tags = item.get("ImageTags") if isinstance(item.get("ImageTags"), dict) else {}
        backdrop_tags = (
            item.get("BackdropImageTags")
            if isinstance(item.get("BackdropImageTags"), list)
            else []
        )

        poster_w = 300 if list_mode else 360
        poster_q = 75 if list_mode else None
        ep_still_w = 400 if list_mode else 480
        fanart_w = 960 if list_mode else 1280
        fanart_q = 70 if list_mode else None

        art = {}

        # Primary / Poster / Thumb handling
        if item_type == "Episode":
            if tags.get("Primary"):
                ep_still = self.primary(
                    item_id, tag=tags.get("Primary"), max_width=ep_still_w, quality=poster_q
                )
                art["thumb"] = ep_still
                art["landscape"] = ep_still
            series_id = item.get("SeriesId") or item.get("ParentId")
            series_primary_tag = item.get("SeriesPrimaryImageTag")
            if series_id and series_primary_tag:
                art["poster"] = self.primary(
                    series_id, tag=series_primary_tag, max_width=poster_w, quality=poster_q
                )
            elif art.get("thumb"):
                art["poster"] = art["thumb"]
        else:
            if tags.get("Primary"):
                poster_url = self.primary(
                    item_id, tag=tags.get("Primary"), max_width=poster_w, quality=poster_q
                )
                art["poster"] = poster_url
                art["thumb"] = poster_url
            elif item.get("ParentPrimaryImageItemId") and item.get("ParentPrimaryImageTag"):
                poster_url = self.primary(
                    item.get("ParentPrimaryImageItemId"),
                    tag=item.get("ParentPrimaryImageTag"),
                    max_width=poster_w,
                    quality=poster_q,
                )
                art["poster"] = poster_url
                art["thumb"] = poster_url

        # Fanart / Backdrop
        if backdrop_tags:
            art["fanart"] = self.backdrop(
                item_id, tag=backdrop_tags[0], index=0, max_width=fanart_w, quality=fanart_q
            )
        elif (
            item.get("ParentBackdropItemId")
            and isinstance(item.get("ParentBackdropImageTags"), list)
            and item["ParentBackdropImageTags"]
        ):
            art["fanart"] = self.backdrop(
                item.get("ParentBackdropItemId"),
                tag=item["ParentBackdropImageTags"][0],
                index=0,
                max_width=fanart_w,
                quality=fanart_q,
            )

        if list_mode:
            return art

        # Landscape / Thumb
        if tags.get("Thumb"):
            thumb_url = self.thumb(item_id, tag=tags.get("Thumb"), max_width=480)
            art["landscape"] = thumb_url
            if "thumb" not in art:
                art["thumb"] = thumb_url
        elif item.get("ParentThumbItemId") and item.get("ParentThumbImageTag"):
            thumb_url = self.thumb(
                item.get("ParentThumbItemId"),
                tag=item.get("ParentThumbImageTag"),
                max_width=480,
            )
            if "landscape" not in art:
                art["landscape"] = thumb_url
            if "thumb" not in art:
                art["thumb"] = thumb_url

        # Clearlogo
        if tags.get("Logo"):
            art["clearlogo"] = self.logo(item_id, tag=tags.get("Logo"), max_width=600)
        elif item.get("ParentLogoItemId") and item.get("ParentLogoImageTag"):
            art["clearlogo"] = self.logo(
                item.get("ParentLogoItemId"),
                tag=item.get("ParentLogoImageTag"),
                max_width=600,
            )

        # Banner
        if tags.get("Banner"):
            art["banner"] = self.banner(item_id, tag=tags.get("Banner"), max_width=800)

        return art
