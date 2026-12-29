# Image Generation Policy & API Key Setup (`admuse-image`)

`admuse-image` ships with **zero built-in or hardcoded API keys**. Image generation follows a strict **host-first, bring-your-own-key fallback** policy across CodeBuddy, Cursor, Claude Code, and Codex.

## 1. Default — Host Built-in Image Tool or AdCreativeBuddy MCP (Zero-Key)

Always use the host agent's native image generation / editing tool first—or AdCreativeBuddy MCP (`mcp__adcreativebuddy-tools__image_generate`) if mounted. When the host tool is available and supports the required operation (including multi-reference I2I for nine-grid replication, ad replication, e-commerce sets, multi-ratio outpainting, and persona nine-grids), no API key configuration is needed.

## 2. Fallback — Check Environment Before Calling Bundled CLI

If the host agent lacks a built-in image generation tool (or cannot perform multi-reference I2I):

1. **Check the environment first** (`TOKENHUB_API_KEY` or `OPENAI_API_KEY`).
2. **If neither key is set, stop and prompt the user to configure their own key** with this one-line command:
   ```bash
   export TOKENHUB_API_KEY="your-tokenhub-api-key"
   ```
   Do **not** run `tokenhub_image.py` until the user has configured `TOKENHUB_API_KEY` (or `OPENAI_API_KEY`).
3. **Once configured**, `scripts/tokenhub_image.py` (pure Python stdlib) works out of the box for both T2I and multi-reference I2I.

### Recommended Key: Tencent Cloud TokenHub (`TOKENHUB_API_KEY`)

Get your own key and activate models in the [Tencent Cloud TokenHub Console](https://console.cloud.tencent.com/tokenhub/apikey):

```bash
export TOKENHUB_API_KEY="your-tokenhub-api-key"
# Optional overrides:
# export TOKENHUB_BASE_URL="https://tokenhub.tencentmaas.com/v1"   # or https://tokenhub-intl.tencentmaas.com/v1
# export TOKENHUB_IMAGE_MODEL="hy-image-v3.5-preview"              # default
```

Supported model families in `scripts/tokenhub_image.py`:

| Model Family | Example Model ID | T2I | Multi-Ref I2I |
|---|---|---|---|
| Hunyuan Image 3.5 *(default)* | `hy-image-v3.5-preview` | Yes | Yes (up to 20 refs) |
| HiDream O1 1.5 | `hidream-image-o1-1.5` | Yes | Yes (auto `-edit`, up to 6 refs) |
| Seedream 5.x | `seedream-image-v5.5` | Yes | Yes (up to 10 refs) |
| MiniMax H3 | `minimax-image-h3` | Yes | Yes (up to 16 refs) |

Usage example (only after `TOKENHUB_API_KEY` is configured):

```bash
python3 "$BUNDLE_DIR/scripts/tokenhub_image.py" \
  --prompt "Clean studio product shot on soft cream surface" \
  --aspect-ratio 1:1 \
  --ref ./product-front.png \
  --ref ./reference-grid.png \
  --output ./outputs/ad-image-replica/replicated.png \
  --json
```

> **HTTP 402 hint:** If TokenHub returns HTTP `402`, open [TokenHub Console](https://console.cloud.tencent.com/tokenhub) to activate the target model or enable postpaid billing.

### Alternative Fallback: OpenAI-Compatible (`OPENAI_API_KEY`)

When `TOKENHUB_API_KEY` is unset and `OPENAI_API_KEY` is configured, `tokenhub_image.py` automatically uses OpenAI-compatible `/images/generations` and `/images/edits`:

```bash
export OPENAI_API_KEY="your-openai-compatible-api-key"
# Optional custom gateway / model:
# export OPENAI_BASE_URL="https://api.openai.com/v1"
# export OPENAI_IMAGE_MODEL="gpt-image-1"
```

Never hardcode or commit API keys into skill files, prompts, or repository configs; always pass them via environment variables.
