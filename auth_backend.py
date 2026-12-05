import hashlib
import hmac
import json
import logging
import os
import secrets
import time
import uuid
from http.cookies import CookieError, SimpleCookie
from urllib.parse import urlencode

import azure.functions as func
import requests
from azure.cosmos import CosmosClient, PartitionKey
from azure.cosmos.exceptions import CosmosResourceNotFoundError
from werkzeug.security import check_password_hash, generate_password_hash

_client = None
_database = None
_containers = {}


def _container(name):
    global _client, _database

    if name not in _containers:
        connection_string = os.environ.get("COSMOS_CONNECTION_STRING")
        if not connection_string:
            raise RuntimeError("COSMOS_CONNECTION_STRING is required for authentication.")

        if _client is None:
            _client = CosmosClient.from_connection_string(connection_string)
            _database = _client.create_database_if_not_exists(
                id=os.environ.get("COSMOS_DATABASE", "dietdb")
            )

        options = {
            "id": name,
            "partition_key": PartitionKey(path="/id"),
        }
        if name == "sessions":
            options["default_ttl"] = -1

        _containers[name] = _database.create_container_if_not_exists(**options)

    return _containers[name]


def _users():
    return _container("users")


def _sessions():
    return _container("sessions")


def _json(body, status=200, cookie=None):
    headers = {"Cache-Control": "no-store"}
    if cookie:
        headers["Set-Cookie"] = cookie
    return func.HttpResponse(
        json.dumps(body),
        status_code=status,
        mimetype="application/json",
        headers=headers,
    )


def _redirect(url, cookie=None):
    headers = {"Location": url, "Cache-Control": "no-store"}
    if cookie:
        headers["Set-Cookie"] = cookie
    return func.HttpResponse(status_code=302, headers=headers)


def _cookie(name, value, max_age, same_site):
    secure = os.environ.get("AUTH_COOKIE_SECURE", "true").lower() == "true"
    if same_site.lower() == "none" and not secure:
        raise RuntimeError("SameSite=None cookies require Secure=true.")

    parts = [
        f"{name}={value}",
        "Path=/api",
        "HttpOnly",
        f"SameSite={same_site}",
        f"Max-Age={max_age}",
    ]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


def _request_cookie(req, name):
    cookie = SimpleCookie()
    try:
        cookie.load(req.headers.get("Cookie", ""))
    except CookieError:
        return None
    morsel = cookie.get(name)
    return morsel.value if morsel else None


def _allowed_origin(req):
    origin = (req.headers.get("Origin") or "").rstrip("/")
    if not origin:
        return False

    allowed = {
        item.strip().rstrip("/")
        for item in os.environ.get("AUTH_ALLOWED_ORIGINS", "").split(",")
        if item.strip()
    }
    frontend_url = os.environ.get("AUTH_FRONTEND_URL", "").rstrip("/")
    if frontend_url:
        allowed.add(frontend_url)
    return origin in allowed


def _body(req):
    try:
        value = req.get_json()
    except (ValueError, TypeError):
        return None
    return value if isinstance(value, dict) else None


def _find_user(field, value):
    query = f"SELECT TOP 1 * FROM c WHERE c.{field} = @value"
    matches = _users().query_items(
        query=query,
        parameters=[{"name": "@value", "value": value}],
        enable_cross_partition_query=True,
    )
    return next(iter(matches), None)


def _email(value):
    if not isinstance(value, str):
        return ""
    return value.strip().lower()


def _new_session(user_id):
    token = secrets.token_urlsafe(32)
    lifetime = int(os.environ.get("AUTH_SESSION_SECONDS", "604800"))
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()

    _sessions().create_item({
        "id": token_hash,
        "user_id": user_id,
        "expires_at": int(time.time()) + lifetime,
        "ttl": lifetime,
    })

    same_site = os.environ.get("AUTH_COOKIE_SAMESITE", "None")
    return _cookie("session", token, lifetime, same_site)


def current_user(req):
    token = _request_cookie(req, "session")
    if not token:
        return None

    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    try:
        session = _sessions().read_item(item=token_hash, partition_key=token_hash)
    except CosmosResourceNotFoundError:
        return None

    if int(session.get("expires_at", 0)) <= int(time.time()):
        try:
            _sessions().delete_item(item=token_hash, partition_key=token_hash)
        except CosmosResourceNotFoundError:
            pass
        return None

    try:
        return _users().read_item(
            item=session["user_id"],
            partition_key=session["user_id"],
        )
    except CosmosResourceNotFoundError:
        return None


def register(req):
    if not _allowed_origin(req):
        return _json({"error": "Origin not allowed."}, 403)

    data = _body(req)
    if data is None:
        return _json({"error": "Expected a JSON request body."}, 400)

    name = data.get("name")
    email = _email(data.get("email"))
    password = data.get("password")

    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 120:
        return _json({"error": "Enter a name of 1–120 characters."}, 400)
    if not email or email.count("@") != 1 or " " in email or len(email) > 254:
        return _json({"error": "Enter a valid email address."}, 400)
    if not isinstance(password, str) or not 8 <= len(password) <= 256:
        return _json({"error": "Password must be 8–256 characters."}, 400)
    if _find_user("email", email):
        return _json({"error": "An account with that email already exists."}, 409)

    user = {
        "id": uuid.uuid4().hex,
        "email": email,
        "name": name.strip(),
        "password_hash": generate_password_hash(password, method="scrypt"),
        "created_at": int(time.time()),
    }
    _users().create_item(user)
    return _json(
        {"user": {"name": user["name"], "email": user["email"]}},
        cookie=_new_session(user["id"]),
    )


