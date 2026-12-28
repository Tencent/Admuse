---
name: playable-qa
description: 对单份 HTML5 试玩广告（HTML/HTM 或根 index.html 的 ZIP）做实操质检。真实 Chromium 触摸、跟着页面自己的终场录到约 50 秒，片尾展示实际观察的 CTA，提供机器检查与带时间点的六维观感评分。用于试玩质检、录屏验收、检查试玩交互和跳转。不是改素材、渠道适配或送审工具。
entry-scripts: [toolkit.py]
media-scripts: []
---

# 试玩质检

输入一份最终 HTML/ZIP，输出一条实操录屏，默认竖屏，横屏素材按目标画面录。收到已有 MP4 时可以看片，但不能把它当作本 Skill 对 HTML 执行的质检证据。全程不改原件、不访问商店、不上传。

1. 直接用本目录 `scripts/toolkit.py` 执行 `record --path <HTML或ZIP>`。不要在第一次录屏前通读脚本或 HTML。只有 `record` 报环境错误时才执行 `doctor`。支持 `--out <目录>`、`--device android|ios`（默认 Android 模拟触屏）、`--expect <商店商品链接>` 和 `--mock <已知渠道API>`；只有用户给了渠道上下文或明确需要验证该回调时才开启模拟。`--forbid-early-cta` 仅用于明确禁止加载/首触跳转的要求。宿主走 `run_skill_script` 时显式设置 `timeout: 160`，覆盖 `record` 自身的 140 秒上限及启动、返回开销；本地可用 `python -B <skill路径>/scripts/toolkit.py …`。输出默认 `outputs/playable-qa/<run_id>/`。`record` 的返回已包含 `recording_sha256`、视频时长、检查摘要和帧的绝对路径。
2. 打开成片，核对首屏、有效操作和 CTA。如果不能读取 MP4，用摘要里的 JPG 原帧，不读整份 `recording.json`。`page_hint.accepted` 只说明形状有效；`playback.visible_feedback_actions` 也只统计可见反馈，不等于对局推进。第一次已进入对局并看到实际终场或页面商店请求，就交付这次。已知钩子缺失或不可用，且有同一成品的真实进展回放，可首录就使用 `--replay <回执> --progress-step <零基截图步号>`，或用 [操作剧本](references/PLAY_PLAN.md) 的 `--script`。随机棋盘用能随状态推进的页面提示，不套固定坐标。首录整段没有有效操作时，只有纠正了提示或取得明确可玩的剧本才补录一次；录屏没有打进对局只能作为未完成的诊断材料，不能作为正常质检交付。不拼不同运行，不点击 CTA 凑终场；有反馈但没到终场就写未覆盖。
3. 六维观感以 [RUBRIC.md](references/RUBRIC.md) 为准。`record` 会写出 `report.html`，这时六维是未评分。有图像或视频能力时看片一次，把评分 JSON 交给 `score --recording <recording.json> --path <原件> --sheet <评分JSON>`。`score` 校验后写入 `review.json`，并更新同一份 HTML。评分所需的 `recording_sha256` 用 `record` 或 `show` 的摘要；`show` 默认不输出事件轨迹，`--full` 只在摘要缺少点名字段时使用。用摘要里的时钟和帧 ID 引证。没看到的维度留空并说明原因；宿主无法看片则交付未评分报告和视频，不填中间分，也不要再写一份 Markdown。
4. 交付工具生成的 `preview.mp4` 和 `report.html`。报告里的「下次优化可粘贴的提示」按 playable-ad-forge 的修订要求写成可直接复用的输入：终场由页面在成功、失败 3 次或约 30 秒时自己请求商店，下载文案不写商店或系统名，终场不重玩，画面没有声音开关，文案至少覆盖英文、西班牙文和葡萄牙文。只把这次实际看到的缺口写进提示。成片里的音轨是页面自己播放的声音，不要再用 FFmpeg 去掉音轨或重封装。没采到可听声音时不要断言素材无声。`review_material_ready` 不是审核通过。拦截到商店请求时写「拦截请求」而非「成功打开」；无参渠道回调不证明目的地；广告内画面不够证明到达结束卡时，不用操作次数代替证据。报告不给送审通过或总分。

录屏默认 **405×720 CSS / DPR 2**，原生 **810×1440**，输出 20 fps；横屏或其他布局用 `--viewport WIDTHxHEIGHT`，不把页面拉伸到固定画幅。实玩会跟着页面公布的下一步走到它自己的终场，或实玩预算约 46 秒。页面应在成功次数、失败 3 次或约 30 秒时自己请求商店。只有页面自己报出成功、失败或时间终场却没有商店请求，或者多次有效操作后玩过约 32 秒仍没有请求，才记为缺少自动跳转。只点了一两下就出现闲置结束卡，是这次没有打进有效操作，不能把素材判成缺少跳转。不用结束按钮补这一下。菜单公布了入口就点入口；shot、dragTarget 或棋子上的落点按拖拽走；两个配对点按当前选择点下一格；开场动画没结束就先等。成片加上约 4 秒 CTA 摘要，最长约 50 秒。`video.cadence` 是实际采样率、最长间隔和复用帧数，不是游戏帧率。`--observe-ms` 或剧本中的 `observe_ms` 调整松手后的反馈窗口；机器区分短暂、持续和延迟画面变化，不把任何一种当成通关。可选页面提示只提供下一步。下一步可以来自 `window.__playableQaNextAction`、函数或方法形式的 `window.__qa` / `window.qa`，以及页面已经挂出来的 `PLAYABLE_QA`、`Playable.goodMove`、`__tc.hint`。棋盘按钮上直接写着数字或字母时，按按钮上的值走下一步。这些都没有，就不猜一块空白画布。开场文案是 Play Now 的按钮按商店按钮处理，不拿它冒充试玩。成片先留无遮挡试玩画面，再加独立 CTA 摘要；`video.summary_start_ms` 是两段分界。页面自报结束和工具摘要都不能代替看到真实结束卡。全程不加速、不修改玩法。

成片的原声来自主页面 Web Audio／媒体元素探针，取到多路时按同一时钟混合，不录麦克风。探针不是系统声卡录制，没采到不能断言页面无声；采到音轨也不能证明有 BGM 或动态静音通过。交付原始 `preview.mp4`，不二次压缩或去音轨。默认只检查一个模拟设备的一条试玩路径。

运行依赖：Linux 独立网络命名空间、Playwright 与 Chromium、Pillow、H.264 FFmpeg 与 CJK 字体。`doctor` 返回 `ok: true` 后继续 `record`。工具先尝试启用 Chromium 进程沙箱；AGS 等环境无法再嵌套时，只在已进入独立网络命名空间后继续，记 `chromium_process_sandbox: false`，不要改用 `--no-sandbox` 手工重跑。FFmpeg 可用 PATH 或 `imageio-ffmpeg`。只使用输入包内资源。
