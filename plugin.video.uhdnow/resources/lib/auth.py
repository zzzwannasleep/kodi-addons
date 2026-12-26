# -*- coding: utf-8 -*-
"""Dual authentication flows (password & one-time 8-digit login code) and session helpers."""
import re

from resources.lib import config, i18n, state
from resources.lib.constants import API_PREFIX
from resources.lib.errors import AuthError, BadRequestError

_CODE_RE = re.compile(r"^[0-9]{8}$")


def sanitize_login_code(raw_code):
    """Strip whitespace/hyphens from a login code while preserving leading zeros."""
    cleaned = re.sub(r"[\s-]+", "", str(raw_code or ""))
    if not _CODE_RE.match(cleaned):
        raise BadRequestError(
            "Login code must be an 8-digit number (keep leading zeros)",
            status_code=400,
            error_code="invalid_login_code",
        )
    return cleaned


def login_password(client, username, password):
    """Authenticate with username and media client password."""
    user = (username or "").strip()
    pwd = password or ""
    if not user or not pwd:
        raise BadRequestError(
            "Username and password are required",
            status_code=400,
            error_code="missing_credentials",
        )

    base = config.get_bootstrap_domain() or client.access_domain
    data = client.post(
        "%s/login" % API_PREFIX,
        body={"username": user, "password": pwd},
        auth=False,
        retry=False,
        base_url=base,
    )
    if not isinstance(data, dict) or not data.get("token"):
        raise AuthError("Login response missing token", status_code=401)

    token = str(data["token"])
    expires_at = data.get("expires_at")
    client.token = token
    state.set_token(
        token,
        user_info={"username": user},
        expires_at=expires_at,
        auth_mode="password",
        bootstrap_url=base,
    )
    i18n.log("Password login succeeded for user=%s" % user)
    return data


def login_code(client, code):
    """Authenticate with a one-time 8-digit login code.

    REDLINE: One-time login codes are consumed immediately on verification.
    This call MUST NOT auto-retry on non-429 errors (retry=False is enforced).
    """
    clean_code = sanitize_login_code(code)
    base = config.get_bootstrap_domain() or client.access_domain
    data = client.post(
        "%s/login/code" % API_PREFIX,
        body={"code": clean_code},
        auth=False,
        retry=False,
        base_url=base,
    )
    if not isinstance(data, dict) or not data.get("token"):
        raise AuthError("Login code response missing token", status_code=401)

    token = str(data["token"])
    expires_at = data.get("expires_at")
    client.token = token
    state.set_token(
        token,
        expires_at=expires_at,
        auth_mode="code",
        bootstrap_url=base,
    )
    i18n.log("Login code exchange succeeded")
    return data


def logout(client):
    """Revoke current session on server and clear local token on 200 or 401."""
    if not client.token:
        state.clear_token()
        return True

    try:
        client.post("%s/logout" % API_PREFIX, auth=True, retry=False)
    except AuthError:
        # Token already revoked/expired on server; clear locally as well.
        client.token = ""
        state.clear_token()
        return True

    client.token = ""
    state.clear_token()
    i18n.log("Logout succeeded and local token cleared")
    return True


def ensure_authenticated(client):
    """Ensure the client has a usable token, re-logging in if password is configured."""
    tok = client.token or state.get_token()
    if tok:
        client.token = tok
        return tok

    username = config.get_str("username", "").strip()
    password = config.get_str("password", "")
    if username and password:
        data = login_password(client, username, password)
        return str(data["token"])

    raise AuthError("Not authenticated", status_code=401)


def refresh_me(client):
    """Fetch library preferences, traffic, and subscription info and cache summary."""
    ensure_authenticated(client)
    library = client.get_me()
    traffic = None
    subscription = None
    try:
        traffic = client.get_traffic()
    except Exception as exc:
        i18n.log("Failed to fetch traffic info: %s" % exc)
    try:
        subscription = client.get_subscription()
    except Exception as exc:
        i18n.log("Failed to fetch subscription info: %s" % exc)

    summary = {
        "library": library,
        "traffic": traffic,
        "subscription": subscription,
    }
    user_info = state.get_user_info()
    user_info.update({
        "traffic": traffic,
        "subscription": subscription,
    })
    if isinstance(library, dict):
        prefs = library.get("preferences")
        if isinstance(prefs, dict) and prefs.get("mode"):
            user_info["default_mode"] = prefs["mode"]
    state.set_token(client.token, user_info=user_info)
    return summary
