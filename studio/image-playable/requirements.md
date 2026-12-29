# Runtime Requirements (AdCreativeBuddy)

AdCreativeBuddy supports two execution modes via `SANDBOX_MODE`:

- **`local` (default)**: Runs `@tencent-ai/codebuddy-code` and skill scripts locally inside isolated per-session workspaces (`$ADCREATIVEBUDDY_DATA_ROOT/workspaces/<uid>/<sid>`).
- **`ags` (optional)**: Runs inside remote E2B / Tencent Cloud AGS sandboxes.

## 1. Host Prerequisites

| Component | Requirement |
|---|---|
| Python | 3.11+ (`pip install -r requirements.txt`) |
| Node.js | 20+ (required in `local` mode for `npm install -g @tencent-ai/codebuddy-code`) |
| API Key | `OPENAI_API_KEY` (+ optional `OPENAI_BASE_URL`) |
| Optional | `E2B_API_KEY` + `E2B_TEMPLATE` (for `SANDBOX_MODE=ags`), `COS_*` (for object storage) |

## 2. Quick Start

```bash
cp .env.example .env && chmod 600 .env
# Set OPENAI_API_KEY in .env
./run_api_server.sh
```

## 3. Data Directory Layout

```text
$ADCREATIVEBUDDY_DATA_ROOT/
├── sessions/           Per-session JSON files
├── workspaces/         <uid>/<sid>/{work,outputs,downloads,tmp}
├── uploads/            Locally stored uploads
├── memory/             Long-term memory JSON files
└── state/
    ├── session_index.db
    ├── assets.db
    ├── users.db
    └── ags_transcripts/
```
