# 拼板、提示词与匹配

## 目录
- 谁生图
- 分组规则
- 提示词
- 落地后看图
- 匹配框
- 抠图与透明
- 溯源
- 失败处理

## 谁生图

`image_generate` 是唯一入口，脚本不碰任何生图 API。一次调用生成**一张多物体拼板**，不是一张一个对象——`budget.max_model_calls` 计的是拼板张数。

## 分组规则

分组键 `(type, size, sheet_group)`，三者全同才进同一张板。

- `type` 不同 → 分板（`background` 永远单独一张）
- `size` 不同 → 分板，这是最常见的成本陷阱
- `sheet_group` 不同 → 分板

同一对象的多个状态强制绑在同一张，否则跨状态尺度会漂。

省调用：把同类道具的 `size` 统一成最大的那个。确实要不同尺寸时按实际板数设 `budget.max_model_calls`。

`validate` 的 `sheet_breakdown` 说明每张板装了谁，`warnings` 指出因尺寸不统一而拆板。

## 提示词

`run` 已生成完整提示词，放在 `sheets/<id>/request.json` 的 `prompt` 字段，优先直接用。

提示词已包含：一张拼板、确切行列数与对象数、行优先顺序与每个槽位的 key、统一相机与光照、纯色平面背景（明确禁止棋盘格）、禁止场景与投影、禁止文字与边框、共享风格描述与参考图分析。

纯色背景这条要留意：模型有时把棋盘格当成透明指示符画进像素，抠图后会留假透明。提示词已禁止，落地仍要看一眼。

**改写提示词时**把真正发出的文本存到 `<sheet.png>.prompt.txt`。脚本用它算 `prompt_sha256` 并记 `prompt_source=attested_file`；没有这个文件时退回计划内提示词并标 `plan_prompt_unattested`，manifest 摘要就不等于真实请求。

## 落地后看图

脚本判断不了「左上角那个是不是宝箱」，这一步由你做：

1. `vision_analyze` 看整张 `sheet.png`。
2. 确认：对象存在、彼此独立、无跨格粘连、顺序与 `items` 一致、无裁切。
3. 用 `mask` 算框（下一步），不要手写不要目测。

## 匹配框

```json
{"skill": "code2image-art-assets", "script": "art.py",
 "args": ["mask", "--plan", "plan.json", "--run", "runs/x",
          "--sheet-id", "sheet_xxx", "--image", "runs/x/sheets/sheet_xxx/sheet.png",
          "--write-masks"]}
```

它采样整条边框的众数作背景色，只把从边框连通的区域判为背景，按连通域分离主体，按 `sheet["items"]` 声明顺序分配 slot，写出 `matches/<sheet_id>.json`。`--write-masks` 额外在 `matches/masks/` 写与每个 crop 等尺寸的 alpha mask，并回填 `mask_file` / `mask_sha256` / `mask_space`。

**slot 顺序只有一处来源：`sheet["items"]` 的声明顺序。** 提示词按它编号，`mask` 按它分配，切图按它产出。按 key 字母序排会让非字母序的资产错标。

| 返回码 | 含义 |
|---|---|
| `sheet_subject_count_mismatch` | 检出主体数与计划不符，拒绝猜哪个是哪 |
| `sheet_slot_conflict` | 两主体落进同一格，或整行整列为空 |
| `sheet_mask_invalid` | 完全没分离出主体，背景不是纯色 |

出现冲突时不写匹配记录——错贴标签等于浪费整张已付费的图。

**只删从边框连通的背景**：全局颜色差会把主体内接近背景色的部分（紫色车身 vs 洋红底）扣成洞。

`mask` 写出的记录是 `reviewer: "algorithm"` / `decision: "geometry_approved"`，表示框里有独立主体，可以继续切图，不等于视觉批准。

手写记录仍可用于 `mask` 判不出背景的情况：

```json
{"sheet_sha256": "<sheet.png 的 sha256>", "reviewer": "vlm", "decision": "approved",
 "items": [{"key": "chest", "state": "normal", "bbox": [36, 64, 530, 484], "confidence": 0.98}]}
```

`bbox` 为 `[left, top, right, bottom)` 半开区间，`confidence ≥ 0.90`，必须覆盖全部 items 且不重叠。看不清就重生成，不要填假框。

**实际尺寸可能不等于请求尺寸。** provider 常固定返回某个画布。脚本按真实像素裁切并在 provenance 记 `requested_sheet_size` / `actual_sheet_size` / `size_warning`，不丢弃已付费的图。

## 抠图与透明

优先让 `image_generate` 直接给透明背景，脚本检测到原生 alpha 就用。

不透明时按顺序：

1. `mask --write-masks`：从真实像素生成 alpha，首选。
2. 匹配记录里给每项 `mask_file`（尺寸须等于裁切区）。
3. 本地 rembg ONNX，需要 `ASSET_REMBG_MODEL_PATH` 指向已核验权重。

都没有时报 `rembg_missing`。加透明外边距不算抠图。

**不要把背景色当全局阈值。** 主体与背景色接近时会被扣穿。正确顺序：先定背景色与容差；只删从边界连通的区域；再处理主体内部低饱和度的残留（投影里的背景色）。只做第二步会留残色，只做第一步会扣穿。

色键结果在白底和黑底各看一次，边缘残色很明显。

`type: background` 本来就该不透明，单独声明，不抠图。

## 溯源

`art.py assets` / `run --sheet` 会按匹配框裁切、缩放到计划尺寸、同 key 多状态共用尺度与锚点，并记录 `sheet_sha256`、`matching_sha256`、裁切变换与 mask 摘要。来源继承父拼板，标 `source=image_model`；裁切与缩放都不改变来源。

## 失败处理

| 情况 | 处理 |
|---|---|
| 对象缺失或粘连 | 重生成该批，减少格数或增大间隔 |
| 顺序与计划不符 | 按实际图更新匹配框；错位到无法用时重生成 |
| 尺寸不符 | 按实测值改 `execution.sheet_size` |
| 无 alpha | 见上节 |
| 生成失败 | 记录原因，不自动重投付费请求 |

同一张拼板最多重生成 2 次，重试也计入 `budget.max_model_calls`。仍不合格就把这批标为 failed 并写清缺什么，其余已通过的照常交付。不要为了凑齐而降低 `confidence` 或伪造 bbox。
