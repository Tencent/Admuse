# ==============================================================================
# AdCreativeBuddy · Custom E2B / AGS Sandbox Image
#
# Built on a public E2B-compatible base image (override via BASE_IMAGE).
# Installs:
#   1. System tools: ffmpeg, cairo/pango, chromium (+ optional blender/apktool/jadx)
#   2. Python skill dependencies + Playwright Chromium (/opt/ms-playwright)
#   3. Node dependencies + public `@tencent-ai/codebuddy-code` CLI
#
# Preserves base image ENTRYPOINT ["/init"] and non-root user(uid=1000).
# ==============================================================================
ARG BASE_IMAGE=e2bdev/base:latest
FROM ${BASE_IMAGE}

ARG PIP_INDEX_URL=https://pypi.org/simple
ARG NPM_REGISTRY=https://registry.npmjs.org/
ARG JADX_VERSION=1.5.1
ARG INSTALL_HEAVY_DEPS=1

# ── 1. System packages ───────────────────────────────────────────────────────
RUN set -eux; \
    apt-get update; \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        ffmpeg \
        libcairo2 \
        libpango-1.0-0 \
        libgdk-pixbuf-2.0-0 \
        libffi8 \
        unzip \
        ca-certificates \
        chromium; \
    if [ "${INSTALL_HEAVY_DEPS}" = "1" ]; then \
        DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
            blender \
            apktool \
            apksigner; \
    fi; \
    rm -rf /var/lib/apt/lists/*

# ── 2. Optional JADX ─────────────────────────────────────────────────────────
RUN set -eux; \
    if [ "${INSTALL_HEAVY_DEPS}" = "1" ]; then \
        curl -fsSL -o /tmp/jadx.zip \
            "https://github.com/skylot/jadx/releases/download/v${JADX_VERSION}/jadx-${JADX_VERSION}.zip"; \
        mkdir -p /opt/jadx; \
        unzip -q /tmp/jadx.zip -d /opt/jadx; \
        chmod +x /opt/jadx/bin/jadx /opt/jadx/bin/jadx-gui; \
        ln -sfn /opt/jadx/bin/jadx /usr/local/bin/jadx; \
        rm -f /tmp/jadx.zip; \
    fi

# ── 3. Python dependencies ───────────────────────────────────────────────────
RUN set -eux; \
    printf "numpy<2\nscipy>=1.13,<1.16\n" > /tmp/pip-constraints.txt; \
    pip3 install --no-cache-dir -i "${PIP_INDEX_URL}" -c /tmp/pip-constraints.txt \
        "openai>=1.13.0" \
        "brotli>=1.1,<2" \
        "imageio-ffmpeg>=0.5,<1" \
        "cairosvg>=2.7,<3" \
        "playwright>=1.64,<2" \
        "androguard>=4.1,<5" \
        "pyaxmlparser>=0.3.9,<1" \
        "capstone>=5.0,<6" \
        "UnityPy>=1.20,<2" \
        "cryptography>=41,<45"; \
    if [ "${INSTALL_HEAVY_DEPS}" = "1" ]; then \
        pip3 install --no-cache-dir -i "${PIP_INDEX_URL}" -c /tmp/pip-constraints.txt \
            "onnxruntime" \
            "rembg==2.0.67"; \
    fi; \
    rm -f /tmp/pip-constraints.txt

# ── 4. Playwright Chromium ───────────────────────────────────────────────────
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright
RUN set -eux; \
    mkdir -p /opt/ms-playwright; \
    playwright install --with-deps chromium; \
    chmod -R a+rX /opt/ms-playwright; \
    rm -rf /var/lib/apt/lists/*

# ── 5. Optional rembg ONNX weights ───────────────────────────────────────────
ENV U2NET_HOME=/opt/models/rembg \
    ASSET_REMBG_MODEL_PATH=/opt/models/rembg/u2net.onnx
RUN set -eux; \
    if [ "${INSTALL_HEAVY_DEPS}" = "1" ]; then \
        mkdir -p /opt/models/rembg; \
        curl -fsSL -o /opt/models/rembg/u2net.onnx \
            "https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2net.onnx"; \
        chmod -R a+rX /opt/models/rembg; \
    fi

# ── 6. Node dependencies + public @tencent-ai/codebuddy-code CLI ─────────────
ENV ASSET_GLTF_VALIDATOR=/usr/lib/node_modules/gltf-validator \
    FFPROBE_BIN=/usr/bin/ffprobe \
    ASSET_BLENDER_PATH=/usr/bin/blender \
    JAVA_HOME=/usr/lib/jvm/default-java
RUN set -eux; \
    npm config set registry "${NPM_REGISTRY}"; \
    npm install -g --no-audit --no-fund --prefix /usr \
        @tencent-ai/codebuddy-code \
        playwright-core@^1.64.0 \
        three@0.170.0 \
        @resvg/resvg-js@2.6.2 \
        gltf-validator@2.0.0-dev.3.10 \
        esbuild@0.24.0; \
    npm cache clean --force

# ── 7. Initialize workspace & link CodeBuddy CLI entrypoint ──────────────────
RUN set -eux; \
    mkdir -p \
        /workspace/outputs \
        /workspace/work \
        /workspace/downloads \
        /workspace/tmp \
        /workspace/.codebuddy \
        /root/.codebuddy \
        /home/user/.codebuddy/projects/workspace \
        /home/user/adcreativebuddy/cli/dist; \
    if [ -f /usr/lib/node_modules/@tencent-ai/codebuddy-code/dist/codebuddy-headless.js ]; then \
        ln -sfn /usr/lib/node_modules/@tencent-ai/codebuddy-code/dist/codebuddy-headless.js \
            /home/user/adcreativebuddy/cli/dist/codebuddy-headless.js; \
    fi; \
    chown -R user:user /workspace /home/user/adcreativebuddy /home/user/.codebuddy; \
    ln -sfn /workspace/.codebuddy/skills /root/.codebuddy/skills
