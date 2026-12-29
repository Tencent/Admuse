# 环境、依赖与故障

## 目录
- 宿主接口
- SVG 与字体
- 三维
- 浏览器证据
- 抠图
- 输出位置
- 排障

## 宿主接口

脚本通过 `run_skill_script` 执行，路径来自宿主注入的环境变量：

| 变量 | 含义 |
|---|---|
| `ADCREATIVEBUDDY_SKILL_DIR` | 本 Skill 目录（未设置时取脚本所在目录） |
| `ADCREATIVEBUDDY_SESSION_WORKSPACE` | 会话 workspace，所有输出写这里 |

`requirements.txt` 由宿主建专属 venv。这是部署动作，不在生产任务里临时安装。

## SVG 与字体

`cairosvg` 纯 Python 渲染，不需要 Node。支持渐变、`feDropShadow`、`feGaussianBlur`、mask、clipPath 与 alpha 输出。`doctor` 的 `svg_renderer.available` 为 false 时报 `cairosvg_missing`。

字体逐字检查 cmap 覆盖，选第一个覆盖全部字符的文件，并把 SVG 的 `font-family` 改成它的真实家族名。中文需要 CJK 字体（Droid Sans Fallback、Noto Sans CJK、WQY Zen Hei 之一），缺了报 `font_glyph_missing` 并列出码位。

`ASSET_FONT_PATH` / `ASSET_FONT_DIR` 可指定宿主自带字体。

## 三维

**Blender 位置由宿主决定，技能不写死路径或版本。** 解析顺序只有一处实现（`blender_probe.find_blender()`）：

1. 暂存副本：`ASSET_BLENDER_LOCAL_PATH` 或缓存目录里的 `blender_local_path` 标记
2. `ASSET_BLENDER_PATH`
3. 部署维护的 `.blender_path`
4. `PATH` 上的 `blender`

都不存在时报 `blender_missing`，`doctor` 的 `blender_hint` 说明缺哪一项。不扫描 `/tmp`、`/opt` 等猜测目录——猜错只会误报。

需要额外动态库目录时用 `ASSET_BLENDER_LIBRARY_PATH`；否则优先用所选二进制同级目录下的 `lib/`。

含 GLB 的包需要 `vendor/gltf-loader.js` 与 `vendor/three.module.js`，由 `scripts/build_gltf_vendor.mjs` 从 `node_modules/three` 打包生成。这两个文件和 `node_modules/` 都是**构建产物**，不入库；部署时执行一次：

```bash
npm install
node scripts/build_gltf_vendor.mjs
```

`run` 会自动把 `vendor/` 写进含 GLB 的包。

GLB 格式校验用 `scripts/validate_asset_glb.cjs`，依赖 `node_modules/gltf-validator`（见 `package.json`），可用 `ASSET_GLTF_VALIDATOR` 指向别处。`node_modules` 未安装时 `doctor` 的 `glb_validator.available` 为 false，含 GLB 的 `verify` 会报 `khronos_validation_failed` 并带出 node 的错误，不会静默放行。

### 共享盘变慢时

在共享盘上单资产可能耗时数分钟，换到本地盘可降到数十秒——根因是动态加载器反复 stat 库文件，不是建模计算。

```bash
python3 scripts/stage_blender_local.py --source <blender-binary-or-dir> --dest <local-path>
```

`--source` 省略时用同一套解析结果。脚本校验源与副本都能启动，再把路径写进缓存目录的标记文件（不写技能包，因为可能只读）。缓存目录来自 `ASSET_CACHE_DIR`，或宿主已有的 `XDG_CACHE_HOME` / `TMPDIR`；都没有就不缓存，不会退回技能自己编的路径。

`doctor` 的 `blender_slow_storage` 为 `true` 才说明检测到网络盘；`null` 表示无法判定，不当成本地盘的证据。

版本探测结果按二进制大小与 mtime 缓存在可写缓存目录，二进制换了会重新探测。

## 浏览器证据

`qa` 只支持一种驱动：Python Playwright。这样「探测到的」和「实际执行的」是同一套。

```bash
pip install playwright && playwright install chromium
```

部署阶段执行，不在生产任务里装。探测分两步并给出不同原因：包是否安装、浏览器二进制能否启动（缺共享库与未下载浏览器是两条不同的提示）。

缺依赖时 `qa` 返回 `browser_missing`，`detail` 带具体原因，`fallback` 提示可用 `pack --candidate`。

`qa` 临时起本地 HTTP 服务（ES module 的 `import` 不能用 `file://`），跑完即关，并在 bundle 里临时写 `__qa__.html`、结束后删除。

**90 秒是真正的总预算**，覆盖驱动探测、启动、页面加载、逐项绘制与清理；各阶段共享剩余预算，预算耗尽直接返回 `qa_timeout`。需要更多时间时显式传 `--timeout`。

**proof 必须写在 bundle 之外**，写进去会让它改变自己要认证的摘要。

**GLB 的 `rendered` 来自真实 WebGL 绘制**：页面用独立 canvas 建 three 场景、渲染一帧、通过 renderer 自己的 context 读回 framebuffer 数非背景像素；2D 素材用另一个 canvas。共用一个 canvas 会因 `getContext` 只能成功一次而失败。没有 WebGL 或缺少 `three.module.js` 时如实记为未渲染。

**二维与三维互不牵连**：缺 Blender 只影响 `model_3d`，缺浏览器只影响 `qa`。`doctor` 的 `environments` 分项报告。

## 抠图

不透明拼板需要真实 alpha。首选 `mask --write-masks`；其次在匹配记录里给每项 `mask_file`；最后才用 rembg ONNX，需要 `rembg` 已装且 `ASSET_REMBG_MODEL_PATH` 指向已核验权重（脚本不自动下载）。都没有时报 `rembg_missing`。

## 输出位置

全部写在 `ADCREATIVEBUDDY_SESSION_WORKSPACE` 内：

```
runs/<run_id>/bundle/     运行包
runs/<run_id>/sheets/     拼板请求与原始图
runs/<run_id>/matches/    匹配记录与 mask
runs/<run_id>/work/       中间产物
runs/<run_id>/proof.json  浏览器证据
outputs/<run_id>/         打包输出
```

不写技能包目录。

## 排障

| 现象 | 处理 |
|---|---|
| `cairosvg_missing` | 宿主未装依赖；检查 `requirements.txt` 是否被读取 |
| `font_glyph_missing` | 缺字符覆盖；装 CJK 字体，不要放宽检查 |
| `blender_missing` | `doctor` 的 `blender_hint` 指出缺哪一项 |
| `three_runtime_missing` | 重跑 `run` 让脚本写入 `vendor/` |
| `rembg_missing` | 用 `mask --write-masks` 或提供 mask |
| `browser_missing` | 部署阶段装 Playwright，或接受候选包 |
| `qa_timeout` | 调大 `--timeout`，或修驱动让探测变快 |
| `sheet_subject_count_mismatch` | 重生成或缩小格数 |
| `model_identity_missing` | 切图时补 `--model` |
