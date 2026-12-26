# -*- coding: utf-8 -*-
"""Structured exception hierarchy for plugin.video.uhdnow."""


class UhdError(Exception):
    """Base error for all UHD native client failures."""

    def __init__(self, message="", status_code=None, error_code=None, payload=None):
        super(UhdError, self).__init__(message)
        self.message = message or ""
        self.status_code = status_code
        self.error_code = error_code
        self.payload = payload

    def __str__(self):
        if self.status_code is not None and self.error_code:
            return "[%s/%s] %s" % (self.status_code, self.error_code, self.message)
        if self.status_code is not None:
            return "[%s] %s" % (self.status_code, self.message)
        return self.message


class AuthError(UhdError):
    """Authentication failure or expired token (HTTP 401)."""


class ForbiddenError(UhdError):
    """Permission, subscription, or quota restriction (HTTP 403).

    NEVER clear the cached auth token when handling this error.
    """


class RateLimitError(UhdError):
    """Rate limit exceeded (HTTP 429)."""

    def __init__(self, message="", status_code=429, error_code=None,
                 payload=None, retry_after=None):
        super(RateLimitError, self).__init__(
            message=message,
            status_code=status_code,
            error_code=error_code,
            payload=payload,
        )
        self.retry_after = retry_after


class NetworkError(UhdError):
    """Transport, DNS, TLS, timeout, or upstream 5xx error."""


class DomainError(UhdError):
    """Access/delivery domain configuration or resolution failure."""


class BadRequestError(UhdError):
    """Invalid request parameters or payload (HTTP 400)."""


class NotFoundError(UhdError):
    """Requested resource or domain does not exist (HTTP 404)."""


class ConflictError(UhdError):
    """Resource conflict such as device session limit reached (HTTP 409)."""
