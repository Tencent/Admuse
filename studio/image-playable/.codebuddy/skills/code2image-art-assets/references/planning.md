# 计划与路由

## 目录
- 顶层字段
- references / style
- assets
- 预算与执行
- 从需求到清单

## 顶层字段

| 字段 | 必填 | 作用 |
|---|---|---|
| `schema_version` | 是 | 固定 `"3.0"` |
| `run_id` | 是 | 决定默认输出目录，`^[a-z0-9][a-z0-9_-]{0,63}$` |
| `references` | 是 | 1–32 张参考图 |
| `assets` | 是 | 1–1000 个资产 |
| `budget` | 是 | 资产数、拼板数、交付体积 |
| `style` | 否 | 三条链共用的画风 |
| `target` | 否 | `atlas`、`atlas_max_size`、`max_triangles` |
| `execution` | 否 | 并发数、每板格数、拼板尺寸 |
| `image_model` | 否 | 生图模型名与实测返回尺寸 |

计划里只放机器要消费的字段。需求原文、取舍理由、假设列表写在回复里。

## references / style

`references[]` 必填 `id`、`file`、`analysis`、`license`。

- `file` 相对计划文件，必须可解码，超 64 MP 拒绝。
- `analysis` 逐字拼进引用它的拼板提示词，写视觉描述（配色、材质、轮廓、光照、视角）。
- `license` 取 `user_owned` 或 `licensed`。

`style`：

| 字段 | 作用 |
|---|---|
| `preset` | `flat` / `soft_casual` / `outlined`，决定代码链调色板与 tokens |
| `description` | 拼进每张拼板提示词，让生图与代码 UI 风格一致 |
| `palette` / `tokens` | 覆盖预设值，键必须已存在于预设 |

## assets

必填 `key`、`type`、`size`。

| 字段 | 作用 |
|---|---|
| `key` | 唯一标识，小写字母/数字/下划线 |
| `type` | `sprite` / `ui` / `background` / `model` |
| `size` | `[w, h]` 像素画布 |
| `purpose` | 下游怎么用，进 manifest、总览图标签与审查骨架 |
| `chain` | `auto`（默认）/ `code2image` / `image_model` / `model_3d` |
| `pivot` | 归一化锚点，默认 `[0.5, 0.5]` |
| `states` | 展开成 `key__state`，默认只写 `normal` |
| `facing` | 朝向声明，进拼板提示词并记录到 manifest |
| `code` | `template`+`params`、`svg` 或 `model` |
| `model.prompt` | 该资产在拼板提示词里的那一句 |
| `model.sheet_group` | 同组共用一张拼板 |
| `reference_ids` | 只引用指定参考图 |

`facing` 取 `up` / `up_right` / `right` / `down_right` / `down` / `down_left` / `left` / `up_left` / `front` / `isometric`。声明后作为统一朝向写进拼板提示词，切图后原样记入 manifest，下游据此决定翻转或动画方向。

`chain: auto` 的判定顺序固定：

1. 有 `code.model` → `model_3d`
2. 有 `code.template` 或 `code.svg` → `code2image`
3. 只有 `model.prompt` → `image_model`

写错会直接报错：`type: model` 缺 `code.model` 报 `model_requires_blender`；非 `model` 类型给了 `code.model` 报 `model_type_required`。

### type 怎么选

| 情况 | `type` |
|---|---|
| 下游要旋转／换视角／`model()` 加载，或明确要 GLB | `model` |
| 可接受低模近似的可旋转道具 | `model` |
| 更看重与参考图相似度、固定镜头、无需旋转 | `sprite`（`image_model` 或代码） |
| 明确要 PNG／精灵图，或下游只做 `draw()` 平铺 | `sprite` |
| 按钮、图标、面板、地贴 | `ui` 或 `sprite` |

选型理由：

- 三维链是程序化几何拼装，能拼出可辨识的低模道具，轮廓精度低于贴图。需要「按参考图直接生成相似模型」时要 image-to-3D 后端，调 `parts` 做不到。
- 固定镜头、等轴测、只平移既不禁 3D 也不强制 3D，看下游是否需要旋转。
- 单张截图只能说明画面有立体感。交付 GLB 时说「按可旋转需求交付」，不要断言源素材是模型文件。
- 一旦选 `type: model`，就必须交付可加载的 GLB；Blender 不可用时报阻塞，不要改交 PNG。

## 预算与执行

| 字段 | 含义 |
|---|---|
| `budget.max_assets` | 状态展开后的总数上限 |
| `budget.max_model_calls` | 拼板张数上限，唯一成本闸门 |
| `budget.max_delivery_bytes` | 运行包体积上限 |
| `budget.max_wall_seconds` | 墙钟上限，可选 |

| 字段 | 默认 | 作用 |
|---|---|---|
| `execution.code_workers` | 2 | 代码链并发线程（上限 8） |
| `execution.sheet_capacity` | 6 | 每板格数上限（上限 9） |
| `execution.sheet_size` | `[1536, 1536]` | 拼板尺寸，须容纳每格目标像素 |

同一 `key` 的所有状态强制绑在同一张拼板；状态数超 `sheet_capacity` 报 `sheet_state_capacity`。

## 从需求到清单

按试玩流程推，不从参考图数量推：

1. 列出屏幕：开局 / 对局 / 结算。
2. 每屏列出玩家会操作的物件与必须出现的框架。
3. 去掉程序能画的部分（文字、数值、进度、粒子）。
4. 每项确认：哪个屏幕、被谁使用、要不要旋转、要不要状态变体。

参考图取够用即可，核心对局图与必要的状态图通常足够；菜单图只在试玩含菜单时看。

`image_model.model` 记录真实生图模型，也可用 `--model` 或 `ASSET_IMAGE_MODEL`。provider 可能无视请求尺寸：计划写 1024×1024、实际返回 1344×1792 时，脚本按真实像素切图并在 provenance 记 `requested_sheet_size` / `actual_sheet_size` / `size_warning`，实测尺寸同时写进 `runs/<run>/sheet-sizes.json`。下次 `validate` 发现计划与实测不一致会告警，把 `execution.sheet_size` 改成实测值即可。
