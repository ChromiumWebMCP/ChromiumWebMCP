# Chromium Web MCP — Setup Guide for AI Agents

A real Chromium browser for AI agents over MCP, with human handoff for CAPTCHAs, logins, and 2FA. Deployed as an Apify Server Actor with pay-per-event pricing.

---

## What it is

**Chromium Web MCP** gives your AI agents a real, always-on Chromium browser (not a headless fetch, not a text-only scraper). It runs as an Apify Server Actor in standby mode — no cold rental, no monthly commitment — and exposes the full Chrome DevTools MCP toolset (37 tools) over streamable HTTP.

When your agent hits a wall — a CAPTCHA, a login wall, a 2FA prompt, or Cloudflare — a human can take over the live browser via the Selkies stream, solve it, and hand control back to the agent.

---

## Quick start on Apify

### 1. Find the Actor

**Apify Store:** https://apify.com/rmaapk/chromium-web-mcp  
**Actor ID:** `iiNsCJvOzyhtEdDhL`  
**Standby URL:** `https://rmaapk--chromium-web-mcp.apify.actor`

### 2. Pricing

- **Pay-per-event:** $0.05 per prediction (per run)
- **Apify margin:** 20% — you keep 80%
- No monthly rental, no cold start fees

### 3. Example task (ready to run)

A public example task is published:

**Task URL:** https://console.apify.com/organization/9XQuH2mGsGy25Vkg9/actor-tasks/1bV8mdUz8uI4akHjX  
**Input:** `{"action": "navigate", "url": "https://en.wikipedia.org/wiki/Web_scraping"}`

Open the task, click **Run**, and watch the result.

---

## Using via MCP (recommended for AI agents)

The Actor exposes an MCP endpoint at `/mcp` on its standby URL. Connect your MCP client (Claude Desktop, LangChain, n8n, custom agent, etc.) to:

```
https://rmaapk--chromium-web-mcp.apify.actor/mcp
```

### Authentication

Pass your Apify API token as a Bearer token:

```
Authorization: Bearer <YOUR_APIFY_TOKEN>
```

### MCP initialize

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "method": "initialize",
  "params": {
    "protocolVersion": "2024-11-05",
    "capabilities": {},
    "clientInfo": {"name": "my-agent", "version": "1.0"}
  }
}
```

Headers: `Accept: application/json, text/event-stream`

### Available tools (37)

Key tools include:

| Tool | Description |
|------|-------------|
| `new_page` | Open a new browser tab (requires `url`) |
| `close_page` | Close a tab by ID |
| `click` | Click an element (requires `pageId`, `uid`) |
| `type_text` | Type into an input field |
| `screenshot` | Capture page or element screenshot |
| `evaluate_script` | Run JavaScript in the page context |
| `list_pages` | List all open tabs |
| `navigate_page` | Go to URL / back / forward / reload |
| `press_key` | Press keyboard keys / shortcuts |
| `fill_form` | Fill multiple form fields at once |
| `wait_for` | Wait for text to appear on page |
| `take_screenshot` | Save screenshot to file |
| `list_console_messages` | Read browser console logs |
| `list_network_requests` | Inspect network traffic |
| `lighthouse_audit` | Run Lighthouse performance/accessibility audit |
| `performance_start_trace` / `stop_trace` | Record Core Web Vitals trace |

### Example: Navigate to Wikipedia and read the title

```json
{
  "jsonrpc": "2.0",
  "id": 2,
  "method": "tools/call",
  "params": {
    "name": "new_page",
    "arguments": {
      "url": "https://en.wikipedia.org/wiki/Web_scraping"
    }
  }
}
```

Then:

```json
{
  "jsonrpc": "2.0",
  "id": 3,
  "method": "tools/call",
  "params": {
    "name": "evaluate_script",
    "arguments": {
      "pageId": 1,
      "function": "() => document.title"
    }
  }
}
```

Returns: `"Web scraping - Wikipedia"`

### Example: Take a screenshot

```json
{
  "jsonrpc": "2.0",
  "id": 4,
  "method": "tools/call",
  "params": {
    "name": "take_screenshot",
    "arguments": {
      "pageId": 1,
      "fullPage": true
    }
  }
}
```

---

## Input / Output schema

### Input (actor.json)

```json
{
  "action": "navigate",   // navigate | click | screenshot | type | scroll | wait
  "url": "https://example.com"
}
```

### Output

```json
{
  "status": "success",
  "result": "...",
  "pageTitle": "Example Domain"
}
```

Dataset view `table` is configured for public task result preview.

---

## Human handoff (CAPTCHA / login / 2FA)

When your agent encounters a blocker:

1. The agent signals it needs human help (or you detect it from console/network errors).
2. Open the Selkies stream at `https://rmaapk--chromium-web-mcp.apify.actor` (port 3001, HTTPS self-signed).
3. A human takes over the live browser, solves the CAPTCHA / login / 2FA.
4. Control returns to the agent via MCP — continue with `evaluate_script`, `click`, etc.

> ⚠️ Selkies GUI is a passwordless sudo terminal by default. Set `CUSTOM_USER` and `PASSWORD` environment variables before exposing port 3001 publicly.

---

## Self-hosting (Docker)

Prefer to run it yourself? Build from source:

```bash
git clone https://github.com/ChromiumWebMCP/ChromiumWebMCP.git
cd ChromiumWebMCP
docker-compose up -d
```

The compose file exposes:
- `8080` — MCP + handoff server
- `3001` — Selkies stream (set `CUSTOM_USER` + `PASSWORD` first)

Docker images are also published via GitHub Actions CI to Docker Hub and GHCR on every push to `main`.

---

## Example integrations

### n8n

Use the HTTP Request node to POST to `https://rmaapk--chromium-web-mcp.apify.actor/mcp` with your Apify token in the Authorization header.

### LangChain / custom agent

Wrap the MCP endpoint as a tool-calling interface. The `tools/call` method maps directly to agent function calls.

### Claude Desktop

Add to your `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "chromium-web-mcp": {
      "command": "npx",
      "args": ["mcp-remote", "https://rmaapk--chromium-web-mcp.apify.actor/mcp"],
      "env": {
        "APIFY_TOKEN": "<your-token>"
      }
    }
  }
}
```

---

## Support

- **Apify Store page:** https://apify.com/rmaapk/chromium-web-mcp
- **GitHub repo:** https://github.com/ChromiumWebMCP/ChromiumWebMCP
- **Issue / feedback:** Open a GitHub issue or contact `rmaapk` on Apify

---

*Built on `lscr.io/linuxserver/ungoogled-chromium` + Chrome DevTools MCP + supergateway + Starlette. Standby-enabled Server Actor on Apify.*
