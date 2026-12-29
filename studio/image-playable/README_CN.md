# AdCreativeBuddy

[工作台](../README.md) · [图像](../../admuse-image/README.md) · [试玩](../../admuse-playable/README.md)

启动脚本和 Compose 默认仅限本机访问。如需加载示例，请在独立的本地数据目录运行 `--demo`，不要将演示账号用于共享部署。

[English](README.md) | 简体中文

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](../../LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11+-green.svg)](https://www.python.org/)
[![Node.js 20+](https://img.shields.io/badge/Node.js-20+-green.svg)](https://nodejs.org/)

**AdCreativeBuddy** 是一款开源的对话式广告创意生产 Agent，基于 [`@tencent-ai/codebuddy-code`](https://www.npmjs.com/package/@tencent-ai/codebuddy-code)、模块化 Skill 技能包与宿主侧 Streamable HTTP MCP 边界构建。

只需上传商品图、参考创意或输入自然语言需求，AdCreativeBuddy 即可自主规划流程、调度对应 Skill，完成广告图复刻、九宫格创意套图、亚马逊 A+ 视觉、单文件 HTML5 试玩广告的生成、校验与画布预览交付。

---

## 核心能力

- **模块化创意 Skill 技能包**（`.codebuddy/skills/` 下共 13 个内置技能）：
  - **广告图复刻与创意裂变**：`ad-image-replica`（支持单图 1:1 复刻与四策略创意裂变）、`nine-grid-ad-replica`、`persona-nine`
  - **电商套图与多比例适配**：`ad-ecommerce-set`（覆盖详情组图、亚马逊 A+ 风格与通用单/多/九图）、`ad-multi-ratio`
  - **HTML5 试玩与互动创意广告**：`interactive-creative-ad`、`playable-ad-forge`、`playable-to-playable`、`playable-qa`、`playable-delivery`、`code2image-art-assets`
  - **热点雷达与创意衍生**：`hotspot-fetch`、`ad-creative-derive`（独立图片理解直接走 `vision_analyze`）
- **腾讯云 TokenHub 单 Key 一站式接入（兼容 OpenAI 协议回退）**：
  - 只需配置一个 `TOKENHUB_API_KEY`，即可同时驱动主 Agent 对话、原生多模态看图、热点雷达、长期记忆、多家族文生图/图生图（`hy-image-v3.5-preview`、`hidream-image-o1-1.5`、`seedream-image-v5.5`、`minimax-image-h3`）与可选 MiniMax 语音合成（`minimax-speech-2.8-turbo`）。
  - 在 [腾讯云 TokenHub 控制台](https://console.cloud.tencent.com/tokenhub) 仅需开通 **`hy4`** + **`hy-image-v3.5-preview`** 两个模型即可开箱跑通全链路；也支持新加坡/国际站（`https://tokenhub-intl.tencentmaas.com/v1`）以及任意 OpenAI 兼容网关（`OPENAI_API_KEY` + `OPENAI_BASE_URL`）。
- **双部署模式（`SANDBOX_MODE=local|ags`）**：
  - **`local`（默认）**：零外部基础设施，开箱即用。每个会话独立工作目录与路径穿越防护、独立 POSIX 进程组隔离（`start_new_session=True` + `os.killpg`），并通过单轮宿主 LLM 代理隔离原始 API Key。
  - **`ags`（可选）**：接入腾讯云 AGS / E2B（`e2b>=2.0`）远程微虚拟机沙箱，适用于多租户生产环境。
- **内置脱敏 Demo 数据集**：
  - 开启 `ADCREATIVEBUDDY_INIT_DEMO=1`（或启动参数 `--demo`）后，首次启动自动幂等初始化 4 个精选演示会话、23 条创意资产记录及热点雷达示例数据。
- **本地存储优先 & 默认免登录单用户模式**：
  - 上传文件与产物默认落盘本地并直接提供访问，无需配置对象存储（腾讯云 COS 完全可选）。默认 `AUTH_DISABLED=1` 单用户免登录，设置 `AUTH_DISABLED=0` 即可启用基于 SQLite 的多用户登录鉴权。

---

## 三步本地快速启动

### 环境要求
- Python **3.11+**
- Node.js **20+**
- 一个 **腾讯云 TokenHub API Key**（前往 [TokenHub API Key 页面](https://console.cloud.tencent.com/tokenhub/apikey) 获取，新用户可领免费试用额度），并在 [TokenHub 控制台](https://console.cloud.tencent.com/tokenhub) 开通 **`hy4`** 与 **`hy-image-v3.5-preview`**。*（也支持使用任意 OpenAI 兼容 `OPENAI_API_KEY` + `OPENAI_BASE_URL`。）*

### 第一步：进入项目目录并安装依赖与公开版 CodeBuddy CLI

```bash
cd studio/image-playable
pip install -r requirements.txt
npm install -g @tencent-ai/codebuddy-code
```

### 第二步：配置 `.env`

```bash
cp .env.example .env && chmod 600 .env
# 编辑 .env 填入单个密钥即可：
#   TOKENHUB_API_KEY=sk-...
# （默认中国站地址：https://tokenhub.tencentmaas.com/v1）
# （国际/新加坡站：TOKENHUB_BASE_URL=https://tokenhub-intl.tencentmaas.com/v1）
# （自定义 OpenAI 兼容回退：留空 TOKENHUB_API_KEY，配置 OPENAI_API_KEY 与 OPENAI_BASE_URL）
```

### 第三步：带演示数据一键启动

```bash
./run_api_server.sh --demo
```

浏览器访问 **http://127.0.0.1:8080** 即可体验。

> **Docker 一键启动方式：**
> ```bash
> cd studio/image-playable
> cp .env.example .env   # 填入 TOKENHUB_API_KEY（或 OPENAI_API_KEY）
> docker compose up --build
> ```

---

## 部署模式对比：本地隔离 vs 腾讯云 AGS 沙箱

| 维度 | 本地隔离模式（`SANDBOX_MODE=local`，默认） | 腾讯云 AGS 沙箱模式（`SANDBOX_MODE=ags`） |
|---|---|---|
| **部署门槛** | 极低（Python + Node + 单个 `TOKENHUB_API_KEY`） | 需准备腾讯云 AGS / E2B 账号、模板与回调地址 |
| **隔离级别** | 每会话独立工作目录 + 独立进程组（`os.killpg`） | 每会话独立远程微虚拟机（microVM） |
| **密钥保护** | 宿主 LLM 代理转发，子进程不接触原始 `TOKENHUB_API_KEY` / `OPENAI_API_KEY` | 宿主 LLM 代理转发，远端沙箱不接触原始 `TOKENHUB_API_KEY` / `OPENAI_API_KEY` |
| **适用场景** | 个人使用、本地研发调试、内网小团队自部署 | 多租户生产环境、隔离执行不可信代码与试玩构建 |

### 配置腾讯云 AGS / E2B 远程沙箱模式（`SANDBOX_MODE=ags`）

1. **基于公开源 Dockerfile 构建沙箱镜像**：
   ```bash
   cd studio/image-playable
   docker build -f docker/ags/Dockerfile -t adcreativebuddy-sandbox:latest .
   ```
   将镜像注册为腾讯云 AGS / E2B 沙箱模板，获取 `E2B_TEMPLATE` ID。
2. **在 `.env` 中配置 AGS 参数**：
   ```env
   SANDBOX_MODE=ags
   E2B_DOMAIN=your-ags-domain.example.com
   E2B_API_KEY=e2b_your_api_key
   E2B_TEMPLATE=your_template_id
   AGS_CALLBACK_BASE=http://<沙箱可回连的宿主机地址>:8080
   ```
3. **启动服务**：
   ```bash
   ./run_api_server.sh
   ```

---

## 系统架构概览

```text
浏览器前端 (static/index.html + app.js)
        │  REST + NDJSON 流式协议
        ▼
FastAPI 控制面 (server/app.py)
  ├── 会话管理 / 创作资产 / 本地上传 / 热点雷达 / 本地鉴权
  ├── 宿主侧 Streamable HTTP MCP (/api/ags-mcp/{token})
  └── 单轮宿主 LLM 代理         (/api/ags-llm/{token}/v1)
        │
        ├── SANDBOX_MODE=local ──▶ 每会话独立目录 + 进程组 (@tencent-ai/codebuddy-code)
        └── SANDBOX_MODE=ags   ──▶ 远端 E2B / 腾讯云 AGS 微虚拟机沙箱
```

更多架构与技能开发说明请参见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) 与 [docs/SKILL_AUTHORING.md](docs/SKILL_AUTHORING.md)。

---

## 开发、测试与开源发布

```bash
cd studio/image-playable
pip install -r requirements-dev.txt

# 代码规范检查
ruff check server/ scripts/ tests/ .codebuddy/skills/interactive-creative-ad/

# 运行测试套件
pytest tests/

# 开源脱敏与密钥合规扫描
python3 scripts/check_oss_hygiene.py
```

- **手动初始化演示数据**：`python3 scripts/init_demo_data.py --data-root ./data [--force]`
- 启用登录后，启动脚本不会自动导入示例账号。请为新部署选择未加载过演示数据的目录。
- **公开仓库干净历史发布指南**（推送至 GitHub 前清除内部历史提交）：详见 [docs/OSS_RELEASE.md](docs/OSS_RELEASE.md)。

---

## 参与贡献与安全反馈

- 提交 PR 前请阅读 [CONTRIBUTING.md](CONTRIBUTING.md)。
- 如发现安全漏洞，请遵循 [SECURITY.md](SECURITY.md) 私下披露。

## 开源协议

本项目基于 [Apache License 2.0](../../LICENSE) 开源（另见 [NOTICE](../../admuse-image/NOTICE)）。
