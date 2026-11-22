# mcp

Small MCP playground.

| File | What it is |
|---|---|
| `google_health_mcp.py` | MCP server for your Google Health data (Fitbit / Pixel Watch / Google Health app) |
| `server.py` | Demo MCP server with utility tools |
| `llm.py` | Terminal chat client that connects an LLM (via OpenRouter) to `server.py` |

## Google Health MCP server

`https://healthdevelopers.googleapis.com/mcp` is Google's **documentation** MCP server. It has two tools
(`search_health_docs`, `get_health_docs`), needs no sign-in and holds no personal data
([Google's description](https://developers.google.com/health/mcp)).

Your data lives behind the [Google Health API](https://developers.google.com/health/reference/rest)
(`https://health.googleapis.com/v4`), which needs a Google sign-in. `google_health_mcp.py` gives you both in one
server: it reads your data from the API and passes Google's two documentation tools through.

It only requests read-only scopes and has no tools that write or delete health data.

### Tools

| Tool | Use |
|---|---|
| `get_daily_overview` | One day at a glance: steps, distance, floors, calories, active zone minutes, heart rate, resting heart rate, sleep, workouts |
| `get_daily_summary` | Per-day totals/averages over a date range (trends) |
| `get_intraday_summary` | A metric in fixed time windows, e.g. hourly steps |
| `get_data_points` | Individual records: sleep sessions, workouts, weight entries, samples |
| `list_data_types` | The 40 readable data types and which tool reads each |
| `get_profile`, `get_settings`, `list_devices` | Profile, settings, paired trackers and watches |
| `connection_status`, `start_auth`, `finish_auth` | Check and complete the Google sign-in |
| `search_health_docs`, `get_health_docs` | Google's documentation tools, proxied |

### Setup

Steps 1–4 follow Google's [setup guide](https://developers.google.com/health/setup).

1. **Link your account.** Sign in to the Google Health mobile app with the Google Account you want to read.
   Without this the API answers `ACCOUNT_NOT_LINKED`.
2. **Create an OAuth client.** On the setup guide, use *Enable the API and get an OAuth 2.0 Client ID*: choose
   **Web Server** and enter `https://www.google.com` as the authorized redirect URI. Copy the client ID and secret.
3. **Add yourself as a test user** on the [Audience](https://console.developers.google.com/auth/audience) page.
4. **Add the scopes** on the [Data Access](https://console.developers.google.com/auth/scopes) page: search
   "Google Health API" and pick the `.readonly` scopes for activity and fitness, health metrics and measurements,
   sleep, nutrition, profile and settings.
5. **Configure and sign in:**

   ```bash
   pip install -r requirements.txt
   cp .env.example .env          # fill in GOOGLE_HEALTH_CLIENT_ID and GOOGLE_HEALTH_CLIENT_SECRET
   python google_health_mcp.py auth
   ```

   Open the printed URL, approve, then paste back the address your browser lands on. Tokens are saved to
   `~/.config/google-health-mcp/token.json` (readable only by you). `python google_health_mcp.py status` shows
   the result.

Google's docs state that while the OAuth consent screen is in **Testing** status, the sign-in expires after
7 days; run `auth` again, or publish the app to stop that.

### Connect a client

Claude Code, started in this folder, picks the server up from `.mcp.json` (it asks you to approve it once).
To add it elsewhere:

```bash
claude mcp add google-health -- uv run /absolute/path/to/google_health_mcp.py
```

Claude Desktop (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "google-health": {
      "command": "uv",
      "args": ["run", "/absolute/path/to/google_health_mcp.py"]
    }
  }
}
```

`uv run` installs the dependencies listed at the top of the script. Without `uv`, use
`python /absolute/path/to/google_health_mcp.py` from an environment that has `requirements.txt` installed.

### Options

Set these in `.env` (see `.env.example`):

| Variable | Purpose |
|---|---|
| `GOOGLE_HEALTH_CLIENT_ID`, `GOOGLE_HEALTH_CLIENT_SECRET` | OAuth client (required) |
| `GOOGLE_HEALTH_CLIENT_SECRETS_FILE` | Downloaded credentials JSON, instead of the two above |
| `GOOGLE_HEALTH_REDIRECT_URI` | Default `https://www.google.com`. A registered `http://localhost:PORT/...` URI makes sign-in finish by itself |
| `GOOGLE_HEALTH_SCOPES` | Read scopes to request, short names. Add `ecg` or `irn` for ECG / irregular rhythm data |
| `GOOGLE_HEALTH_TOKEN_FILE` | Where tokens are stored |
| `GOOGLE_HEALTH_DOCS_MCP_URL` | `off` removes the documentation tools |

### Tests

```bash
python -m pytest tests
```

The tests run offline against a mocked API.
