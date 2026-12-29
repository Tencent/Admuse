# 单条试玩的操作剧本

默认用 405×720 CSS 竖屏。横屏素材可用 `--viewport 720x405`，也可给实际要看的尺寸；录制保持该布局与方向，DPR 2，输出原生两倍像素。坐标始终是当前可见画面中的比例，不沿用另一尺寸的落点。`--device ios` 仍是 Chromium 的 iOS UA 模拟，不是 Safari 或真机。

```bash
python -B scripts/toolkit.py record --path creative.zip --viewport 720x405 --script route.json
```

`route.json` 是声明式数组，例如：

```json
[
  {"kind":"tap","selector":"#start"},
  {"kind":"wait","ms":600},
  {"kind":"hold","x":0.72,"y":0.56,"duration_ms":650,"observe_ms":1800},
  {"kind":"drag","points":[{"x":0.18,"y":0.80},{"x":0.27,"y":0.45},{"x":0.44,"y":0.32}],"duration_ms":750}
]
```

- `tap` 支持可见 CSS 选择器或 `x/y`；`hold` 同样支持两类落点，另需 `duration_ms`。
- `swipe` 用 `x/y/to_x/to_y`，可指定 `duration_ms`，旧版未指定时仍为 280ms。`drag` 用 2–12 个坐标点和总时长，路径按长度分配时间。移动段都来自同一次原生触摸。
- `wait` 可为 0–8000ms；长按、滑动和拖拽为 120–4000ms。每个触摸可用 `observe_ms` 指定松手后 250–4000ms 的观察窗口；默认 900ms，可用 `--observe-ms` 改。
- 最多 16 步，等待、手势和反馈合计计划不超过 23 秒。加载或动画慢导致来不及做完时，清单标明未执行步骤，成片仍最多 30 秒。已拦截的 CTA 不会主动终止显式剧本。

有已复核的固定路线时，可以用 `record --path derived.html --replay browser_replay.json --progress-step 3` 转换 `browser replay --report-out` 的回执。`3` 为从零开始的截图步骤，须人工确认是在实际游玩推进（如成功放入拼图），不能用背景动画、点击次数或 CTA 代替。使用同字节 HTML、同视口、Android 无渠道模拟的回执；保留回执旁边的原始检查点目录。只转换普通触摸、定时直线拖拽和等待，按原顺序执行，仍受上述预算限制。缩放页面、键鼠、静音诊断、随机棋盘或严格依赖间隔的路径不直接转换；QA 自己会留观察窗口，转用手工复核的 `--script` 或动态提示。衍生回执不是本次 QA 已经玩到的证明。

没有显式剧本时，素材也可选择暴露 `window.__playableQaNextAction()`，同步返回：

- `{"id":"put-piece-1","action":{"kind":"tap","x":0.28,"y":0.6}}`：提供下一步，ID 在本次运行中唯一，同 ID 不会重复派发。`action` 用上面的触摸类型，不含 `wait`。
- `{"wait":true}`：回合或转场尚未准备好，继续观察直到下一步、结束或耗尽窗口。
- `{"done":true}`：素材自报到达终点；工具短留原始画面，以实际画面核对，不把该字段当作结束卡或通过证据。

实际操作由工具派发。不要让钩子自己触发交互或 CTA。旧版 Soccer Stars 的 `__qa()` 只由兼容适配处理，不是其他游戏的必填接口。没有可验证提示时，只尝试明确的可见控件；未知 Canvas 不盲点，先用原始帧推导剧本。

`record` 的 `page_hint.accepted` 表示最近一次响应形状有效，`ever_accepted` 是历史记录。未观察到反馈时，连续三次无效响应会在同一次录制中转向页面公布的操作或可见控件；等待或重复同一动作 12 秒仍无反馈时，优先使用页面已公布的替代操作，没有替代动作就保留有效等待。若仍缺操作反馈，按返回原因修正提示或用已验证输入补录；本次覆盖完整则不重录。
