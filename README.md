# ChromiumWebMCP

A real Chromium browser for AI agents, with human handoff for CAPTCHAs, logins
and 2FA.

Self-hosted. One container. 37 browser tools over MCP, plus a live desktop
stream a human can take over when the agent gets stuck.

Built on [`lscr.io/linuxserver/ungoogled-chromium`](https://github.com/linuxserver/docker-ungoogled-chromium)
(Selkies), with [`chrome-devtools-mcp`](https://github.com/ChromeDevTools/chrome-devtools-mcp)
providing the browser tools.

## Quick start

```bash
git clone https://github.com/ChromiumWebMCP/ChromiumWebMCP
cd ChromiumWebMCP
cp .env.example .env
docker compose up -d
```

Then:

```bash
curl http://localhost:8080/healthz
```

MCP endpoint: `http://localhost:8080/mcp`
Desktop stream: `https://localhost:3001` (self-signed cert)

## Endpoints

| Path | Purpose |
|---|---|
| `GET /` | Landing, lists what is available |
| `POST /mcp` | MCP over streamable HTTP (37 tools) |
| `POST /handoff` | Mint a handoff token, returns a URL |
| `GET /s/{token}/` | Proxied Selkies viewer, WebSocket included |
| `GET /healthz` | Liveness plus cgroup memory pressure |
| `GET /sessions` | Open handoff grants |

## Human handoff

When an agent hits a CAPTCHA, a login, or a 2FA prompt, it calls `POST /handoff`
and gets back a URL. A human opens it, lands on the live browser, does the
thing, and the agent continues in the same session.

The viewer is reverse-proxied under `/s/{token}/`, including the WebSocket that
carries the video stream, so a human reaches it through the same port as the
MCP server. Assets are served from the same mount.

We do **not** proxy the target site under our own domain. That breaks CSP,
cookies and WebSockets, and looks like phishing. The handoff URL points at our
own viewer, not at `some-site.com`.

## Architecture

```
:8080  our server
  /            landing
  /mcp         reverse proxy -> supergateway -> chrome-devtools-mcp
  /handoff     mint a handoff token
  /s/{token}/  reverse proxy -> Selkies, WebSocket included
  /healthz     liveness + memory pressure

:8090  supergateway (streamable HTTP) -> chrome-devtools-mcp (stdio)
:9222  Chromium CDP (loopback only)
:3001  Selkies desktop stream
```

### Why supergateway

`chrome-devtools-mcp` is a stdio server. `supergateway` exposes it over
streamable HTTP in one command, so we do not reimplement 37 browser tools. Our
own server only handles the handoff proxy, health, and optional charging.

### Why everything is in one container

Chrome ignores `--remote-debugging-address` and always binds CDP to
`127.0.0.1`. So `chrome-devtools-mcp` must run in the same container as the
browser. Measured, not assumed.

## Memory

The browser needs **1.5 GB** to be usable. Measured, see `bench/RESULTS.md`.

At 512 MB it does not OOM-kill — it thrashes into permanent reclaim while still
reporting `running`. That is why `/healthz` reports `degraded` from
`memory.events`, not from process liveness. A liveness-only check goes green
while the browser is unusable.

Default limit in compose is 2 GB, which leaves headroom for video.

## Security

The container gives whoever reaches the GUI a terminal with passwordless
`sudo`. Do not expose port 3001 to the internet without protection.

Set `CUSTOM_USER` and `PASSWORD` in `.env` to enable HTTP basic auth on the
stream, and put a reverse proxy with real authentication in front for anything
public.

## Configuration

All settings are environment variables; see `.env.example`.

| Variable | Default | Purpose |
|---|---|---|
| `CWMCP_PORT` | `8080` | MCP and handoff port |
| `CWMCP_SELKIES_PORT` | `3001` | Desktop stream port |
| `CWMCP_PUBLIC_URL` | derived | Base URL for handoff links |
| `CWMCP_MEMORY_LIMIT` | `2g` | Container memory limit |
| `CWMCP_CHARGING` | `false` | Pay-per-event charging |
| `CUSTOM_USER` / `PASSWORD` | empty | Selkies basic auth |

## Development

```bash
docker build -t chromium-web-mcp:dev .
CWMCP_IMAGE=chromium-web-mcp:dev docker compose up -d
```

CI builds and pushes to Docker Hub and GHCR on every push to `main`, and on
tags. Requires `DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN` secrets.

## Layout

```
Dockerfile            linuxserver base + Node 22 + MCP packages
docker-compose.yml    ports, memory limit, healthcheck
app/server.py         MCP proxy, handoff proxy, health, charging
service/run           s6: wait for CDP -> supergateway -> server
bench/                memory measurement harness and results
.github/workflows/    build and push
```

## Licence

MIT
