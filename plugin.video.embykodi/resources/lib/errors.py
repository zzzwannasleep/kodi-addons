# -*- coding: utf-8 -*-
"""Exception hierarchy for Emby-Ver.Kodi (feat.Lin)."""


class EmbyError(Exception):
    """Base exception for all Emby SDK and addon errors."""

    def __init__(self, message="", status=None, code=None, details=None):
        super(EmbyError, self).__init__(message)
        self.message = str(message) if message is not None else ""
        self.status = status
        self.code = code
        self.details = details


class AuthError(EmbyError):
    """Raised on authentication or authorization failure (HTTP 401/403)."""


class NetworkError(EmbyError):
    """Raised on connection, timeout, DNS, TLS, or blocked-redirect failures."""


class ServerError(EmbyError):
    """Raised on non-auth HTTP 4xx/5xx responses or malformed server payloads."""
