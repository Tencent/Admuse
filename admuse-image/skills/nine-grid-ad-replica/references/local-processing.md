# 本地图像处理

## 目录
- 活动脚本
- 命令
- 契约
- 交付边界

## 活动脚本

- **独立模式**：直接运行 `python3 "$SKILL_DIR/scripts/grid_image.py" ...`，不要把源码读入上下文。
- **AdCreativeBuddy MCP 模式**：也可通过 `mcp__adcreativebuddy-tools__run_skill_script`（`skill="nine-grid-ad-replica"`、`script="grid_image.py"`）调用。

脚本负责计划校验、定向重生成范围计算、单格归一化、重复组字节复制、跨格切片、按九个磁盘投放文件生成内部预览图、九文件清单检查和展示参数输出。脚本失败即报告并停止，不用临时脚本绕过。

## 命令

```bash
python3 "$SKILL_DIR/scripts/grid_image.py" plan --spec work/nine-grid-ad-replica/plan.json --strict
python3 "$SKILL_DIR/scripts/grid_image.py" normalize --src work/nine-grid-ad-replica/raw-G1.png --out outputs/nine-grid-ad-replica/G1.png
python3 "$SKILL_DIR/scripts/grid_image.py" copy --spec work/nine-grid-ad-replica/plan.json --group D1 --src outputs/nine-grid-ad-replica/G1.png --out outputs/nine-grid-ad-replica/G5.png --out outputs/nine-grid-ad-replica/G9.png
python3 "$SKILL_DIR/scripts/grid_image.py" slice --spec work/nine-grid-ad-replica/plan.json --group S1 --image work/nine-grid-ad-replica/raw-span-S1.png --cells 7,8 --out outputs/nine-grid-ad-replica/G7.png --out outputs/nine-grid-ad-replica/G8.png
python3 "$SKILL_DIR/scripts/grid_image.py" preview --spec work/nine-grid-ad-replica/plan.json --dir outputs/nine-grid-ad-replica --out work/nine-grid-ad-replica/nine-grid-preview.png
python3 "$SKILL_DIR/scripts/grid_image.py" show --spec work/nine-grid-ad-replica/plan.json --dir outputs/nine-grid-ad-replica
python3 "$SKILL_DIR/scripts/grid_image.py" regen --spec work/nine-grid-ad-replica/plan.json --cells 3,7 --strict
```

独立运行下路径默认相对当前工作目录（`outputs/nine-grid-ad-replica/...`、`work/nine-grid-ad-replica/...`）；在 AdCreativeBuddy 会话内，`/workspace/...` 逻辑路径由 `ADCREATIVEBUDDY_SESSION_WORKSPACE` 自动映射。

`plan` 校验整图参考、九格角色与功能、结构复核、重复组 `shared_path`、展示参数、九个磁盘投放路径、重复组复制计划与切图组切片计划。`normalize` 归一化单图或重复组首格；`copy` 只能用于 `duplicate` 组，按 `--out` 逐格字节复制副本；`slice` 只能用于 `span` 组，按行优先顺序逐格输出独立切片；`preview` 按磁盘 `G1`→`G9` 九张投放单图生成内部预览图；`show` 校验九个投放文件与展示路径并输出 3×3 只读展示参数；`regen` 计算获批任务与更新路径。

每个 `--out` 都明确列出 `outputs/nine-grid-ad-replica/` 顶层路径。重复组副本路径用于磁盘交付，不进入展示 `rows`；副本与首格内容一致，但路径互不相同。切图组 `--out` 逐格列出且互不重复，禁止用 `copy` 产出切图组格位。内部预览图固定写入 `work/nine-grid-ad-replica/`，不作为投放文件，也不进入展示 `rows`。

## 契约

- 参考九宫格是一张整图；不产生 `ref-cells/`，不读取逐格裁切文件。不会自动合成参考合图；缺合图时只问一次并停止。
- `outputs/nine-grid-ad-replica/` 顶层恰好包含 `G1.png`…`G9.png` 九个最终投放文件；不生成 `nine-grid.png`。
- 重复组必须有 `shared_path`，且等于组内行优先首格的 `outputs/nine-grid-ad-replica/G<n>.png`；展示 `rows` 组内格位重复引用该路径，副本路径不得出现在 `show_media.rows`。
- 切图组 `slice_plan` 按行优先顺序为每格生成独立路径，`--out` 数量等于格位数且互不重复；展示 `rows` 分别引用各自路径。
- `CELL = 1024`；内部预览图为 `3072x3072`，只用于一次视觉校验。
- 生图遵循「宿主内置优先、无内置 Key」策略：优先使用宿主自带生图工具 / MCP `image_generate`；若宿主缺失或不支持多参考图 I2I，先检查 `TOKENHUB_API_KEY`（或 `OPENAI_API_KEY`），未配置时停止并提示用户执行 `export TOKENHUB_API_KEY="your-tokenhub-api-key"`，已配置后再调用 `$BUNDLE_DIR/scripts/tokenhub_image.py`。中间产物落到 `work/nine-grid-ad-replica/`；回执 `image_valid` / `reference_applied` 必须检查。
- 单图检查覆盖真 PNG 格式、1024 方形、非空白图和文件大小。
- 交付检查覆盖九文件清单、重复组副本计划、切图组切片计划与内部预览尺寸。
- 跨格切片比例偏差超过 5% 时失败。
- `show` 输出三行三列、九个 `image` 单元格；`plan.show_media.tool` 独立模式支持 `"local"` / `"host_native"` / `"tokenhub_cli"` / 留空，MCP 模式支持 `"mcp__adcreativebuddy-tools__show_media"`。
- 定向重生成范围为空、等于全九格、或涉及重复组/切图组但未显式确认影响范围时失败。

## 交付边界

归一化、字节复制、切片、内部预览和展示参数输出只改变文件形态或展示方式，不属于画面修复。禁止替换、修补、补图或重绘问题图；问题只报告，用户明确点名并同意后，才用 `regen` 和一轮独立生图更新受影响路径、刷新重复组副本或切图组切片，再重新生成一次内部预览并刷新展示。

每次交付前对该轮内部预览图只做一次视觉校验；定向重生成轮重新生成预览后也只查看一次，不自动修复。
