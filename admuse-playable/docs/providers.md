# Image & Voice Policy & API Key Setup (`admuse-playable`)

`admuse-playable` ships with **zero built-in or hardcoded API keys**. Asset generation follows a strict **host-first, bring-your-own-key fallback** policy across CodeBuddy, Cursor, Claude Code, and Codex.

## 1. Default — User Product Photos, Vector Art, or Host Built-in Image Tool (Zero-Key)

- If the user provides product photos, extract transparent sprites locally with `agent_toolkit.py cutout` (no API key needed).
- If new sprite/background artwork is needed, use the host agent's built-in image generation / editing tool first (or AdCreativeBuddy MCP `mcp__adcreativebuddy-tools__image_generate` if mounted).

## 2. Fallback — Check Environment Before Calling `agent_toolkit.py gen-asset`

If the host agent lacks a built-in image generation tool and new generated artwork is required:

1. **Check the environment first** (`TOKENHUB_API_KEY` or `OPENAI_API_KEY`).
2. **If neither key is set, stop and prompt the user to configure their own key** with this one-line command:
   ```bash
   export TOKENHUB_API_KEY="your-tokenhub-api-key"
   ```
   Do **not** run `agent_toolkit.py gen-asset` until the user has configured `TOKENHUB_API_KEY` (or `OPENAI_API_KEY`). (If the user already provided product photos or vector visuals suffice, you may skip `gen-asset` and continue packaging.)
3. **Once configured**, `agent_toolkit.py gen-asset` (and optionally `gen-voice`) works out of the box.

### Recommended Key: Tencent Cloud TokenHub (`TOKENHUB_API_KEY`)

Get your own key and activate models in the [Tencent Cloud TokenHub Console](https://console.cloud.tencent.com/tokenhub/apikey):

```bash
export TOKENHUB_API_KEY="your-tokenhub-api-key"
# Optional overrides:
# export TOKENHUB_BASE_URL="https://tokenhub.tencentmaas.com/v1"   # or https://tokenhub-intl.tencentmaas.com/v1
# export TOKENHUB_IMAGE_MODEL="hy-image-v3.5-preview"              # default
```

Usage example (only after `TOKENHUB_API_KEY` is configured):

```bash
python3 "$BUNDLE_DIR/skills/interactive-creative-ad/scripts/agent_toolkit.py" gen-asset \
  --kind sprite --cutout \
  --prompt "Clean isolated studio espresso cup sprite on pure white background" \
  --out ./outputs/interactive-creative-ad/run-01/assets/product_src.png
```

### Alternative Fallback: OpenAI-Compatible (`OPENAI_API_KEY`)

When `TOKENHUB_API_KEY` is unset and `OPENAI_API_KEY` is configured, `agent_toolkit.py gen-asset` and `gen-voice` automatically use OpenAI-compatible endpoints:

```bash
export OPENAI_API_KEY="your-openai-compatible-api-key"
# Optional custom gateway / model:
# export OPENAI_BASE_URL="https://api.openai.com/v1"
# export OPENAI_IMAGE_MODEL="gpt-image-1"
```

Never hardcode or commit API keys into skill files, prompts, or repository configs; always pass them via environment variables.
