"""Offline tests for google_health_mcp.py. The Google Health API and Google's token endpoint are mocked."""

import asyncio
import json
import os
import socket
import stat
import sys
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

os.environ["GOOGLE_HEALTH_DOCS_MCP_URL"] = "off"  # keep the suite offline: do not mount the remote docs server
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import google_health_mcp as ghm  # noqa: E402
from fastmcp import Client  # noqa: E402
from fastmcp.exceptions import ToolError  # noqa: E402


def run(coroutine):
    return asyncio.run(coroutine)


class FakeAPI:
    """Records requests and answers them from a handler: (request) -> (status, json body)."""

    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.handler = lambda request: (200, {})

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        status, body = self.handler(request)
        return httpx.Response(status, json=body)

    def bodies(self):
        return [json.loads(r.content) for r in self.requests]


@pytest.fixture
def api(monkeypatch, tmp_path):
    fake = FakeAPI()
    monkeypatch.setattr(ghm, "_transport", httpx.MockTransport(fake))
    monkeypatch.setenv("GOOGLE_HEALTH_ACCESS_TOKEN", "test-token")
    monkeypatch.setenv("GOOGLE_HEALTH_TOKEN_FILE", str(tmp_path / "token.json"))
    monkeypatch.setenv("GOOGLE_HEALTH_CLIENT_ID", "client-id")
    monkeypatch.setenv("GOOGLE_HEALTH_CLIENT_SECRET", "client-secret")
    monkeypatch.delenv("GOOGLE_HEALTH_REDIRECT_URI", raising=False)
    monkeypatch.delenv("GOOGLE_HEALTH_CLIENT_SECRETS_FILE", raising=False)
    monkeypatch.delenv("GOOGLE_HEALTH_SCOPES", raising=False)
    monkeypatch.delenv("GOOGLE_HEALTH_API_BASE", raising=False)

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(ghm.asyncio, "sleep", no_sleep)
    return fake


