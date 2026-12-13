# ChromiumWebMCP
#
# A real Chromium browser for AI agents, with human handoff.
#
# Base: linuxserver ungoogled-chromium (Selkies). It runs s6-overlay as PID 1
# and brings up Xwayland, Chromium and the Selkies stream on 3001.
#
# We add:
#   - Node.js (for chrome-devtools-mcp + supergateway)
#   - chrome-devtools-mcp, attached to the running Chromium over CDP
#   - supergateway, exposing that stdio server as streamable HTTP
#   - our own server: MCP proxy, handoff proxy, health, optional charging

FROM lscr.io/linuxserver/ungoogled-chromium:latest

LABEL org.opencontainers.image.title="ChromiumWebMCP" \
      org.opencontainers.image.description="A real Chromium browser for AI agents, with human handoff" \
      org.opencontainers.image.source="https://github.com/ChromiumWebMCP/ChromiumWebMCP" \
      org.opencontainers.image.licenses="MIT"

# --- Node.js -------------------------------------------------------------
# The base image already configures the NodeSource node_22.x repo, it just does
# not install node.
RUN apt-get update && apt-get install -y --no-install-recommends nodejs \
    && node --version && npm --version \
    && rm -rf /var/lib/apt/lists/*

# --- MCP tooling ---------------------------------------------------------
RUN npm install -g --no-fund --no-audit \
        chrome-devtools-mcp@latest \
        supergateway@latest \
    && which chrome-devtools-mcp supergateway

# --- Python deps for our server ------------------------------------------
# mcp 2.x pulls httpx2, but our proxy uses the classic httpx API. websockets is
# needed for the Selkies video stream proxy.
RUN python3 -m pip install --no-cache-dir --break-system-packages \
        "httpx>=0.27" "uvicorn>=0.30" "starlette>=0.37" "websockets>=13" \
    && python3 -c "import httpx, uvicorn, starlette, websockets; print('py deps ok')"

# --- application ---------------------------------------------------------
COPY app/ /app/
RUN chmod -R 755 /app

# Chromium must expose CDP on loopback so chrome-devtools-mcp can attach.
# --remote-debugging-address is ignored by modern Chrome, so we stay on loopback
# and everything that needs CDP runs inside this container.
ENV CHROME_CLI="--remote-debugging-port=9222 --enable-low-end-device-mode --renderer-process-limit=1 --no-first-run --no-default-browser-check --force-renderer-accessibility"

# Our server. 8080 is the MCP/handoff port; Selkies keeps 3001.
ENV CWMCP_PORT=8080
ENV CWMCP_CDP_URL=http://127.0.0.1:9222
ENV CWMCP_GATEWAY_PORT=8090
ENV CWMCP_SELKIES_SCHEME=https
ENV CWMCP_SELKIES_HOST=127.0.0.1
ENV CWMCP_SELKIES_PORT=3001

# Keep the base image's /init entrypoint so s6 brings up the desktop.
# Our service is dropped into /custom-services.d/ and started by s6.
COPY service/ /custom-services.d/
RUN chmod -R 755 /custom-services.d

EXPOSE 8080 3001

HEALTHCHECK --interval=30s --timeout=10s --start-period=120s --retries=3 \
    CMD curl -sf http://127.0.0.1:8080/healthz >/dev/null || exit 1
