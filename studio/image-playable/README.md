# AdCreativeBuddy

[All studios](../README.md) · [AdMuse Image](../../admuse-image/README.md) · [AdMuse Playable](../../admuse-playable/README.md)

For local use, the launcher and Compose bind to loopback. Demo seeding is opt-in. Use `--demo` with a fresh local data directory and keep the demo account off shared deployments.

English | [简体中文](README_CN.md)

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](../../LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11+-green.svg)](https://www.python.org/)
[![Node.js 20+](https://img.shields.io/badge/Node.js-20+-green.svg)](https://nodejs.org/)

**AdCreativeBuddy** is an open-source conversational ad-creative production agent powered by [`@tencent-ai/codebuddy-code`](https://www.npmjs.com/package/@tencent-ai/codebuddy-code), modular Skill packs, and a host-side Streamable HTTP MCP boundary.

Give it product images, reference creatives, or a brief in natural language — AdCreativeBuddy plans the workflow, runs specialized Skills, generates and verifies ad images, nine-grid creative sets, Amazon A+ visuals, and single-file playable HTML ads, and delivers previews directly in an interactive canvas.

---

## Key Capabilities

- **Modular Creative Skill Packs** (13 built-in skills under `.codebuddy/skills/`):
  - **Ad Image Replication & Creative Fission** (`ad-image-replica`) & **Nine-Grid Creative Sets** (`nine-grid-ad-replica`, `persona-nine`)
  - **E-commerce Visuals & Multi-Ratio** (`ad-ecommerce-set` covering structured PDP sets, Amazon A+ presets, and single/multi/9-grid product sets; `ad-multi-ratio`)
  - **Playable HTML5 & Interactive Ads** (`interactive-creative-ad`, `playable-ad-forge`, `playable-to-playable`, `playable-qa`, `playable-delivery`, `code2image-art-assets`)
  - **Hotspot Radar & Creative Derivation** (`hotspot-fetch`, `ad-creative-derive`; standalone image understanding is handled directly via `vision_analyze`)
- **Single-Key Tencent Cloud TokenHub Integration (with OpenAI-Compatible Fallback)**:
  - Works end-to-end with a single `TOKENHUB_API_KEY` across Agent chat, native multimodal vision, hotspot radar, long-term memory, multi-family image generation (`hy-image-v3.5-preview`, `hidream-image-o1-1.5`, `seedream-image-v5.5`, `minimax-image-h3`), and optional MiniMax Speech TTS (`minimax-speech-2.8-turbo`).
  - Activating just **`hy4`** + **`hy-image-v3.5-preview`** in the [TokenHub Console](https://console.cloud.tencent.com/tokenhub) powers every built-in workflow out of the box. You can also switch to Singapore/International (`https://tokenhub-intl.tencentmaas.com/v1`) or fall back seamlessly to any OpenAI-compatible gateway (`OPENAI_API_KEY` + `OPENAI_BASE_URL`).
- **Dual Execution Modes (`SANDBOX_MODE=local|ags`)**:
  - **`local` (default)**: Zero-infrastructure local execution with per-session isolated workspaces, path-traversal protection, POSIX process-group isolation (`start_new_session=True` + `os.killpg`), and host-only key isolation via a per-turn LLM proxy.
  - **`ags` (optional)**: Remote microVM sandboxing via [Tencent Cloud AGS](https://cloud.tencent.com/) / E2B (`e2b>=2.0`).
- **Out-of-the-Box Sanitized Demo Data**:
  - Launch with `ADCREATIVEBUDDY_INIT_DEMO=1` (or `--demo`) to automatically seed 4 showcase sessions, 23 demo creative assets, and sample hotspot/e-commerce radar records on first boot.
- **Local-First Storage & Zero-Login Local Default**:
  - Uploads and outputs are stored and served from local disk by default (Tencent Cloud COS is strictly optional). Single-user local mode (`AUTH_DISABLED=1`) works without login; set `AUTH_DISABLED=0` to enable SQLite-backed multi-user authentication.

---

## 3-Step Local Quickstart

### Prerequisites
- Python **3.11+**
- Node.js **20+**
- A **Tencent Cloud TokenHub API key** (`TOKENHUB_API_KEY`) from [TokenHub API Keys](https://console.cloud.tencent.com/tokenhub/apikey) — new accounts include free trial tokens. Activate **`hy4`** and **`hy-image-v3.5-preview`** in the [TokenHub Console](https://console.cloud.tencent.com/tokenhub). *(Or use any OpenAI-compatible `OPENAI_API_KEY` + `OPENAI_BASE_URL`.)*

### Step 1: Enter Project Directory & Install Dependencies

```bash
cd studio/image-playable
pip install -r requirements.txt
npm install -g @tencent-ai/codebuddy-code
```

### Step 2: Configure `.env`

```bash
cp .env.example .env && chmod 600 .env
# Edit .env and set your single key:
#   TOKENHUB_API_KEY=sk-...
# (Default endpoint: https://tokenhub.tencentmaas.com/v1)
# (International / Singapore: TOKENHUB_BASE_URL=https://tokenhub-intl.tencentmaas.com/v1)
# (Alternative OpenAI-compatible fallback: leave TOKENHUB_API_KEY empty and set OPENAI_API_KEY + OPENAI_BASE_URL)
```

### Step 3: Launch with Demo Data

```bash
./run_api_server.sh --demo
```

Open **http://127.0.0.1:8080** in your browser.

> **Docker one-command alternative:**
> ```bash
> cd studio/image-playable
> cp .env.example .env   # add your TOKENHUB_API_KEY (or OPENAI_API_KEY)
> docker compose up --build
> ```

---

## Deployment Modes: Local vs. Tencent Cloud AGS Sandbox

| Dimension | Local Mode (`SANDBOX_MODE=local`, Default) | AGS Sandbox Mode (`SANDBOX_MODE=ags`) |
|---|---|---|
| **Setup Complexity** | Minimal (`pip` + `npm` + `TOKENHUB_API_KEY`) | Requires Tencent Cloud AGS / E2B credentials & sandbox template |
| **Isolation Boundary** | Per-session workspace directory + POSIX process group (`os.killpg`) | Dedicated remote microVM sandbox per session |
| **API Key Protection** | Host LLM proxy (`/api/ags-llm/{token}/v1`); subprocess never sees raw `TOKENHUB_API_KEY` / `OPENAI_API_KEY` | Host LLM proxy; remote sandbox never sees raw `TOKENHUB_API_KEY` / `OPENAI_API_KEY` |
| **Best For** | Individual creators, local prototyping, self-hosted team servers | Multi-tenant production deployments, untrusted code/HTML execution |

### Setting Up Tencent Cloud AGS / E2B Mode (`SANDBOX_MODE=ags`)

1. **Build & publish the custom sandbox image** using the public-registry Dockerfile:
   ```bash
   cd studio/image-playable
   docker build -f docker/ags/Dockerfile -t adcreativebuddy-sandbox:latest .
   ```
   Register the image as a sandbox template in your Tencent Cloud AGS / E2B console to obtain your `E2B_TEMPLATE` ID.
2. **Configure `.env`**:
   ```env
   SANDBOX_MODE=ags
   E2B_DOMAIN=your-ags-domain.example.com
   E2B_API_KEY=e2b_your_api_key
   E2B_TEMPLATE=your_template_id
   AGS_CALLBACK_BASE=http://<host-reachable-from-sandbox>:8080
   ```
3. **Start the server**:
   ```bash
   ./run_api_server.sh
   ```

---

## Architecture Overview

```text
Browser UI (static/index.html + app.js)
        │  REST + NDJSON Stream
        ▼
FastAPI Control Plane (server/app.py)
  ├── Chat, Sessions, Assets, Uploads, Hotspot Radar, Auth
  ├── Host Streamable HTTP MCP (/api/ags-mcp/{token})
  └── Per-Turn Host LLM Proxy  (/api/ags-llm/{token}/v1)
        │
        ├── SANDBOX_MODE=local ──▶ Isolated workspace + process group (@tencent-ai/codebuddy-code)
        └── SANDBOX_MODE=ags   ──▶ Remote E2B / Tencent Cloud AGS microVM sandbox
```

For a deeper dive, see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and [docs/SKILL_AUTHORING.md](docs/SKILL_AUTHORING.md).

---

## Development, Testing & Release

```bash
cd studio/image-playable
pip install -r requirements-dev.txt

# Lint
ruff check server/ scripts/ tests/ .codebuddy/skills/interactive-creative-ad/

# Unit & integration tests
pytest tests/

# OSS desensitization & secret hygiene scan
python3 scripts/check_oss_hygiene.py
```

- **Demo seed CLI**: `python3 scripts/init_demo_data.py --data-root ./data [--force]`
- With sign-in enabled, startup skips the demo seed. Use a fresh data directory for any deployment with sign-in.
- **Public release checklist** (squashing legacy internal git history before pushing to GitHub): see [docs/OSS_RELEASE.md](docs/OSS_RELEASE.md).

---

## Contributing & Security

- Please read [CONTRIBUTING.md](CONTRIBUTING.md) before submitting a pull request.
- For vulnerability reports, see [SECURITY.md](SECURITY.md).

## License

Released under the [Apache License 2.0](../../LICENSE) (see also [NOTICE](../../admuse-image/NOTICE)).
