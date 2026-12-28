# Dynamic Parameters (`params`)

## `orientation` (画幅朝向 / Canvas Orientation)
- **Default**: `portrait` (`720×1280` 竖屏)
- **Options**:
  - `portrait`（竖屏 9:16）：默认移动端竖屏画布 `720×1280`，主舞台交互安全区为 `Y = 0.14H .. 0.86H`。
  - `landscape`（横屏 16:9）：横屏画布 `1280×720`，适合横版桌面或宽幅场景展示。

## `tier` (制作深度 / Production Mode)
- **Default**: `standard`
- **Options**:
  - `standard`（标准定制）：定制角色精灵图、专属交互代码与真机三视口截图验证。
  - `high_fidelity`（高保真精修）：在标准定制基础上增加多轮视觉细节打磨与卖点奇观强化。
  - `fast`（快速预览）：优先复用已有素材快速组装可交互原型。
