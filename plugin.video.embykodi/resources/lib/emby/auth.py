# -*- coding: utf-8 -*-
"""Authentication and session validation service for Emby OpenAPI."""

from ..constants import SHUTDOWN_TIMEOUT
from ..errors import AuthError, EmbyError, ServerError
from .transport import quote_segment


class AuthService(object):
    """Wraps Emby UserService, SystemService, and SessionsService auth endpoints."""

    def __init__(self, transport):
        self.transport = transport

    def get_public_info(self):
        """Fetch unauthenticated public server metadata (GET /System/Info/Public)."""
        data = self.transport.get("/System/Info/Public", auth=False)
        if not isinstance(data, dict):
            raise ServerError("Unexpected /System/Info/Public payload")
        return data

    def get_public_users(self):
        """Fetch public user list when exposed by the server (GET /Users/Public)."""
        data = self.transport.get("/Users/Public", auth=False)
        if not isinstance(data, list):
            return []
        return [u for u in data if isinstance(u, dict)]

    def authenticate_by_name(self, username, password):
        """Authenticate with username and password (POST /Users/AuthenticateByName)."""
        payload = {
            "Username": str(username or ""),
            "Pw": str(password or ""),
        }
        data = self.transport.post(
            "/Users/AuthenticateByName",
            body=payload,
            auth=False,
            retry=False,
        )
        if not isinstance(data, dict):
            raise ServerError("Unexpected authentication response from Emby server")

        token = data.get("AccessToken")
        user = data.get("User") if isinstance(data.get("User"), dict) else {}
        user_id = user.get("Id")
        if not token or not user_id:
            raise AuthError("Authentication response missing AccessToken or User.Id", status=401)

        self.transport.token = str(token)
        self.transport.user_id = str(user_id)
        return data

    def logout(self):
        """Terminate the active Emby session (POST /Sessions/Logout) and clear token."""
        if not self.transport.token:
            return True
        try:
            self.transport.post(
                "/Sessions/Logout",
                auth=True,
                timeout=SHUTDOWN_TIMEOUT,
                retry=False,
            )
        except EmbyError:
            pass
        finally:
            self.transport.token = None
        return True

    def validate_session(self):
        """Verify that the current token and user session are still accepted by Emby."""
        if not self.transport.token:
            return False
        path = (
            "/Users/{0}".format(quote_segment(self.transport.user_id))
            if self.transport.user_id
            else "/System/Info"
        )
        try:
            data = self.transport.get(path, auth=True, retry=False)
            return isinstance(data, dict)
        except AuthError:
            return False
