# 开放授权的 BGM 和音效

和 `playable-ad-forge` 同一条路径：先用已经确认可投放的文件，否则从下面的曲库下载成品。合成只补缺的那几条，不能拿来代替还没找过的 BGM。

## 确认前清点

维度声明要改声音或方案带 `presentation_layer` 时，运行 `assets audio-survey --html <母本> --save <RUN>/audio_survey.json`，把 `survey` 路径填进 spec 的 `audio_survey`。当前母本字节必须与清点对应，包含 `--source` 覆盖的情况。清点文件不是用户确认范围；同一已确认方案可补清点后继续。只改种子、不改音乐的普通任务不需要清点。标签统计不含脚本字符串和注释；data URI / 文件后缀 / 引擎是文本提示。缺少 `<audio loop>` 不能判断无 BGM，清点也不证明播放。

## 下载

1. `assets audio-sources` 列出曲库、禁止项和 `synth_profiles`。直接按目录找曲，不用通用网页搜索；脚本自己不访问网络。
2. 用宿主 `download_url`（`tcs_tools` 里的同名工具）先下素材页，再下该页公开的成品音频。一次只下一个地址；宿主支持单次下载的总时限时用 `download_timeout_s`（20 秒）。AGS 下载接口不暴露这一时限，不能把 20 秒写成实测硬截止。超时或失败就记录该地址并换曲库顺序中的下一个来源，不重试同一地址，也不要同时运行 `--help`。看 `ok`，再用返回的 `sandbox_path`。不要用 curl、wget 或沙箱里的 HTTP。
3. 下载成功后 `assets audio-import`。它核对声明的授权字段，并用 ffmpeg 编成单声道、48kbps 的本地 MP3。编码结果超过 480KB 会拒绝，避免再把未压缩长循环塞进单文件。

| 顺序 | 来源 | 怎么选 |
|---|---|---|
| 1 | 用户给出的文件 | `origin=supplied`，并写下可投放证据 |
| 2 | [OpenGameArt](https://opengameart.org/) | Music 或 Sound Effects 里的同一条投稿 **File(s)**，作者和许可证要在这一页。同样合适时优先 CC0 |
| 3 | [FreePD.cn](https://freepd.cn/music) | 只收详情页上的 MP3，而且 `--recording-match` 要写明这段录音对得上的原作者授权。全站 CC0 声明或只是标题相同不够 |
| 4 | [Incompetech](https://incompetech.com/music/royalty-free/music.html) | 仅当许可证和署名能随成片一起交付。CC-BY 必须有 `--attribution` |

不要用 Mixkit 做试玩配乐，它的音乐条款排除游戏。爱给的条目页在探测里返回 403，Pixabay 同样不可达，SFXMint 常要账号。探测里下通过的某一首不是默认 BGM。

`source_url` 填素材页，不填猜出来的文件编号。曲库的 `licensed` 自动登记支持 CC0 和 CC BY，并核对官方许可证 URL；NC、ND、SA 或未知条款不自动登记。CC BY 的署名须随成片，只写内部笔记不算。若另有独立授权，按 `supplied` 记录证据。工具查声明和文件哈希，不替人核实站点原文或授权范围；素材授权不解除衍生物 `internal_research_only`。

## 嵌入

HTML 只嵌这段本地 MP3，不请求曲库地址，不加自动播放，不改原有静音门。音乐在原玩法首触解锁后循环，0.18 / 0.7 是音乐和提示音的起点，按实听调整，确保提示音不被盖住。`assets audio` 对 `licensed_import` 核对授权声明及编码文件哈希（含 `supplied`）；登记完整后 `fulfilled` 仍是 `null`。用行为与实听核对首触、连续背景乐、原事件反馈和静音；详见 [QA.md](QA.md) §4。

按已确认的 `bed` 区分保留、换曲、加曲和省略。`keep` 保留已识别的音源及播放路径，包内轨用同一成员的哈希作保留证据；仍须在成品上观察实际播放。`replace/add` 要分别听到背景与操作反馈，在两次操作之间验证连续播放。只改视觉的一轮，注意保留上一版已确认的声音和事件反馈，不能为了省事回到早期 HTML 覆盖。

## 补位

开放曲库没有合适版本时，按缺少的角色使用 `assets audio-render --out-dir <RUN>/audio --roles move,win --fallback-reason "..." --text "机械锁扣配对"`。`--material`、`--play` 使用 `synth_profiles` 中的值或省略；编曲主题写进 `--text`。保留已经选好的音乐和音效，不为一个缺失提示音生成或替换整套。`music` 是背景乐；`move` / `win` / `fail` / `cta` 是提示音。原因写明找过什么、为什么不能用。嵌入前复听循环接缝、原事件与混音；声音轨道通过不等于音色合适。