def error_body(code, status, message, reason=None):
    error = {"code": code, "status": status, "message": message}
    if reason:
        error["details"] = [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": reason}]
    return {"error": error}


# ----------------------------------------------------------------------- filters


@pytest.mark.parametrize(
    "data_type, start, end, expected",
    [
        (
            "steps",
            "2026-11-15",
            "2026-11-21",
            'steps.interval.civil_start_time >= "2026-11-15" AND steps.interval.civil_start_time < "2026-11-22"',
        ),
        (
            "steps",
            "2026-11-15T08:00:00+10:00",
            "2026-11-15T12:00:00+10:00",
            'steps.interval.start_time >= "2026-11-14T22:00:00Z" AND steps.interval.start_time < "2026-11-15T02:00:00Z"',
        ),
        (
            "sleep",
            "2026-11-21",
            "2026-11-21",
            'sleep.interval.civil_end_time >= "2026-11-21" AND sleep.interval.civil_end_time < "2026-11-22"',
        ),
        ("body-fat", "2026-11-01T08:00:00", None, 'body_fat.sample_time.civil_time >= "2026-11-01T08:00:00"'),
        ("weight", "2026-11-01T00:00:00Z", None, 'weight.sample_time.physical_time >= "2026-11-01T00:00:00Z"'),
        (
            "daily-resting-heart-rate",
            "2026-11-01",
            "2026-11-07",
            'daily_resting_heart_rate.date >= "2026-11-01" AND daily_resting_heart_rate.date < "2026-11-08"',
        ),
        ("electrocardiogram", "2026-11-01", None, 'electrocardiogram.interval.start_time >= "2026-11-01T00:00:00Z"'),
        ("exercise", None, "2026-11-21T12:00:00", 'exercise.interval.civil_start_time < "2026-11-21T12:00:00"'),
        ("steps", None, None, None),
    ],
)
def test_build_filter(data_type, start, end, expected):
    assert ghm.build_filter(data_type, start, end) == expected


@pytest.mark.parametrize(
    "data_type, start, end",
    [
        ("steps", "2026-11-15", "2026-11-16T00:00:00Z"),  # mixed civil and physical bounds
        ("food", "2026-11-15", None),  # not filterable by time
        ("electrocardiogram", "2026-11-01", "2026-11-02"),  # start bound only
        ("daily-vo2-max", "2026-11-01T00:00:00Z", None),  # daily types take plain dates
        ("exercise", "2026-11-01T00:00:00Z", None),  # sessions take local time
        ("steps", "yesterday", None),
        ("not-a-type", "2026-11-01", None),
    ],
)
def test_build_filter_rejects(data_type, start, end):
    with pytest.raises(ToolError):
        ghm.build_filter(data_type, start, end)


def test_daily_chunks_respect_range_limit():
    chunks = ghm.daily_chunks(ghm.date(2026, 1, 1), ghm.date(2026, 7, 1), 7, 90)
    assert [(c[1] - c[0]).days for c in chunks] == [84, 84, 13]
    assert [c[2] for c in chunks] == [12, 12, 2]
    assert all(7 * pages <= 90 for _, _, pages in chunks)


def test_simplify_rewrites_civil_times_only():
    raw = {
        "civilStartTime": {"date": {"year": 2026, "month": 2, "day": 26}, "time": {}},
        "interval": {"civilEndTime": {"date": {"year": 2026, "month": 3, "day": 4}, "time": {"hours": 7, "minutes": 5}}},
        "date": {"year": 2026, "month": 3, "day": 4},
        "steps": {"countSum": "3822"},
    }
    assert ghm.simplify(raw) == {
        "civilStartTime": "2026-02-26T00:00:00",
        "interval": {"civilEndTime": "2026-03-04T07:05:00"},
        "date": "2026-03-04",
        "steps": {"countSum": "3822"},
    }


# ----------------------------------------------------------------------- data tools


def rollup_point(day, steps):
    return {
        "civilStartTime": {"date": {"year": 2026, "month": 2, "day": day}, "time": {}},
        "civilEndTime": {"date": {"year": 2026, "month": 2, "day": day + 1}, "time": {}},
        "steps": {"countSum": str(steps)},
    }


def test_daily_summary_request_and_ordering(api):
    api.handler = lambda request: (200, {"rollupDataPoints": [rollup_point(27, 5000), rollup_point(26, 3822)]})
    result = run(ghm.get_daily_summary("steps", "2026-02-26", "2026-02-27"))

    request = api.requests[0]
    assert request.method == "POST"
    assert str(request.url) == "https://health.googleapis.com/v4/users/me/dataTypes/steps/dataPoints:dailyRollUp"
    assert request.headers["authorization"] == "Bearer test-token"
    assert api.bodies()[0] == {
        "range": {
            "start": {"date": {"year": 2026, "month": 2, "day": 26}, "time": {"hours": 0, "minutes": 0, "seconds": 0, "nanos": 0}},
            "end": {"date": {"year": 2026, "month": 2, "day": 28}, "time": {"hours": 0, "minutes": 0, "seconds": 0, "nanos": 0}},
        },
        "windowSizeDays": 1,
        "pageSize": 2,
    }
    assert [p["civilStartTime"] for p in result["rollupDataPoints"]] == ["2026-02-26T00:00:00", "2026-02-27T00:00:00"]
    assert result["rollupDataPoints"][0]["steps"] == {"countSum": "3822"}


def test_daily_summary_splits_long_ranges(api):
    api.handler = lambda request: (200, {"rollupDataPoints": []})
    run(ghm.get_daily_summary("steps", "2026-01-01", "2026-04-30"))  # 120 days, limit 90
    assert [b["pageSize"] for b in api.bodies()] == [90, 30]

    api.requests.clear()
    run(ghm.get_daily_summary("heart-rate", "2026-01-01", "2026-01-20"))  # 20 days, limit 14
    assert [b["pageSize"] for b in api.bodies()] == [14, 6]

    with pytest.raises(ToolError, match="Range too long"):
        run(ghm.get_daily_summary("heart-rate", "2026-01-01", "2026-12-31"))


def test_daily_summary_source_family(api):
    api.handler = lambda request: (200, {})
    run(ghm.get_daily_summary("steps", "2026-02-26", source="google-wearables"))
    assert api.bodies()[0]["dataSourceFamily"] == "users/me/dataSourceFamilies/google-wearables"
    with pytest.raises(ToolError, match="source must be one of"):
        run(ghm.get_daily_summary("steps", "2026-02-26", source="fitbit"))


def test_data_points_uses_reconcile_and_strips_source(api):
    point = {
        "dataPointName": "users/1/dataTypes/sleep/dataPoints/9",
        "dataSource": {"platform": "FITBIT"},
        "sleep": {"interval": {"civilEndTime": {"date": {"year": 2026, "month": 11, "day": 21}, "time": {"hours": 6}}}},
    }
    api.handler = lambda request: (200, {"dataPoints": [point], "nextPageToken": "next"})
    result = run(ghm.get_data_points("sleep", start="2026-11-21", end="2026-11-21", page_size=500))

    url = api.requests[0].url
    assert url.path == "/v4/users/me/dataTypes/sleep/dataPoints:reconcile"
    assert url.params["pageSize"] == "25"  # sleep is capped at 25 by the API
    assert url.params["filter"].startswith('sleep.interval.civil_end_time >= "2026-11-21"')
    assert result["endpoint"] == "reconcile" and result["nextPageToken"] == "next"
    assert "dataSource" not in result["dataPoints"][0]
    assert result["dataPoints"][0]["sleep"]["interval"]["civilEndTime"] == "2026-11-21T06:00:00"

    result = run(ghm.get_data_points("sleep", include_source=True))
    assert result["dataPoints"][0]["dataSource"] == {"platform": "FITBIT"}
    assert "filter" not in api.requests[-1].url.params


def test_data_points_picks_the_endpoint_the_type_supports(api):
    api.handler = lambda request: (200, {"dataPoints": []})
    run(ghm.get_data_points("electrocardiogram"))  # list only
    run(ghm.get_data_points("floors", reconciled=False))  # reconcile only
    run(ghm.get_data_points("steps", reconciled=False))
    assert [r.url.path.rsplit("/", 1)[-1] for r in api.requests] == ["dataPoints", "dataPoints:reconcile", "dataPoints"]


def test_unsupported_and_unknown_types(api):
    with pytest.raises(ToolError, match="only available as a summary"):
        run(ghm.get_data_points("total-calories"))
    with pytest.raises(ToolError, match="does not support dailyRollup"):
        run(ghm.get_daily_summary("sleep", "2026-02-26"))
    with pytest.raises(ToolError, match="Did you mean `body-fat`"):
        run(ghm.get_data_points("body_fat"))
    assert api.requests == []


def test_intraday_summary(api):
    api.handler = lambda request: (200, {"rollupDataPoints": [{"startTime": "x", "steps": {"countSum": "72"}}]})
    result = run(ghm.get_intraday_summary("steps", "2026-03-04T00:00:00+10:00", "2026-03-05T00:00:00+10:00"))
    assert api.requests[0].url.path == "/v4/users/me/dataTypes/steps/dataPoints:rollUp"
    assert api.bodies()[0] == {
        "range": {"startTime": "2026-03-03T14:00:00Z", "endTime": "2026-03-04T14:00:00Z"},
        "windowSize": "3600s",
        "pageSize": 300,
    }
    assert result["count"] == 1

    with pytest.raises(ToolError, match="UTC offset"):
        run(ghm.get_intraday_summary("steps", "2026-03-04T00:00:00", "2026-03-05T00:00:00"))
    with pytest.raises(ToolError, match="at most 14 days"):
        run(ghm.get_intraday_summary("heart-rate", "2026-03-01T00:00:00Z", "2026-03-20T00:00:00Z"))


def test_daily_overview_isolates_failures(api):
    def handler(request):
        if "/sleep/" in request.url.path:
            return 403, error_body(403, "PERMISSION_DENIED", "Missing scope", "MISSING_OAUTH_SCOPE")
        if request.method == "POST":
            return 200, {"rollupDataPoints": [rollup_point(26, 100)]}
        return 200, {"dataPoints": []}

    api.handler = handler
    overview = run(ghm.get_daily_overview("2026-02-26"))
    assert overview["day"] == "2026-02-26"
    assert overview["steps"][0]["steps"] == {"countSum": "100"}
    assert overview["exercise"] == []
    assert "sleep.readonly" in overview["sleep"]["error"]
    assert len(api.requests) == len(ghm.OVERVIEW_TOTALS) + len(ghm.OVERVIEW_RECORDS)


def test_profile_settings_devices(api):
    api.handler = lambda request: (200, {"ok": True})
    run(ghm.get_profile())
    run(ghm.get_settings())
    run(ghm.list_devices(page_size=500))
    assert [r.url.path for r in api.requests] == [
        "/v4/users/me/profile",
        "/v4/users/me/settings",
        "/v4/users/me/pairedDevices",
    ]
    assert api.requests[2].url.params["pageSize"] == "100"


# ----------------------------------------------------------------------- errors and retries


def test_error_messages_explain_the_fix(api):
    api.handler = lambda request: (403, error_body(403, "PERMISSION_DENIED", "Missing scope", "MISSING_OAUTH_SCOPE"))
    with pytest.raises(ToolError, match=r"403 PERMISSION_DENIED.*MISSING_OAUTH_SCOPE.*sleep.readonly"):
        run(ghm.get_data_points("sleep"))

    api.handler = lambda request: (
        400,
        error_body(400, "FAILED_PRECONDITION", "The account is not linked to Google Health.", "ACCOUNT_NOT_LINKED"),
    )
    with pytest.raises(ToolError, match="Google Health mobile app"):
        run(ghm.get_profile())


def test_retries_rate_limits_then_succeeds(api):
    answers = iter([(429, error_body(429, "RESOURCE_EXHAUSTED", "slow down")), (503, {}), (200, {"ok": True})])
    api.handler = lambda request: next(answers)
    assert run(ghm.get_profile()) == {"ok": True}
    assert len(api.requests) == 3


def test_gives_up_after_four_attempts(api):
    api.handler = lambda request: (429, error_body(429, "RESOURCE_EXHAUSTED", "slow down"))
    with pytest.raises(ToolError, match="429"):
        run(ghm.get_profile())
    assert len(api.requests) == 4


# ----------------------------------------------------------------------- tokens and sign-in


class FakeTokenEndpoint:
    def __init__(self, status=200, body=None):
        self.calls = []
        self.status = status
        self.body = body or {"access_token": "fresh-token", "expires_in": 3599, "scope": "s", "token_type": "Bearer"}

    def __call__(self, url, data=None, timeout=None):
        self.calls.append((url, data))
        return httpx.Response(self.status, json=self.body)


def write_tokens(path, **overrides):
    tokens = {"access_token": "stale-token", "expires_at": 0, "refresh_token": "refresh-1", "scope": "s"}
    tokens.update(overrides)
    Path(path).write_text(json.dumps(tokens))


def test_expired_access_token_is_refreshed_and_saved(api, monkeypatch):
    monkeypatch.delenv("GOOGLE_HEALTH_ACCESS_TOKEN")
    endpoint = FakeTokenEndpoint()
    monkeypatch.setattr(ghm.httpx, "post", endpoint)
    write_tokens(ghm._token_path())

    run(ghm.get_profile())

    assert endpoint.calls == [
        (
            ghm.TOKEN_URL,
            {
                "grant_type": "refresh_token",
                "refresh_token": "refresh-1",
                "client_id": "client-id",
                "client_secret": "client-secret",
            },
        )
    ]
    assert api.requests[0].headers["authorization"] == "Bearer fresh-token"
    saved = ghm.load_tokens()
    assert saved["access_token"] == "fresh-token"
    assert saved["refresh_token"] == "refresh-1"  # kept: the refresh response did not include one
    assert saved["expires_at"] > time.time() + 3000
    assert stat.S_IMODE(os.stat(ghm._token_path()).st_mode) == 0o600


def test_valid_access_token_is_reused(api, monkeypatch):
    monkeypatch.delenv("GOOGLE_HEALTH_ACCESS_TOKEN")
    endpoint = FakeTokenEndpoint()
    monkeypatch.setattr(ghm.httpx, "post", endpoint)
    write_tokens(ghm._token_path(), access_token="good-token", expires_at=time.time() + 3000)
    run(ghm.get_profile())
    assert endpoint.calls == []
    assert api.requests[0].headers["authorization"] == "Bearer good-token"


def test_401_forces_one_refresh(api, monkeypatch):
    monkeypatch.delenv("GOOGLE_HEALTH_ACCESS_TOKEN")
    endpoint = FakeTokenEndpoint()
    monkeypatch.setattr(ghm.httpx, "post", endpoint)
    write_tokens(ghm._token_path(), access_token="revoked-token", expires_at=time.time() + 3000)
    api.handler = lambda request: (
        (200, {"ok": True})
        if request.headers["authorization"] == "Bearer fresh-token"
        else (401, error_body(401, "UNAUTHENTICATED", "bad token"))
    )
    assert run(ghm.get_profile()) == {"ok": True}
    assert len(endpoint.calls) == 1 and len(api.requests) == 2


def test_rejected_refresh_token_asks_to_sign_in_again(api, monkeypatch):
    monkeypatch.delenv("GOOGLE_HEALTH_ACCESS_TOKEN")
    endpoint = FakeTokenEndpoint(400, {"error": "invalid_grant", "error_description": "Token has been expired or revoked."})
    monkeypatch.setattr(ghm.httpx, "post", endpoint)
    write_tokens(ghm._token_path())
    with pytest.raises(ToolError, match="refresh token.*google_health_mcp.py auth"):
        run(ghm.get_profile())
    assert api.requests == []


def test_not_signed_in(api, monkeypatch):
    monkeypatch.delenv("GOOGLE_HEALTH_ACCESS_TOKEN")
    with pytest.raises(ToolError, match="Not connected to Google Health yet"):
        run(ghm.get_profile())
    status = run(ghm.connection_status())
    assert status["signed_in"] is False and status["oauth_client_configured"] is True


def test_missing_client_config(api, monkeypatch):
    monkeypatch.delenv("GOOGLE_HEALTH_CLIENT_ID")
    with pytest.raises(ToolError, match="GOOGLE_HEALTH_CLIENT_ID"):
        run(ghm.start_auth())


def test_auth_url_matches_googles_documented_request(api):
    url, state = ghm.build_auth_url()
    parsed = urlparse(url)
    query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
    assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == "https://accounts.google.com/o/oauth2/v2/auth"
    assert query == {
        "client_id": "client-id",
        "redirect_uri": "https://www.google.com",
        "response_type": "code",
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
        "scope": " ".join(
            f"https://www.googleapis.com/auth/googlehealth.{name}.readonly"
            for name in ("activity_and_fitness", "health_metrics_and_measurements", "sleep", "nutrition", "profile", "settings")
        ),
    }
    assert "writeonly" not in url


def test_scopes_can_be_overridden(api, monkeypatch):
    monkeypatch.setenv("GOOGLE_HEALTH_SCOPES", "sleep, ecg.readonly")
    assert ghm._scopes() == [
        "https://www.googleapis.com/auth/googlehealth.sleep.readonly",
        "https://www.googleapis.com/auth/googlehealth.ecg.readonly",
    ]


def test_paste_sign_in_through_tools(api, monkeypatch):
    monkeypatch.delenv("GOOGLE_HEALTH_ACCESS_TOKEN")
    endpoint = FakeTokenEndpoint(
        body={
            "access_token": "new-access",
            "refresh_token": "new-refresh",
            "expires_in": 3599,
            "refresh_token_expires_in": 604799,
            "scope": "https://www.googleapis.com/auth/googlehealth.sleep.readonly",
        }
    )
    monkeypatch.setattr(ghm.httpx, "post", endpoint)

    started = run(ghm.start_auth())
    state = parse_qs(urlparse(started["auth_url"]).query)["state"][0]
    assert "finish_auth" in started["next_step"]

    with pytest.raises(ToolError, match="state"):
        run(ghm.finish_auth("https://www.google.com/?state=wrong&code=abc"))
    assert endpoint.calls == []

    finished = run(ghm.finish_auth(f"https://www.google.com/?state={state}&code=4/abc&scope=x"))
    assert finished == {"signed_in": True, "granted_scopes": ["sleep.readonly"]}
    assert endpoint.calls[0][1] == {
        "grant_type": "authorization_code",
        "code": "4/abc",
        "redirect_uri": "https://www.google.com",
        "client_id": "client-id",
        "client_secret": "client-secret",
    }
    saved = ghm.load_tokens()
    assert saved["refresh_token"] == "new-refresh" and saved["refresh_token_expires_at"] > time.time()

    api.handler = lambda request: (200, {"name": "users/me/identity", "healthUserId": "1"})
    status = run(ghm.connection_status())
    assert status["signed_in"] and status["linked_to_google_health"]
    assert status["granted_scopes"] == ["sleep.readonly"]
    assert "new-access" not in json.dumps(status) and "new-refresh" not in json.dumps(status)


def test_denied_consent(api):
    with pytest.raises(ghm.AuthError, match="access_denied"):
        ghm.complete_auth("https://www.google.com/?error=access_denied&state=x", "x")


def test_client_secrets_file_and_loopback_port(api, monkeypatch, tmp_path):
    monkeypatch.delenv("GOOGLE_HEALTH_CLIENT_ID")
    monkeypatch.delenv("GOOGLE_HEALTH_CLIENT_SECRET")
    secrets_file = tmp_path / "client_secret.json"
    secrets_file.write_text(
        json.dumps({"installed": {"client_id": "file-id", "client_secret": "file-secret", "redirect_uris": ["http://localhost"]}})
    )
    monkeypatch.setenv("GOOGLE_HEALTH_CLIENT_SECRETS_FILE", str(secrets_file))
    assert ghm.client_config() == {
        "client_id": "file-id",
        "client_secret": "file-secret",
        "redirect_uri": "http://localhost:8765",
    }


def test_loopback_listener_captures_the_redirect():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    redirect = f"http://localhost:{port}/oauth2callback"
    captured = {}
    listener = threading.Thread(target=lambda: captured.update(query=ghm.wait_for_loopback(redirect, timeout=10)))
    listener.start()
    with httpx.Client(trust_env=False) as browser:
        for _ in range(50):
            try:
                assert browser.get(f"http://127.0.0.1:{port}/favicon.ico").status_code == 404
                break
            except httpx.ConnectError:
                time.sleep(0.1)
        assert browser.get(f"http://127.0.0.1:{port}/oauth2callback?state=s&code=c").status_code == 200
    listener.join(timeout=10)
    assert captured["query"] == "?state=s&code=c"


# ----------------------------------------------------------------------- MCP wiring


def test_tools_are_served_over_mcp(api):
    api.handler = lambda request: (200, {"rollupDataPoints": [rollup_point(26, 3822)]})

    async def scenario():
        async with Client(ghm.mcp) as client:
            tools = {tool.name: tool for tool in await client.list_tools()}
            summary = await client.call_tool("get_daily_summary", {"data_type": "steps", "start_date": "2026-02-26"})
            catalogue = await client.call_tool("list_data_types", {})
            failure = await client.call_tool("get_data_points", {"data_type": "nope"}, raise_on_error=False)
            return tools, summary, catalogue, failure

    tools, summary, catalogue, failure = run(scenario())
    assert set(tools) == {
        "connection_status",
        "start_auth",
        "finish_auth",
        "list_data_types",
        "get_data_points",
        "get_daily_summary",
        "get_intraday_summary",
        "get_daily_overview",
        "get_profile",
        "get_settings",
        "list_devices",
    }
    assert tools["get_daily_summary"].annotations.read_only_hint is True
    assert summary.structured_content["rollupDataPoints"][0]["steps"] == {"countSum": "3822"}
    assert len(catalogue.structured_content["data_types"]) == len(ghm.DATA_TYPES) == 40
    assert failure.is_error and "Unknown data type" in failure.content[0].text
