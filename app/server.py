#!/usr/bin/env python3
"""
ChromiumWebMCP server.

Self-hosted. Runs inside the container next to Chromium and Selkies, and owns:

  /            landing
  /mcp         MCP over streamable HTTP (proxied to supergateway)
  /handoff     mint a handoff token (POST)
  /s/{token}/  reverse proxy to Selkies, WebSocket included
  /healthz     liveness + cgroup memory pressure
  /sessions    open handoff grants

The browser tools are NOT implemented here. They come from chrome-devtools-mcp
via supergateway. This process only does what that stack cannot: the handoff
proxy, health, and optional pay-per-event charging.

Because we self-host, Selkies is reachable on its own port, so the handoff
proxy forwards to it properly -- including the WebSocket upgrade that carries
the video stream.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket

# --------------------------------------------------------------------- config

PORT = int(os.environ.get("CWMCP_PORT") or "8080")
CDP_URL = os.environ.get("CWMCP_CDP_URL", "http://127.0.0.1:9222")

# Selkies serves HTTPS on 3001 with a self-signed cert by default.
SELKIES_SCHEME = os.environ.get("CWMCP_SELKIES_SCHEME", "https")
SELKIES_HOST = os.environ.get("CWMCP_SELKIES_HOST", "127.0.0.1")
SELKIES_PORT = int(os.environ.get("CWMCP_SELKIES_PORT") or "3001")
SELKIES_BASE = f"{SELKIES_SCHEME}://{SELKIES_HOST}:{SELKIES_PORT}"

SUPERGATEWAY_PORT = int(os.environ.get("CWMCP_GATEWAY_PORT") or "8090")

# Optional pay-per-event charging. Off unless explicitly enabled.
CHARGING_ENABLED = os.environ.get("CWMCP_CHARGING", "false").lower() == "true"
APIFY_TOKEN = os.environ.get("APIFY_TOKEN")
ACTOR_RUN_ID = os.environ.get("ACTOR_RUN_ID")
EVENT_TOOL_CALL = os.environ.get("CWMCP_EVENT_TOOL_CALL", "tool-call")
EVENT_SESSION = os.environ.get("CWMCP_EVENT_SESSION", "session-start")

# Public base URL for handoff links. Falls back to the request host.
PUBLIC_URL = os.environ.get("CWMCP_PUBLIC_URL", "").rstrip("/")

# ------------------------------------------------------------------- sessions


@dataclass
class Session:
    token: str
    created: float = field(default_factory=time.time)
    last_seen: float = field(default_factory=time.time)
    user_id: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "token": self.token[:8] + "...",
            "age_s": round(time.time() - self.created, 1),
            "user_id": self.user_id,
        }


SESSIONS: dict[str, Session] = {}


# ------------------------------------------------------------------- charging


async def charge(request_id: str | None, event: str, count: int = 1) -> bool:
    """Charge one pay-per-event event. Never raises: billing must not break serving."""
    if not CHARGING_ENABLED or not (APIFY_TOKEN and ACTOR_RUN_ID) or not request_id:
        return True
    url = f"https://api.apify.com/v2/actor-runs/{ACTOR_RUN_ID}/charge"
    headers = {
        "Authorization": f"Bearer {APIFY_TOKEN}",
        "Content-Type": "application/json",
        "idempotency-key": f"{request_id}:{event}",
    }
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.post(
                url,
                json={"eventName": event, "count": count, "requestId": request_id},
                headers=headers,
            )
        if r.status_code >= 400:
            print(f"[cwmcp] charge failed {r.status_code}: {r.text[:200]}", flush=True)
            return False
        return True
    except Exception as e:  # noqa: BLE001
        print(f"[cwmcp] charge error: {e}", flush=True)
        return False


# -------------------------------------------------------------------- helpers


def cgroup_memory() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name, path in (
        ("current", "/sys/fs/cgroup/memory.current"),
        ("peak", "/sys/fs/cgroup/memory.peak"),
        ("max", "/sys/fs/cgroup/memory.max"),
    ):
        try:
            with open(path) as f:
                v = f.read().strip()
            out[name] = int(v) if v.isdigit() else v
        except OSError:
            pass
    try:
        with open("/sys/fs/cgroup/memory.events") as f:
            ev = {}
            for line in f:
                p = line.split()
                if len(p) == 2 and p[1].isdigit():
                    ev[p[0]] = int(p[1])
            out["events"] = ev
    except OSError:
        pass
    for k in ("current", "peak", "max"):
        if isinstance(out.get(k), int):
            out[k + "_mb"] = round(out[k] / 1048576, 1)
    return out


async def cdp_ready() -> bool:
    try:
        async with httpx.AsyncClient(timeout=3) as c:
            r = await c.get(f"{CDP_URL}/json/version")
            return r.status_code == 200
    except Exception:  # noqa: BLE001
        return False


async def focus_browser() -> bool:
    """Raise the Chromium window so screenshots capture the page, not the desktop.

    Selkies runs a Wayland compositor (labwc). Chrome's CDP screenshot captures
    the page surface, but a window that is not mapped or focused can come back
    blank or show whatever is on top. xdotool is present in the base image.
    """
    try:
        proc = await asyncio.create_subprocess_exec(
            "xdotool",
            "search",
            "--onlyvisible",
            "--class",
            "chrom",
            "windowactivate",
            "--sync",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await asyncio.wait_for(proc.wait(), timeout=5)
        return proc.returncode == 0
    except Exception:  # noqa: BLE001
        return False


def base_url(request: Request) -> str:
    if PUBLIC_URL:
        return PUBLIC_URL
    return str(request.base_url).rstrip("/")


# --------------------------------------------------------------------- routes


async def index(request: Request) -> Response:
    return JSONResponse(
        {
            "name": "ChromiumWebMCP",
            "status": "ok",
            "mcp": "/mcp",
            "handoff": "/handoff",
            "viewer": "/s/{token}/",
            "charging": CHARGING_ENABLED,
        }
    )


async def healthz(request: Request) -> Response:
    ready = await cdp_ready()
    mem = cgroup_memory()
    reclaim = mem.get("events", {}).get("max", 0)
    return JSONResponse(
        {
            "cdp": ready,
            "memory": mem,
            "reclaim_events": reclaim,
            "degraded": reclaim > 100_000,
            "sessions": len(SESSIONS),
        },
        status_code=200 if ready else 503,
    )


async def sessions(request: Request) -> Response:
    return JSONResponse({"sessions": [s.to_json() for s in SESSIONS.values()]})


async def create_handoff(request: Request) -> Response:
    token = secrets.token_urlsafe(24)
    SESSIONS[token] = Session(token=token, user_id=request.headers.get("x-apify-user-id"))
    await charge(request.headers.get("x-actor-request-id"), EVENT_SESSION)
    return JSONResponse(
        {
            "token": token,
            "url": f"{base_url(request)}/s/{token}/",
            "note": "Open this to take over the live browser session.",
        }
    )


async def mcp_proxy(request: Request) -> Response:
    body = await request.body()
    if body:
        await charge(request.headers.get("x-actor-request-id"), EVENT_TOOL_CALL)

    # Screenshots capture the compositor surface, so the browser window must be
    # raised first or the image shows the bare desktop.
    if b"take_screenshot" in body or b"take_snapshot" in body:
        await focus_browser()

    url = f"http://127.0.0.1:{SUPERGATEWAY_PORT}{request.url.path}"
    if request.url.query:
        url += "?" + request.url.query
    headers = {
        k: v
        for k, v in request.headers.items()
        if k.lower() not in ("host", "content-length", "connection")
    }
    try:
        async with httpx.AsyncClient(timeout=None) as c:
            up = await c.request(request.method, url, content=body, headers=headers)
    except Exception as e:  # noqa: BLE001
        return JSONResponse(
            {"error": "mcp upstream unavailable", "detail": str(e)}, status_code=502
        )
    return Response(
        content=up.content,
        status_code=up.status_code,
        headers={
            k: v
            for k, v in up.headers.items()
            if k.lower() not in ("content-length", "transfer-encoding", "connection")
        },
        media_type=up.headers.get("content-type"),
    )


# ------------------------------------------------------- Selkies reverse proxy
#
# Selkies serves its UI and assets over HTTPS on 3001 and opens a WebSocket for
# the video stream. We forward both under /s/{token}/ so a human reaches the
# live browser through the single public port.

_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "host",
    # httpx transparently decompresses the body, so forwarding the original
    # encoding header would make the client try to gunzip plain bytes.
    "content-encoding",
    "content-length",
}


def _check_token(token: str) -> Session | None:
    s = SESSIONS.get(token)
    if s:
        s.last_seen = time.time()
    return s


async def viewer(request: Request) -> Response:
    """HTTP side of the Selkies proxy."""
    token = request.path_params["token"]
    if _check_token(token) is None:
        return PlainTextResponse("Unknown or expired handoff token.\n", status_code=404)

    rest = request.path_params.get("rest", "")
    url = f"{SELKIES_BASE}/{rest}"
    if request.url.query:
        url += "?" + request.url.query

    headers = {k: v for k, v in request.headers.items() if k.lower() not in _HOP}
    try:
        async with httpx.AsyncClient(timeout=30, verify=False) as c:
            up = await c.request(
                request.method, url, content=await request.body(), headers=headers
            )
    except Exception as e:  # noqa: BLE001
        return PlainTextResponse(f"Selkies unreachable: {e}\n", status_code=502)

    out_headers = {k: v for k, v in up.headers.items() if k.lower() not in _HOP}
    ctype = up.headers.get("content-type", "")
    body = up.content
    # Selkies uses absolute paths; rewrite them under our token prefix so assets
    # and API calls stay inside the proxied mount.
    if any(t in ctype for t in ("text/html", "javascript", "text/css")):
        try:
            text = body.decode("utf-8")
            text = text.replace('href="/', f'href="/s/{token}/')
            text = text.replace('src="/', f'src="/s/{token}/')
            text = text.replace("url(/", f"url(/s/{token}/")
            body = text.encode("utf-8")
        except UnicodeDecodeError:
            pass
    return Response(content=body, status_code=up.status_code, headers=out_headers)


async def viewer_ws(ws: WebSocket) -> None:
    """WebSocket side: the Selkies video stream."""
    import ssl

    import websockets

    token = ws.path_params["token"]
    if _check_token(token) is None:
        await ws.close(code=1008)
        return

    await ws.accept()
    rest = ws.path_params.get("rest", "")
    target = f"wss://{SELKIES_HOST}:{SELKIES_PORT}/{rest}"
    if ws.url.query:
        target += "?" + ws.url.query

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE

    try:
        async with websockets.connect(
            target, ssl=ctx, max_size=None, ping_interval=None
        ) as upstream:

            async def to_upstream() -> None:
                try:
                    while True:
                        msg = await ws.receive()
                        if msg.get("type") == "websocket.disconnect":
                            break
                        if msg.get("bytes") is not None:
                            await upstream.send(msg["bytes"])
                        elif msg.get("text") is not None:
                            await upstream.send(msg["text"])
                except Exception:  # noqa: BLE001
                    pass

            async def to_client() -> None:
                try:
                    async for m in upstream:
                        if isinstance(m, bytes):
                            await ws.send_bytes(m)
                        else:
                            await ws.send_text(m)
                except Exception:  # noqa: BLE001
                    pass

            await asyncio.gather(to_upstream(), to_client())
    except Exception as e:  # noqa: BLE001
        print(f"[cwmcp] ws proxy error: {e}", flush=True)
    finally:
        try:
            await ws.close()
        except Exception:  # noqa: BLE001
            pass


routes = [
    Route("/", index, methods=["GET"]),
    Route("/healthz", healthz, methods=["GET"]),
    Route("/sessions", sessions, methods=["GET"]),
    Route("/handoff", create_handoff, methods=["POST"]),
    Route("/s/{token}", viewer, methods=["GET"]),
    Route("/s/{token}/{rest:path}", viewer, methods=["GET", "POST", "PUT", "DELETE"]),
    Route("/mcp", mcp_proxy, methods=["GET", "POST", "DELETE"]),
    Route("/mcp/{rest:path}", mcp_proxy, methods=["GET", "POST", "DELETE"]),
    WebSocketRoute("/s/{token}/", viewer_ws),
    WebSocketRoute("/s/{token}/{rest:path}", viewer_ws),
]

app = Starlette(routes=routes)


if __name__ == "__main__":
    print(f"[cwmcp] listening on 0.0.0.0:{PORT}", flush=True)
    print(f"[cwmcp] cdp={CDP_URL} gateway=127.0.0.1:{SUPERGATEWAY_PORT}", flush=True)
    print(f"[cwmcp] selkies={SELKIES_BASE} charging={CHARGING_ENABLED}", flush=True)
    uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="info")