def login(req):
    if not _allowed_origin(req):
        return _json({"error": "Origin not allowed."}, 403)

    data = _body(req)
    if data is None:
        return _json({"error": "Expected a JSON request body."}, 400)

    email = _email(data.get("email"))
    password = data.get("password")
    user = _find_user("email", email) if email else None

    if (
        not isinstance(password, str)
        or not user
        or not user.get("password_hash")
        or not check_password_hash(user["password_hash"], password)
    ):
        return _json({"error": "Invalid email or password."}, 401)

    return _json(
        {"user": {"name": user["name"], "email": user["email"]}},
        cookie=_new_session(user["id"]),
    )


def me(req):
    user = current_user(req)
    if not user:
        return _json({"error": "Authentication required."}, 401)
    return _json({"user": {"name": user["name"], "email": user["email"]}})


def logout(req):
    if not _allowed_origin(req):
        return _json({"error": "Origin not allowed."}, 403)

    token = _request_cookie(req, "session")
    if token:
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        try:
            _sessions().delete_item(item=token_hash, partition_key=token_hash)
        except CosmosResourceNotFoundError:
            pass

    return _json(
        {"message": "Logged out."},
        cookie=_cookie("session", "", 0, os.environ.get("AUTH_COOKIE_SAMESITE", "None")),
    )


def github_start(req):
    client_id = os.environ.get("AUTH_GITHUB_CLIENT_ID")
    callback = os.environ.get("AUTH_GITHUB_CALLBACK_URL")
    if not client_id or not callback:
        return _json({"error": "GitHub OAuth is not configured."}, 503)

    state = secrets.token_urlsafe(32)
    query = urlencode({
        "client_id": client_id,
        "redirect_uri": callback,
        "scope": "read:user user:email",
        "state": state,
    })
    state_cookie = _cookie("oauth_state", state, 600, "Lax")
    return _redirect(f"https://github.com/login/oauth/authorize?{query}", state_cookie)


def github_callback(req):
    state = req.params.get("state", "")
    saved_state = _request_cookie(req, "oauth_state")
    if not state or not saved_state or not hmac.compare_digest(state, saved_state):
        return _json({"error": "Invalid OAuth state. Please try signing in again."}, 400)

    if req.params.get("error"):
        return _json({"error": "GitHub sign-in was cancelled or denied."}, 401)

    client_id = os.environ.get("AUTH_GITHUB_CLIENT_ID")
    client_secret = os.environ.get("AUTH_GITHUB_CLIENT_SECRET")
    callback = os.environ.get("AUTH_GITHUB_CALLBACK_URL")
    frontend = os.environ.get("AUTH_FRONTEND_URL")
    if not all((client_id, client_secret, callback, frontend)):
        return _json({"error": "GitHub OAuth is not fully configured."}, 503)

    try:
        token_response = requests.post(
            "https://github.com/login/oauth/access_token",
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "code": req.params.get("code", ""),
                "redirect_uri": callback,
                "state": state,
            },
            headers={"Accept": "application/json"},
            timeout=15,
        )
        token_response.raise_for_status()
        access_token = token_response.json().get("access_token")
        if not access_token:
            return _json({"error": "GitHub did not return an access token."}, 502)

        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        profile = requests.get("https://api.github.com/user", headers=headers, timeout=15)
        profile.raise_for_status()
        emails = requests.get("https://api.github.com/user/emails", headers=headers, timeout=15)
        emails.raise_for_status()

        verified_email = next(
            (
                item["email"]
                for item in emails.json()
                if item.get("primary") and item.get("verified")
            ),
            None,
        )
        if not verified_email:
            return _json({"error": "A verified primary GitHub email is required."}, 403)

        email = _email(verified_email)
        github_id = str(profile.json()["id"])
        user = _find_user("github_id", github_id)

        if user:
            user["name"] = profile.json().get("name") or profile.json().get("login") or email
            _users().replace_item(item=user["id"], body=user)
        else:
            user = _find_user("email", email)
            if user:
                if user.get("github_id") and user["github_id"] != github_id:
                    return _json({"error": "This email is linked to another GitHub account."}, 409)
                user["github_id"] = github_id
                user["name"] = profile.json().get("name") or profile.json().get("login") or email
                _users().replace_item(item=user["id"], body=user)
            else:
                user = {
                    "id": uuid.uuid4().hex,
                    "email": email,
                    "name": profile.json().get("name") or profile.json().get("login") or email,
                    "github_id": github_id,
                    "created_at": int(time.time()),
                }
                _users().create_item(user)

        cookie = _new_session(user["id"])
        return _redirect(frontend.rstrip("/") + "/", cookie)
    except requests.RequestException:
        logging.exception("GitHub OAuth request failed")
        return _json({"error": "Could not complete GitHub sign-in."}, 502)