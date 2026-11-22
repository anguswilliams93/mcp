#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["fastmcp>=4.2,<5", "httpx>=0.27", "python-dotenv>=1.0"]
# ///
"""Google Health MCP server.

One server, two sources:

* Your own Google Health data, read-only, from the Google Health API
  (https://health.googleapis.com/v4) using your OAuth 2.0 sign-in.
* Google's documentation tools (search_health_docs / get_health_docs), proxied
  from the Google Health Developer MCP server at
  https://healthdevelopers.googleapis.com/mcp. That server only serves
  documentation; it holds no personal data and needs no sign-in.

Usage:
    python google_health_mcp.py            run the MCP server over stdio
    python google_health_mcp.py auth       sign in to Google (one time)
    python google_health_mcp.py status     show the connection state
    python google_health_mcp.py logout     delete the stored tokens
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import secrets
import sys
import threading
import time
import webbrowser
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import httpx
from dotenv import load_dotenv
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

HERE = Path(__file__).resolve().parent
load_dotenv(HERE / ".env")

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE_PREFIX = "https://www.googleapis.com/auth/googlehealth."
DEFAULT_SCOPES = "activity_and_fitness health_metrics_and_measurements sleep nutrition profile settings"
DEFAULT_REDIRECT_URI = "https://www.google.com"  # the value Google's setup guide tells you to register
DEFAULT_LOOPBACK_PORT = 8765
SOURCE_FAMILIES = ("all-sources", "google-wearables", "google-sources", "self-sources")

# data type -> (record type, read operations, read scope). Taken from
# https://developers.google.com/health/data-types. Write-only types are left out.
DATA_TYPES: dict[str, tuple[str, str, str]] = {
    "active-energy-burned": ("interval", "list reconcile rollup dailyRollup", "activity_and_fitness"),
    "active-minutes": ("interval", "list reconcile rollup dailyRollup", "activity_and_fitness"),
    "active-zone-minutes": ("interval", "list reconcile rollup dailyRollup", "activity_and_fitness"),
    "activity-level": ("interval", "list reconcile", "activity_and_fitness"),
    "altitude": ("interval", "list reconcile rollup dailyRollup", "activity_and_fitness"),
    "blood-glucose": ("sample", "list reconcile rollup dailyRollup", "health_metrics_and_measurements"),
    "body-fat": ("sample", "list reconcile rollup dailyRollup", "health_metrics_and_measurements"),
    "calories-in-heart-rate-zone": ("interval", "rollup dailyRollup", "activity_and_fitness"),
    "core-body-temperature": ("sample", "list reconcile rollup dailyRollup", "health_metrics_and_measurements"),
    "daily-heart-rate-variability": ("daily", "list reconcile", "health_metrics_and_measurements"),
    "daily-heart-rate-zones": ("daily", "list reconcile", "health_metrics_and_measurements"),
    "daily-oxygen-saturation": ("daily", "list reconcile", "health_metrics_and_measurements"),
    "daily-respiratory-rate": ("daily", "list reconcile", "health_metrics_and_measurements"),
    "daily-resting-heart-rate": ("daily", "list reconcile", "health_metrics_and_measurements"),
    "daily-sleep-temperature-derivations": ("daily", "list reconcile", "health_metrics_and_measurements"),
    "daily-vo2-max": ("daily", "list reconcile", "activity_and_fitness"),
    "distance": ("interval", "list reconcile rollup dailyRollup", "activity_and_fitness"),
    "electrocardiogram": ("session", "list", "ecg"),
    "exercise": ("session", "list reconcile", "activity_and_fitness"),
    "floors": ("interval", "reconcile rollup dailyRollup", "activity_and_fitness"),
    "food": ("food", "list", "nutrition"),
    "food-measurement-unit": ("food", "list", "nutrition"),
    "heart-rate": ("sample", "list reconcile rollup dailyRollup", "health_metrics_and_measurements"),
    "heart-rate-variability": ("sample", "list reconcile", "health_metrics_and_measurements"),
    "height": ("sample", "list reconcile", "health_metrics_and_measurements"),
    "hydration-log": ("session", "list reconcile rollup dailyRollup", "nutrition"),
    "irregular-rhythm-notification": ("session", "list", "irn"),
    "nutrition-log": ("session", "list reconcile rollup dailyRollup", "nutrition"),
    "oxygen-saturation": ("sample", "list reconcile", "health_metrics_and_measurements"),
    "respiratory-rate-sleep-summary": ("sample", "list reconcile", "health_metrics_and_measurements"),
    "run-vo2-max": ("sample", "list reconcile rollup dailyRollup", "activity_and_fitness"),
    "sedentary-period": ("interval", "list reconcile rollup dailyRollup", "activity_and_fitness"),
    "skin-temperature-sensors": ("sample", "list", "health_metrics_and_measurements"),
    "sleep": ("session", "list reconcile", "sleep"),
    "steps": ("interval", "list reconcile rollup dailyRollup", "activity_and_fitness"),
    "swim-lengths-data": ("interval", "list reconcile rollup dailyRollup", "activity_and_fitness"),
    "time-in-heart-rate-zone": ("interval", "list reconcile rollup dailyRollup", "activity_and_fitness"),
    "total-calories": ("interval", "rollup dailyRollup", "activity_and_fitness"),
    "vo2-max": ("sample", "list reconcile", "activity_and_fitness"),
    "weight": ("sample", "list reconcile rollup dailyRollup", "health_metrics_and_measurements"),
}
# Roll-ups of these types accept at most 14 days per request; every other type 90.
SHORT_RANGE_TYPES = {"calories-in-heart-rate-zone", "heart-rate", "active-minutes", "total-calories"}
# The API caps these at 25 data points per page.
SMALL_PAGE_TYPES = {"exercise", "sleep"}
MAX_ROLLUP_REQUESTS = 8

SETUP_HINT = (
    "Google OAuth client is not configured. Set GOOGLE_HEALTH_CLIENT_ID and "
    "GOOGLE_HEALTH_CLIENT_SECRET (or GOOGLE_HEALTH_CLIENT_SECRETS_FILE) in the environment "
    f"or in {HERE / '.env'}. See README.md for the Google Cloud setup steps."
)
SIGN_IN_HINT = "Sign in with `python google_health_mcp.py auth` or the start_auth tool."


# --------------------------------------------------------------------------- config


class AuthError(Exception):
    """Sign-in is missing, expired or misconfigured."""


def _api_base() -> str:
    return os.getenv("GOOGLE_HEALTH_API_BASE", "https://health.googleapis.com/v4").rstrip("/")


def _token_path() -> Path:
    custom = os.getenv("GOOGLE_HEALTH_TOKEN_FILE")
    return Path(custom).expanduser() if custom else Path.home() / ".config" / "google-health-mcp" / "token.json"


def _scopes() -> list[str]:
    names = os.getenv("GOOGLE_HEALTH_SCOPES", DEFAULT_SCOPES).replace(",", " ").split()
    return [n if n.startswith("https://") else f"{SCOPE_PREFIX}{n.removesuffix('.readonly')}.readonly" for n in names]


def _short_scopes(scope: str | None) -> list[str]:
    return sorted(s.removeprefix(SCOPE_PREFIX) for s in (scope or "").split())


def _is_loopback(uri: str) -> bool:
    parsed = urlparse(uri)
    return parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1")


def client_config() -> dict[str, str]:
    """OAuth client id, secret and redirect URI from the environment."""
    client_id = os.getenv("GOOGLE_HEALTH_CLIENT_ID")
    client_secret = os.getenv("GOOGLE_HEALTH_CLIENT_SECRET")
    redirect = os.getenv("GOOGLE_HEALTH_REDIRECT_URI")
    secrets_file = os.getenv("GOOGLE_HEALTH_CLIENT_SECRETS_FILE")
    if secrets_file:
        try:
            data = json.loads(Path(secrets_file).expanduser().read_text())
        except (OSError, ValueError) as exc:
            raise AuthError(f"Cannot read GOOGLE_HEALTH_CLIENT_SECRETS_FILE ({secrets_file}): {exc}") from exc
        block = data.get("web") or data.get("installed") or {}
        client_id = client_id or block.get("client_id")
        client_secret = client_secret or block.get("client_secret")
        if not redirect and block.get("redirect_uris"):
            redirect = block["redirect_uris"][0]
    if not client_id or not client_secret:
        raise AuthError(SETUP_HINT)
    redirect = redirect or DEFAULT_REDIRECT_URI
    if _is_loopback(redirect) and urlparse(redirect).port is None:
        parsed = urlparse(redirect)
        redirect = parsed._replace(netloc=f"{parsed.hostname}:{DEFAULT_LOOPBACK_PORT}").geturl()
    return {"client_id": client_id, "client_secret": client_secret, "redirect_uri": redirect}


# --------------------------------------------------------------------------- tokens

_token_lock = threading.Lock()


def load_tokens() -> dict[str, Any] | None:
    try:
        return json.loads(_token_path().read_text())
    except (OSError, ValueError):
        return None


def save_tokens(response: dict[str, Any], previous: dict[str, Any] | None = None) -> dict[str, Any]:
    """Store a token response (0600). A refresh response may omit the refresh token, so keep the old one."""
    previous = previous or {}
    now = int(time.time())
    tokens = {
        "access_token": response["access_token"],
        "expires_at": now + int(response.get("expires_in", 0)),
        "refresh_token": response.get("refresh_token") or previous.get("refresh_token"),
        "scope": response.get("scope") or previous.get("scope", ""),
        "refresh_token_expires_at": previous.get("refresh_token_expires_at"),
    }
    if "refresh_token_expires_in" in response:
        tokens["refresh_token_expires_at"] = now + int(response["refresh_token_expires_in"])
    path = _token_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump(tokens, handle, indent=2)
    os.chmod(path, 0o600)  # the mode above only applies when the file is first created
    return tokens


def _token_request(data: dict[str, str]) -> dict[str, Any]:
    cfg = client_config()
    payload = {**data, "client_id": cfg["client_id"], "client_secret": cfg["client_secret"]}
    try:
        response = httpx.post(TOKEN_URL, data=payload, timeout=30)
    except httpx.HTTPError as exc:
        raise AuthError(f"Could not reach Google's token endpoint: {exc}") from exc
    try:
        body = response.json()
    except ValueError:
        body = {}
    if response.status_code != 200 or "access_token" not in body:
        detail = ": ".join(str(body[k]) for k in ("error", "error_description") if body.get(k))
        raise AuthError(f"Google token endpoint returned {response.status_code} {detail or response.text[:200]}")
    return body


def get_access_token(force_refresh: bool = False) -> str:
    """A valid access token, refreshed with the stored refresh token when it is about to expire."""
    env_token = os.getenv("GOOGLE_HEALTH_ACCESS_TOKEN")
    if env_token:
        return env_token
    with _token_lock:
        tokens = load_tokens()
        if not tokens:
            raise AuthError(f"Not connected to Google Health yet. {SIGN_IN_HINT}")
        if not force_refresh and tokens.get("access_token") and tokens.get("expires_at", 0) - time.time() > 60:
            return tokens["access_token"]
        if not tokens.get("refresh_token"):
            raise AuthError(f"The stored sign-in has no refresh token. {SIGN_IN_HINT}")
        try:
            response = _token_request({"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]})
        except AuthError as exc:
            if "invalid_grant" in str(exc):
                raise AuthError(
                    "Google rejected the stored refresh token (expired or revoked). Google's docs say refresh "
                    "tokens last 7 days while the OAuth consent screen is in 'Testing' status. " + SIGN_IN_HINT
                ) from exc
            raise
        return save_tokens(response, tokens)["access_token"]


# --------------------------------------------------------------------------- OAuth flow

_pending_state: str | None = None
_loopback_result: dict[str, Any] = {}


def build_auth_url() -> tuple[str, str]:
    """Google consent URL plus the `state` value that must come back with the redirect."""
    cfg = client_config()
    state = secrets.token_urlsafe(24)
    params = {
        "client_id": cfg["client_id"],
        "redirect_uri": cfg["redirect_uri"],
        "response_type": "code",
        "access_type": "offline",
        "prompt": "consent",
        "scope": " ".join(_scopes()),
        "state": state,
    }
    return f"{AUTH_URL}?{urlencode(params)}", state


def complete_auth(code_or_url: str, expected_state: str | None = None) -> dict[str, Any]:
    """Exchange an authorization code (or the full redirected URL that carries it) for tokens."""
    text = code_or_url.strip()
    if "code=" in text or "error=" in text or "://" in text:
        query = parse_qs(urlparse(text).query if "://" in text else text.lstrip("?"))
        if "error" in query:
            raise AuthError(f"Google did not grant access: {query['error'][0]}")
        code = (query.get("code") or [""])[0]
        if not code:
            raise AuthError("That URL has no `code` parameter. Paste the full address you were redirected to.")
        if expected_state and (query.get("state") or [""])[0] != expected_state:
            raise AuthError("The `state` value does not match this sign-in attempt. Start the sign-in again.")
    else:
        code = text
    response = _token_request(
        {"grant_type": "authorization_code", "code": code, "redirect_uri": client_config()["redirect_uri"]}
    )
    return save_tokens(response)


def wait_for_loopback(redirect_uri: str, timeout: float = 300) -> str:
    """Listen once on the loopback redirect URI and return the query string Google sends back."""
    target = urlparse(redirect_uri)
    received: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 (http.server naming)
            request = urlparse(self.path)
            if request.path != (target.path or "/") or not request.query:
                self.send_error(404)
                return
            received["query"] = request.query
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"<p>Google Health MCP: sign-in received. You can close this tab.</p>")

        def log_message(self, *args: Any) -> None:  # keep stdout clean: stdio carries MCP traffic
            pass

    port = target.port or DEFAULT_LOOPBACK_PORT
    try:
        server = HTTPServer(("127.0.0.1", port), Handler)
    except OSError as exc:
        raise AuthError(f"Cannot listen on localhost:{port} for the sign-in redirect: {exc}") from exc
    server.timeout = 1
    deadline = time.time() + timeout
    try:
        while "query" not in received and time.time() < deadline:
            server.handle_request()
    finally:
        server.server_close()
    if "query" not in received:
        raise AuthError("Timed out waiting for the Google sign-in redirect.")
    return "?" + received["query"]


def _loopback_worker(redirect_uri: str, state: str) -> None:
    try:
        complete_auth(wait_for_loopback(redirect_uri), state)
        _loopback_result.update(done=True, error=None)
    except Exception as exc:  # reported through connection_status
        _loopback_result.update(done=True, error=str(exc))


# --------------------------------------------------------------------------- API client

_transport: httpx.AsyncBaseTransport | None = None  # tests swap in a mock transport


def _http() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=30, transport=_transport)


def _error_from(response: httpx.Response, needed_scope: str | None = None) -> ToolError:
    try:
        error = response.json().get("error", {})
    except ValueError:
        error = {}
    if not isinstance(error, dict):
        error = {"message": str(error)}
    details = [d for d in error.get("details", []) if isinstance(d, dict)]
    reasons = [d["reason"] for d in details if d.get("reason")]
    reasons += [str(d["metadata"]["detailedReasons"]) for d in details if (d.get("metadata") or {}).get("detailedReasons")]
    message = (
        f"Google Health API error {response.status_code} {error.get('status', '')}: "
        f"{error.get('message') or response.text[:300]}"
    )
    if reasons:
        message += f" (reason: {', '.join(reasons)})"
    if "ACCOUNT_NOT_LINKED" in reasons:
        message += (
            " This Google Account has no Google Health profile yet. Open the Google Health mobile app, sign in "
            "with this Google Account (or migrate your Fitbit account to it), then try again."
        )
    elif response.status_code == 401:
        message += f" The stored sign-in was rejected. {SIGN_IN_HINT}"
    elif "MISSING_OAUTH_SCOPE" in reasons:
        scope = f" `{needed_scope}.readonly`" if needed_scope else ""
        message += (
            f" The sign-in did not grant the scope{scope} this needs. Add it under Data Access in Google Cloud, "
            "include it in GOOGLE_HEALTH_SCOPES, then sign in again."
        )
    return ToolError(message)


async def api(
    client: httpx.AsyncClient,
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    body: dict[str, Any] | None = None,
    needed_scope: str | None = None,
) -> dict[str, Any]:
    """Call the Google Health API. Retries 429/503/504 with backoff and refreshes the token once on 401."""
    url = f"{_api_base()}/{path}"
    force_refresh = False
    response: httpx.Response | None = None
    for attempt in range(4):
        try:
            token = await asyncio.to_thread(get_access_token, force_refresh)
        except AuthError as exc:
            raise ToolError(str(exc)) from exc
        try:
            response = await client.request(
                method,
                url,
                params=params,
                json=body,
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            )
        except httpx.HTTPError as exc:
            raise ToolError(f"Could not reach the Google Health API: {exc}") from exc
        if response.status_code == 401 and not force_refresh and not os.getenv("GOOGLE_HEALTH_ACCESS_TOKEN"):
            force_refresh = True
            continue
        if response.status_code in (429, 503, 504) and attempt < 3:
            await asyncio.sleep(min(2**attempt + random.random(), 10))
            continue
        break
    assert response is not None
    if not response.is_success:
        raise _error_from(response, needed_scope)
    return response.json() if response.content else {}


# --------------------------------------------------------------------------- request helpers


def _check_type(data_type: str, operation: str | None = None) -> tuple[str, str, str]:
    info = DATA_TYPES.get(data_type)
    if not info:
        guess = data_type.replace("_", "-").lower()
        hint = f" Did you mean `{guess}`?" if guess in DATA_TYPES else " Call list_data_types to see the valid names."
        raise ToolError(f"Unknown data type `{data_type}`.{hint}")
    if operation and operation not in info[1].split():
        supported = [t for t, i in DATA_TYPES.items() if operation in i[1].split()]
        raise ToolError(
            f"`{data_type}` does not support {operation} in the Google Health API. "
            f"Types that do: {', '.join(supported)}."
        )
    return info


def _source_family(source: str | None) -> str | None:
    if not source:
        return None
    name = source.rsplit("/", 1)[-1]
    if name not in SOURCE_FAMILIES:
        raise ToolError(f"source must be one of: {', '.join(SOURCE_FAMILIES)}.")
    return f"users/me/dataSourceFamilies/{name}"


def _parse_when(value: str, name: str) -> tuple[datetime, bool]:
    """Parse YYYY-MM-DD or an ISO date-time. Returns (datetime, was_plain_date)."""
    text = value.strip()
    try:
        if len(text) == 10:
            return datetime.combine(date.fromisoformat(text), datetime.min.time()), True
        return datetime.fromisoformat(text.replace("Z", "+00:00")), False
    except ValueError as exc:
        raise ToolError(f"{name}={value!r} is not valid. Use YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS.") from exc


def _parse_date(value: str, name: str) -> date:
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise ToolError(f"{name}={value!r} is not valid. Use YYYY-MM-DD.") from exc


def _utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_filter(data_type: str, start: str | None, end: str | None) -> str | None:
    """Build the AIP-160 filter the list/reconcile endpoints expect for this data type.

    Values without a UTC offset filter on the user's local (civil) time; values with an offset filter on
    physical time. A plain `end` date is inclusive; an `end` date-time is exclusive.
    """
    if not start and not end:
        return None
    record = _check_type(data_type)[0]
    ident = data_type.replace("-", "_")
    lower = _parse_when(start, "start") if start else None
    upper = _parse_when(end, "end") if end else None
    offsets = {bound[0].tzinfo is not None for bound in (lower, upper) if bound}
    if len(offsets) > 1:
        raise ToolError("start and end must either both include a UTC offset or both leave it out.")
    physical = offsets == {True}

    if record == "food":
        raise ToolError(f"`{data_type}` cannot be filtered by time. Leave out start and end.")

    if record == "daily":
        if physical:
            raise ToolError(f"`{data_type}` is filtered by calendar date. Pass plain dates (YYYY-MM-DD).")
        parts = []
        if lower:
            parts.append(f'{ident}.date >= "{lower[0].date().isoformat()}"')
        if upper:
            parts.append(f'{ident}.date < "{(upper[0].date() + timedelta(days=1)).isoformat()}"')
        return " AND ".join(parts)

    if data_type == "electrocardiogram":
        if upper:
            raise ToolError("The API only accepts a start bound for electrocardiogram. Leave out end.")
        moment = lower[0] if lower[0].tzinfo else lower[0].replace(tzinfo=timezone.utc)
        return f'electrocardiogram.interval.start_time >= "{_utc(moment)}"'

    if data_type == "sleep":
        field = "sleep.interval.end_time" if physical else "sleep.interval.civil_end_time"
    elif record == "session":
        if physical:
            raise ToolError(f"`{data_type}` is filtered by local time. Pass start/end without a UTC offset.")
        field = f"{ident}.interval.civil_start_time"
    elif record == "interval":
        field = f"{ident}.interval.start_time" if physical else f"{ident}.interval.civil_start_time"
    else:
        field = f"{ident}.sample_time.physical_time" if physical else f"{ident}.sample_time.civil_time"

    def literal(moment: datetime, plain_date: bool) -> str:
        if physical:
            return _utc(moment)
        return moment.date().isoformat() if plain_date else moment.strftime("%Y-%m-%dT%H:%M:%S")

    parts = []
    if lower:
        parts.append(f'{field} >= "{literal(*lower)}"')
    if upper:
        moment, plain_date = upper
        if plain_date:
            moment += timedelta(days=1)
        parts.append(f'{field} < "{literal(moment, plain_date)}"')
    return " AND ".join(parts)


def _civil_midnight(day: date) -> dict[str, Any]:
    return {
        "date": {"year": day.year, "month": day.month, "day": day.day},
        "time": {"hours": 0, "minutes": 0, "seconds": 0, "nanos": 0},
    }


def daily_chunks(start: date, end_exclusive: date, window_days: int, max_days: int) -> list[tuple[date, date, int]]:
    """Split a date range into (start, end, page_size) requests that respect the API's range limit."""
    step = (max_days // window_days) * window_days
    chunks = []
    cursor = start
    while cursor < end_exclusive:
        stop = min(cursor + timedelta(days=step), end_exclusive)
        chunks.append((cursor, stop, -(-(stop - cursor).days // window_days)))
        cursor = stop
    return chunks


def simplify(value: Any) -> Any:
    """Rewrite the API's nested civil date/time objects as ISO strings; everything else is untouched."""
    if isinstance(value, list):
        return [simplify(item) for item in value]
    if not isinstance(value, dict):
        return value
    keys = set(value)
    if keys == {"year", "month", "day"}:
        return f"{value['year']:04d}-{value['month']:02d}-{value['day']:02d}"
    day = value.get("date")
    if keys and keys <= {"date", "time"} and isinstance(day, dict) and set(day) == {"year", "month", "day"}:
        clock = value.get("time") or {}
        text = (
            f"{simplify(day)}T{clock.get('hours', 0):02d}:{clock.get('minutes', 0):02d}:{clock.get('seconds', 0):02d}"
        )
        return f"{text}.{clock['nanos']:09d}" if clock.get("nanos") else text
    return {key: simplify(item) for key, item in value.items()}


async def _daily_rollup(
    client: httpx.AsyncClient, data_type: str, start: date, end_inclusive: date, window_days: int, source: str | None
) -> list[dict[str, Any]]:
    scope = _check_type(data_type, "dailyRollup")[2]
    max_days = 14 if data_type in SHORT_RANGE_TYPES else 90
    if end_inclusive < start:
        raise ToolError("end_date is before start_date.")
    if not 1 <= window_days <= max_days:
        raise ToolError(f"window_days must be between 1 and {max_days} for `{data_type}`.")
    chunks = daily_chunks(start, end_inclusive + timedelta(days=1), window_days, max_days)
    if len(chunks) > MAX_ROLLUP_REQUESTS:
        limit = (max_days // window_days) * window_days * MAX_ROLLUP_REQUESTS
        raise ToolError(f"Range too long: at most {limit} days per call for `{data_type}`. Split the request.")
    family = _source_family(source)
    points: list[dict[str, Any]] = []
    for chunk_start, chunk_end, page_size in chunks:
        body: dict[str, Any] = {
            "range": {"start": _civil_midnight(chunk_start), "end": _civil_midnight(chunk_end)},
            "windowSizeDays": window_days,
            "pageSize": page_size,
        }
        if family:
            body["dataSourceFamily"] = family
        while True:
            page = await api(
                client, "POST", f"users/me/dataTypes/{data_type}/dataPoints:dailyRollUp", body=body, needed_scope=scope
            )
            points.extend(page.get("rollupDataPoints", []))
            if not page.get("nextPageToken"):
                break
            body["pageToken"] = page["nextPageToken"]
    points = simplify(points)
    points.sort(key=lambda point: str(point.get("civilStartTime", "")))
    return points


async def _data_points(
    client: httpx.AsyncClient,
    data_type: str,
    start: str | None,
    end: str | None,
    page_size: int,
    page_token: str | None,
    source: str | None,
    reconciled: bool,
    include_source: bool,
) -> dict[str, Any]:
    _, operations, scope = _check_type(data_type)
    ops = operations.split()
    if "list" not in ops and "reconcile" not in ops:
        raise ToolError(f"`{data_type}` is only available as a summary. Use get_daily_summary or get_intraday_summary.")
    use_reconcile = "reconcile" in ops and (reconciled or "list" not in ops)
    limit = 25 if data_type in SMALL_PAGE_TYPES else 10000
    params: dict[str, Any] = {"pageSize": max(1, min(page_size, limit))}
    query_filter = build_filter(data_type, start, end)
    if query_filter:
        params["filter"] = query_filter
    if page_token:
        params["pageToken"] = page_token
    family = _source_family(source)
    if family:
        params["dataSourceFamily"] = family
    path = f"users/me/dataTypes/{data_type}/dataPoints" + (":reconcile" if use_reconcile else "")
    page = await api(client, "GET", path, params=params, needed_scope=scope)
    points = simplify(page.get("dataPoints", []))
    if not include_source:
        for point in points:
            point.pop("dataSource", None)
    result: dict[str, Any] = {
        "dataType": data_type,
        "endpoint": "reconcile" if use_reconcile else "list",
        "filter": query_filter,
        "count": len(points),
        "dataPoints": points,
    }
    if page.get("nextPageToken"):
        result["nextPageToken"] = page["nextPageToken"]
    return result


# --------------------------------------------------------------------------- MCP server

mcp = FastMCP(
    "google-health",
    instructions=(
        "Read-only access to the signed-in user's Google Health data (Fitbit / Pixel Watch / Google Health app) "
        "plus Google's Health API documentation search. Start with connection_status if a call fails with a "
        "sign-in error. For day-level totals and trends use get_daily_summary or get_daily_overview; for "
        "individual records (sleep sessions, workouts, weight entries) use get_data_points; for within-day "
        "charts use get_intraday_summary. Call list_data_types to see valid data type names. Values come back "
        "in the API's own units and field names; use search_health_docs when a field's meaning is unclear."
    ),
)
READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True}


async def _connection_status() -> dict[str, Any]:
    status: dict[str, Any] = {"requested_scopes": _short_scopes(" ".join(_scopes()))}
    try:
        status["redirect_uri"] = client_config()["redirect_uri"]
        status["oauth_client_configured"] = True
    except AuthError as exc:
        status["oauth_client_configured"] = False
        status["setup"] = str(exc)
    if _loopback_result.get("error"):
        status["last_sign_in_error"] = _loopback_result["error"]
    tokens = load_tokens()
    using_env_token = bool(os.getenv("GOOGLE_HEALTH_ACCESS_TOKEN"))
    status["signed_in"] = bool(tokens) or using_env_token
    if tokens:
        status["granted_scopes"] = _short_scopes(tokens.get("scope"))
        if tokens.get("refresh_token_expires_at"):
            expiry = datetime.fromtimestamp(tokens["refresh_token_expires_at"], timezone.utc)
            status["sign_in_expires"] = expiry.isoformat()
    if not status["signed_in"]:
        status["next_step"] = SIGN_IN_HINT
        return status
    try:
        async with _http() as client:
            status["identity"] = await api(client, "GET", "users/me/identity")
        status["linked_to_google_health"] = True
    except ToolError as exc:
        status["linked_to_google_health"] = False
        status["error"] = str(exc)
    return status


@mcp.tool(annotations=READ_ONLY)
async def connection_status() -> dict[str, Any]:
    """Check whether this server is signed in to Google Health, which scopes were granted, and whether the
    Google Account is linked to a Google Health profile. Never returns tokens."""
    return await _connection_status()


@mcp.tool
async def start_auth() -> dict[str, Any]:
    """Begin Google sign-in for Google Health. Returns a URL the user must open in their browser.
    With a localhost redirect URI the sign-in completes by itself; otherwise pass the address the browser
    lands on to finish_auth."""
    global _pending_state
    try:
        cfg = client_config()
        url, state = build_auth_url()
    except AuthError as exc:
        raise ToolError(str(exc)) from exc
    _pending_state = state
    if _is_loopback(cfg["redirect_uri"]):
        _loopback_result.clear()
        threading.Thread(target=_loopback_worker, args=(cfg["redirect_uri"], state), daemon=True).start()
        next_step = (
            "Open the URL and approve access. The sign-in finishes automatically within 5 minutes; "
            "then call connection_status to confirm."
        )
    else:
        next_step = (
            f"Open the URL and approve access. The browser then lands on {cfg['redirect_uri']} with `code=` in "
            "the address bar. Copy that full address and pass it to finish_auth."
        )
    return {"auth_url": url, "next_step": next_step}


@mcp.tool
async def finish_auth(redirected_url: str) -> dict[str, Any]:
    """Complete Google sign-in. `redirected_url` is the full address the browser landed on after approving
    access (it contains `code=`), or just the code itself."""
    global _pending_state
    try:
        tokens = await asyncio.to_thread(complete_auth, redirected_url, _pending_state)
    except AuthError as exc:
        raise ToolError(str(exc)) from exc
    _pending_state = None
    return {"signed_in": True, "granted_scopes": _short_scopes(tokens.get("scope"))}


@mcp.tool(annotations=READ_ONLY)
def list_data_types() -> dict[str, Any]:
    """List every readable Google Health data type with its record type, the tools that can read it and the
    OAuth scope it needs."""
    tool_for = {
        "list": "get_data_points",
        "reconcile": "get_data_points",
        "rollup": "get_intraday_summary",
        "dailyRollup": "get_daily_summary",
    }
    return {
        "data_types": {
            name: {
                "record_type": record,
                "tools": sorted({tool_for[op] for op in operations.split()}),
                "scope": f"{scope}.readonly",
            }
            for name, (record, operations, scope) in DATA_TYPES.items()
        },
        "notes": [
            "Roll-ups of calories-in-heart-rate-zone, heart-rate, active-minutes and total-calories cover at "
            "most 14 days per request; other types 90 days.",
            "Reference: https://developers.google.com/health/data-types",
        ],
    }


@mcp.tool(annotations=READ_ONLY)
async def get_data_points(
    data_type: str,
    start: str | None = None,
    end: str | None = None,
    page_size: int = 100,
    page_token: str | None = None,
    source: str | None = None,
    reconciled: bool = True,
    include_source: bool = False,
) -> dict[str, Any]:
    """Get individual Google Health records for one data type, newest first: sleep sessions, workouts
    (`exercise`), weight entries, heart-rate samples, daily resting heart rate and so on.

    Args:
        data_type: Kebab-case name such as `sleep`, `exercise`, `weight`, `steps`, `daily-resting-heart-rate`.
        start: Lower bound, inclusive. `YYYY-MM-DD` or `YYYY-MM-DDTHH:MM:SS` in the user's local time; add a
            UTC offset (`Z`, `+10:00`) to filter on exact instants instead. Omit start and end for the latest
            records.
        end: Upper bound. A plain date includes that whole day; a date-time is exclusive.
            Sleep sessions are matched by when they END. `electrocardiogram` accepts only `start`.
        page_size: Max records to return (API caps: 25 for sleep/exercise, 10000 otherwise).
        page_token: `nextPageToken` from the previous call, with the other arguments unchanged.
        source: Optional source filter: all-sources, google-wearables, google-sources or self-sources.
        reconciled: Use the de-duplicated stream across devices when the type supports it (recommended).
        include_source: Keep each record's `dataSource` block (device / app that recorded it).
    """
    async with _http() as client:
        return await _data_points(
            client, data_type, start, end, page_size, page_token, source, reconciled, include_source
        )


@mcp.tool(annotations=READ_ONLY)
async def get_daily_summary(
    data_type: str,
    start_date: str,
    end_date: str | None = None,
    window_days: int = 1,
    source: str | None = None,
) -> dict[str, Any]:
    """Get per-day totals / averages for a data type over a date range in the user's local calendar days,
    oldest first. Best tool for trends such as steps per day, distance, calories, active zone minutes, daily
    heart-rate min/avg/max or weight. Days with no data may be missing from the result.

    Args:
        data_type: A type that supports daily roll-ups, e.g. `steps`, `distance`, `total-calories`,
            `active-zone-minutes`, `floors`, `heart-rate`, `weight`. See list_data_types.
        start_date: First day, `YYYY-MM-DD`.
        end_date: Last day, inclusive. Defaults to start_date.
        window_days: Days per bucket (1 = daily, 7 = weekly buckets counted from start_date).
        source: Optional source filter: all-sources, google-wearables, google-sources or self-sources.
    """
    first = _parse_date(start_date, "start_date")
    last = _parse_date(end_date, "end_date") if end_date else first
    async with _http() as client:
        points = await _daily_rollup(client, data_type, first, last, window_days, source)
    return {
        "dataType": data_type,
        "startDate": first.isoformat(),
        "endDate": last.isoformat(),
        "windowDays": window_days,
        "count": len(points),
        "rollupDataPoints": points,
    }


@mcp.tool(annotations=READ_ONLY)
async def get_intraday_summary(
    data_type: str,
    start_time: str,
    end_time: str,
    window_seconds: int = 3600,
    page_size: int = 300,
    page_token: str | None = None,
    source: str | None = None,
) -> dict[str, Any]:
    """Get a data type aggregated into fixed time windows (for example hourly steps or 5-minute heart rate),
    newest window first. Use for within-day patterns; use get_daily_summary for whole days.

    Args:
        data_type: A type that supports roll-ups, e.g. `steps`, `heart-rate`, `distance`, `active-zone-minutes`.
        start_time: Start instant, inclusive, WITH a UTC offset, e.g. `2026-03-04T00:00:00+10:00` or `...Z`.
        end_time: End instant, exclusive, with a UTC offset.
        window_seconds: Window length in seconds (3600 = hourly). Use 60 or more for most types; heart-rate
            is stored per second.
        page_size: Max windows to return (API max 10000).
        page_token: `nextPageToken` from the previous call, with the other arguments unchanged.
        source: Optional source filter: all-sources, google-wearables, google-sources or self-sources.
    """
    scope = _check_type(data_type, "rollup")[2]
    begin, _ = _parse_when(start_time, "start_time")
    finish, _ = _parse_when(end_time, "end_time")
    if begin.tzinfo is None or finish.tzinfo is None:
        raise ToolError(
            "start_time and end_time need a UTC offset (e.g. 2026-03-04T00:00:00+10:00). "
            "For whole local days use get_daily_summary instead."
        )
    max_days = 14 if data_type in SHORT_RANGE_TYPES else 90
    if finish <= begin:
        raise ToolError("end_time must be after start_time.")
    if finish - begin > timedelta(days=max_days):
        raise ToolError(f"Range too long: at most {max_days} days per call for `{data_type}`.")
    if window_seconds < 1:
        raise ToolError("window_seconds must be at least 1.")
    body: dict[str, Any] = {
        "range": {"startTime": _utc(begin), "endTime": _utc(finish)},
        "windowSize": f"{window_seconds}s",
        "pageSize": max(1, min(page_size, 10000)),
    }
    if page_token:
        body["pageToken"] = page_token
    family = _source_family(source)
    if family:
        body["dataSourceFamily"] = family
    async with _http() as client:
        page = await api(
            client, "POST", f"users/me/dataTypes/{data_type}/dataPoints:rollUp", body=body, needed_scope=scope
        )
    points = page.get("rollupDataPoints", [])
    result: dict[str, Any] = {"dataType": data_type, "count": len(points), "rollupDataPoints": points}
    if page.get("nextPageToken"):
        result["nextPageToken"] = page["nextPageToken"]
    return result


OVERVIEW_TOTALS = ("steps", "distance", "floors", "total-calories", "active-zone-minutes", "heart-rate")
OVERVIEW_RECORDS = ("daily-resting-heart-rate", "sleep", "exercise")


@mcp.tool(annotations=READ_ONLY)
async def get_daily_overview(day: str | None = None) -> dict[str, Any]:
    """Get a one-day snapshot in a single call: steps, distance, floors, total calories, active zone minutes
    and heart-rate summary, plus resting heart rate, sleep sessions that ended that day and workouts started
    that day. Each metric is fetched independently; one that fails or was not granted shows an `error`.

    Args:
        day: Local calendar day, `YYYY-MM-DD`. Defaults to today on the machine running this server.
    """
    target = _parse_date(day, "day") if day else date.today()
    text = target.isoformat()

    async def guarded(call: Any) -> Any:
        try:
            return await call
        except ToolError as exc:
            return {"error": str(exc)}

    async with _http() as client:
        calls = [guarded(_daily_rollup(client, name, target, target, 1, None)) for name in OVERVIEW_TOTALS]
        calls += [
            guarded(_data_points(client, name, text, text, 25, None, None, True, False)) for name in OVERVIEW_RECORDS
        ]
        results = await asyncio.gather(*calls)
    errors = [result["error"] for result in results if isinstance(result, dict) and "error" in result]
    if len(errors) == len(results):  # nothing worked (typically sign-in): fail once instead of nine times
        raise ToolError(errors[0])
    overview: dict[str, Any] = {"day": text}
    for name, result in zip(OVERVIEW_TOTALS + OVERVIEW_RECORDS, results):
        overview[name] = result.get("dataPoints", result) if isinstance(result, dict) else result
    return overview


@mcp.tool(annotations=READ_ONLY)
async def get_profile() -> dict[str, Any]:
    """Get the user's Google Health profile. Needs the profile.readonly scope."""
    async with _http() as client:
        return simplify(await api(client, "GET", "users/me/profile", needed_scope="profile"))


@mcp.tool(annotations=READ_ONLY)
async def get_settings() -> dict[str, Any]:
    """Get the user's Google Health settings. Needs the settings.readonly scope."""
    async with _http() as client:
        return simplify(await api(client, "GET", "users/me/settings", needed_scope="settings"))


@mcp.tool(annotations=READ_ONLY)
async def list_devices(page_size: int = 25, page_token: str | None = None) -> dict[str, Any]:
    """List the trackers and smartwatches paired with the user's Google Health account.
    Needs the settings.readonly scope."""
    params: dict[str, Any] = {"pageSize": max(1, min(page_size, 100))}
    if page_token:
        params["pageToken"] = page_token
    async with _http() as client:
        return simplify(await api(client, "GET", "users/me/pairedDevices", params=params, needed_scope="settings"))


def _mount_docs() -> None:
    """Expose Google's own documentation MCP tools (search_health_docs, get_health_docs) through this server."""
    url = os.getenv("GOOGLE_HEALTH_DOCS_MCP_URL", "https://healthdevelopers.googleapis.com/mcp")
    if url.lower() in ("", "off", "none", "false", "0"):
        return
    from fastmcp.server import create_proxy

    # Pin the backend handshake: without `mode`, the proxy mirrors the protocol era of whichever client
    # connects to us, and Google's server rejects the newer era. "auto" probes and falls back.
    mcp.mount(create_proxy(url, mode="auto", name="HealthDevelopers"))


_mount_docs()


# --------------------------------------------------------------------------- command line


def _verify_link() -> str:
    try:
        response = httpx.get(
            f"{_api_base()}/users/me/identity",
            headers={"Authorization": f"Bearer {get_access_token()}", "Accept": "application/json"},
            timeout=30,
        )
    except (httpx.HTTPError, AuthError) as exc:
        return f"Could not verify the Google Health link: {exc}"
    if response.is_success:
        return "Google Health account is linked. You are ready to go."
    return str(_error_from(response))


def cli_auth() -> int:
    cfg = client_config()
    url, state = build_auth_url()
    print("Requesting read-only scopes:", ", ".join(_short_scopes(" ".join(_scopes()))))
    print("\nOpen this URL in your browser and approve access:\n")
    print(url, "\n")
    if _is_loopback(cfg["redirect_uri"]):
        webbrowser.open(url)
        print(f"Waiting for Google to redirect to {cfg['redirect_uri']} ...")
        answer = wait_for_loopback(cfg["redirect_uri"])
    else:
        print(f"After approving, your browser lands on {cfg['redirect_uri']} with `code=` in the address bar.")
        answer = input("Paste that full address here: ")
    tokens = complete_auth(answer, state)
    print("\nSigned in. Granted scopes:", ", ".join(_short_scopes(tokens.get("scope"))) or "(none reported)")
    print("Tokens saved to", _token_path())
    print(_verify_link())
    return 0


def cli_status() -> int:
    print(json.dumps(asyncio.run(_connection_status()), indent=2))
    return 0


def cli_logout() -> int:
    path = _token_path()
    path.unlink(missing_ok=True)
    print("Removed", path)
    print("To revoke access on Google's side as well: https://myaccount.google.com/connections")
    return 0


def main(argv: list[str]) -> int:
    command = argv[1] if len(argv) > 1 else "serve"
    try:
        if command == "serve":
            mcp.run(transport="stdio", show_banner=False)
            return 0
        if command == "auth":
            return cli_auth()
        if command == "status":
            return cli_status()
        if command == "logout":
            return cli_logout()
    except AuthError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
