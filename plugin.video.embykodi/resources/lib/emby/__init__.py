# -*- coding: utf-8 -*-
"""Unified Emby SDK facade bundling transport, auth, library, playback, and images."""

from .. import config, state
from ..constants import DEFAULT_TIMEOUT
from .auth import AuthService
from .images import ImageService
from .library import LibraryService
from .playback import PlaybackService
from .transport import EmbyTransport, clear_cache


class EmbyClient(object):
    """High-level Emby SDK client composing all domain services."""

    def __init__(
        self,
        server_url,
        token=None,
        user_id=None,
        device_id=None,
        verify_ssl=True,
        timeout=DEFAULT_TIMEOUT,
        abort_check=None,
    ):
        self.transport = EmbyTransport(
            server_url=server_url,
            token=token,
            user_id=user_id,
            device_id=device_id,
            verify_ssl=verify_ssl,
            timeout=timeout,
            abort_check=abort_check,
        )
        self.auth = AuthService(self.transport)
        self.library = LibraryService(self.transport, user_id=self.transport.user_id)
        self.playback = PlaybackService(self.transport, user_id=self.transport.user_id)
        self.images = ImageService(self.transport)

    @property
    def server_url(self):
        return self.transport.server_url

    @property
    def token(self):
        return self.transport.token

    @property
    def user_id(self):
        return self.transport.user_id

    def set_credentials(self, token, user_id):
        """Update active token and user_id across transport and bound services."""
        self.transport.token = token or None
        self.transport.user_id = str(user_id) if user_id else None
        self.library.user_id = self.transport.user_id or ""
        self.playback.user_id = self.transport.user_id or ""
        clear_cache()

    @classmethod
    def from_active_state(cls, abort_check=None):
        """Instantiate an EmbyClient from the active profile in servers.json (or settings)."""
        active = state.get_active_server()
        if active:
            server_url = active.get("url") or active.get("server") or config.get_server_url()
            token = active.get("token") or None
            user_id = active.get("user_id") or None
            verify_ssl = active.get("verify_ssl", config.get_verify_ssl())
            timeout = active.get("timeout", config.get_timeout())
        else:
            server_url = config.get_server_url()
            token = None
            user_id = None
            verify_ssl = config.get_verify_ssl()
            timeout = config.get_timeout()

        return cls(
            server_url=server_url,
            token=token,
            user_id=user_id,
            device_id=config.get_device_id(),
            verify_ssl=verify_ssl,
            timeout=timeout,
            abort_check=abort_check,
        )


__all__ = [
    "EmbyClient",
    "EmbyTransport",
    "AuthService",
    "LibraryService",
    "PlaybackService",
    "ImageService",
    "clear_cache",
]
