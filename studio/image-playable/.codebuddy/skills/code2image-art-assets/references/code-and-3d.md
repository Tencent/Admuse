# 代码链与三维

## 目录
- 模板
- 自定义 SVG
- 文字
- 风格
- 三维：recipe 与部件
- 部件数量与质感
- 状态一致

## 模板

优先用内置模板，参数由 `scripts/lib/validation.py` 校验，越界报 `param_invalid`。

| 模板 | 用途 | 主要参数 |
|---|---|---|
| `ui_button` | 按钮 | `label`、`color`、`lip` |
| `ui_panel` | 面板 | `title`、`header`、`color` |
| `ui_progress` | 进度条 | `value` (0–1)、`color`、`track` |
| `ui_hand` | 手势提示 | `color` |
| `arrow` | 箭头 | `direction`、`style`、`color` |
| `slot` | 空槽 | `filled`、`color` |
| `block` | 数字块 | `value` / `label`、`pips` |
| `tile_face` | 牌面 | `glyph`（dot/bamboo/flower/wave/coin/star/heart） |
| `sort_ball` | 彩球 | `color`、`radius` |
| `sort_tube` | 试管/瓶 | `shape`、`fill`、`liquid` |
| `sort_screw` | 螺母/螺栓 | `type`、`color` |
| `card_face` / `card_back` | 纸牌 | `rank`、`suit`、`label` |
| `crate` / `cart` | 木箱 / 小车 | `color` |

需要多状态时写 `states: ["normal", "pressed", "disabled"]`，脚本生成一致画布与锚点的变体。

## 自定义 SVG

模板覆盖不了时用 `code.svg` 传片段：

```json
{"key": "logo", "type": "ui", "size": [200, 80],
 "code": {"svg": "<g><rect x=\"4\" y=\"4\" width=\"192\" height=\"72\" rx=\"16\" fill=\"#E9A23B\"/><text x=\"100\" y=\"48\" text-anchor=\"middle\" font-size=\"28\" fill=\"#fff\">LOGO</text></g>"}}
```

允许：`g path rect circle ellipse line polyline polygon defs linearGradient radialGradient stop clipPath pattern filter feDropShadow feGaussianBlur feOffset feBlend feColorMatrix feComposite feFlood text tspan title desc use mask`

禁止：`script foreignObject image iframe object embed audio video animate* set style font-face cursor`，以及 `on*` 事件属性、外部 `href`、`javascript:`、`url(http...)`。

违反报 `svg_forbidden` / `svg_external` / `svg_invalid`。

## 文字

渲染前逐字检查字体 cmap：缺字报 `font_glyph_missing` 并列出码位，不会画方框。中文需要 CJK 字体，脚本自动选择覆盖全部字符的那一款并把 `font-family` 改成它的真实家族名。

`ASSET_FONT_PATH` / `ASSET_FONT_DIR` 可指定宿主自带字体。

## 风格

`style.preset` 取 `soft_casual` / `flat` / `outlined`，可覆盖 `palette` 与 `tokens`：

```json
{"preset": "soft_casual", "palette": {"accent": "#E9A23B"}, "tokens": {"corner": 18}}
```

`palette` 的键必须已存在于预设；`tokens` 数值范围 0–128。整个需求共用一套 `style`，三条链都读它，配色才对得上。

## 三维：recipe 与部件

```json
{"type": "model", "size": [256, 256], "chain": "model_3d",
 "code": {"model": {"recipe": "parts", "views": ["front", "three_quarter"], "samples": 32}}}
```

`recipe` 取 `treasure_chest` / `bottle` / `gem` / `parts`。

- `parts` 用 `box` / `sphere` / `cylinder` 组合，`geometry` 里的参数真实生效。
- 每个部件支持 `name` / `position` / `rotation` / `color`，以及 `bevel`（0–0.5）、`bevel_segments`、`smooth`、`metallic`、`roughness`。`geometry.bevel` / `geometry.smooth` 是全局默认。
- `samples` 是预览渲染采样数（1–64，默认 8）；成品展示用 32–48，8 有明显噪点。
- `views` 至少含 `front`（自动补）。每多一个视角多一次 CPU 渲染。
- 三维只支持 `normal` 状态。
- 产出 GLB + `.blend` + 预览图，带包围盒、三角数、单位、Y-up 与碰撞元数据。

## 部件数量与质感

部件数决定成品是「像模型」还是「像积木」：

| 要求 | 说明 |
|---|---|
| 部件数 | 可辨识的车辆／道具 15–25 个；少于 10 个基本是方块 |
| 分层 | 车身至少下段／上段／车顶三层 |
| 窗 | 每侧 3–4 段，玻璃单独材质（低 `roughness`） |
| 轮 | 轮胎 + 轮毂两部分，轮胎 `roughness` 高、轮毂 `metallic` 高 |
| 圆角 | 车身 `bevel` 0.02–0.05，玻璃与灯给小值 |

示例（车身三层 + 窗 + 轮胎轮毂）：

```json
{"recipe": "parts", "views": ["three_quarter"], "samples": 48,
 "geometry": {"bevel": 0.035, "smooth": true},
 "parts": [
   {"name": "hull",  "type": "box", "size": [3.6, 1.30, 0.72], "position": [0, 0, 0.66]},
   {"name": "upper", "type": "box", "size": [3.40, 1.22, 0.60], "position": [0, 0, 1.29]},
   {"name": "glass_l", "type": "box", "size": [0.56, 0.05, 0.34], "position": [-1.1, -0.615, 1.33],
    "color": [0.18, 0.26, 0.34], "roughness": 0.12, "metallic": 0.1},
   {"name": "tyre_fl", "type": "cylinder", "radius": 0.3, "depth": 0.17,
    "position": [1.15, -0.66, 0.30], "rotation": [90, 0, 0], "color": [0.09, 0.09, 0.11],
    "vertices": 32, "roughness": 0.75},
   {"name": "hub_fl", "type": "cylinder", "radius": 0.15, "depth": 0.185,
    "position": [1.15, -0.66, 0.30], "rotation": [90, 0, 0], "color": [0.55, 0.55, 0.58],
    "vertices": 24, "metallic": 0.7, "roughness": 0.3}
 ]}
```

耗时：每个三维资产是一次独立 Blender 进程。做过本地暂存后单资产数十秒，仍在共享盘上时可达数分钟。所以一次 `run` 只排 1–2 个三维资产，`samples` 用 2–4（预览够用），`views` 只写必要角度。`doctor` 报 `blender_slow_storage: true` 时先暂存，见 [runtime-setup.md](runtime-setup.md#三维)。

含 GLB 的包会自动带 `vendor/gltf-loader.js` 与 `vendor/three.module.js`。

## 状态一致

同 `key` 的多个状态必须逻辑尺寸、像素尺寸、`pivot` 相同，可见边界能还原到同一原始画布。

脚本会在 `image_record` 里给代码链的原生 alpha 留出安全画布边距，避免阴影贴边被误判为未分离。
