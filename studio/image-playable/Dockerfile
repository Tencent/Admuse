# ==============================================================================
# AdCreativeBuddy · Application Image (Python 3.11 + Node 20 + CodeBuddy CLI)
# ==============================================================================
FROM node:20-bookworm-slim AS node-runtime

FROM python:3.11-slim-bookworm

ARG PIP_INDEX_URL=https://pypi.org/simple
ARG NPM_REGISTRY=https://registry.npmjs.org/

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    SANDBOX_MODE=local \
    AUTH_DISABLED=1 \
    ADCREATIVEBUDDY_DATA_ROOT=/app/data \
    ADCREATIVEBUDDY_INIT_DEMO=1

# Copy Node.js 20 runtime without clobbering Python binaries
COPY --from=node-runtime /usr/local/bin/node /usr/local/bin/node
COPY --from=node-runtime /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -sfn /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -sfn /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx

RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        git \
    && rm -rf /var/lib/apt/lists/*

# Install public @tencent-ai/codebuddy-code CLI from npmjs.org
RUN npm config set registry "${NPM_REGISTRY}" \
    && npm install -g --no-audit --no-fund @tencent-ai/codebuddy-code \
    && npm cache clean --force

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -i "${PIP_INDEX_URL}" -r /app/requirements.txt

COPY . /app

RUN mkdir -p /app/data/sessions /app/data/workspaces /app/data/uploads /app/data/memory /app/data/state

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8080/healthz || exit 1

CMD ["uvicorn", "server.app:app", "--host", "0.0.0.0", "--port", "8080", "--log-level", "info"]
