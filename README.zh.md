<p align="center">
  <a href="https://tencent.github.io/Admuse/"><img src="assets/readme/admuse.svg" width="288" alt="AdMuse"></a>
</p>

<p align="center"><strong>总览</strong> &nbsp; · &nbsp; <a href="admuse-video/README.zh.md">视频</a> &nbsp; · &nbsp; <a href="admuse-image/README.zh.md">图像</a> &nbsp; · &nbsp; <a href="admuse-playable/README.zh.md">试玩</a> &nbsp; · &nbsp; <a href="README.md">English</a></p>

<h3 align="center">一张商品图，做成一条视频、一组广告图或一个试玩广告。</h3>

<table width="100%">
<tr>
<td width="100%" valign="top">
  <h2><a href="admuse-video/README.zh.md">AdMuse Video →</a></h2>
  <p>选择一条样片，规划每个镜头，再在画布上剪辑成片。 <a href="admuse-video/README.zh.md#演示画廊">观看样片</a> · <a href="admuse-video/samples/CATALOG.md">样例库</a></p>
  <p align="center"><a href="admuse-video/README.zh.md"><img src="assets/readme/asset-overview.webp" width="100%" alt="广告镜头、出镜人物、字幕与特效"></a></p>
</td>
</tr>
<tr>
<td width="100%" valign="top">
  <h2><a href="admuse-image/README.zh.md">AdMuse Image →</a></h2>
  <p>从一张商品参考图出发，用九格画面讲好一个故事。 <a href="admuse-image/README.zh.md#案例画廊">浏览 12 组案例</a> · <a href="admuse-image/README.zh.md#技能对比">技能对比</a> · <a href="https://arxiv.org/abs/2612.42008">技术报告</a></p>
  <p align="center"><a href="admuse-image/README.zh.md"><img src="assets/image/previews/admuse-image.webp" width="100%" alt="猫粮和企鹅挂件的两套九宫格广告"></a></p>
</td>
</tr>
<tr>
<td width="100%" valign="top">
  <h2><a href="admuse-playable/README.zh.md">AdMuse Playable →</a></h2>
  <p>从文字、录屏、商店链接或已有 HTML 出发，打开 33 份可操作的试玩。<a href="admuse-playable/README.zh.md#零创">零创</a> · <a href="admuse-playable/README.zh.md#试玩衍生">试玩衍生</a> · <a href="admuse-playable/README.zh.md#商品互动">商品互动</a> · <a href="https://arxiv.org/abs/2612.42888">技术报告</a></p>
  <p align="center"><a href="admuse-playable/README.zh.md"><img src="assets/playable/cover.webp" width="100%" alt="妙妙和四款试玩：零食寻宝、雪山三消、霓虹夜场和弹射足球"></a></p>
</td>
</tr>
</table>

## 快速开始

在本仓库根目录按需选择一条命令。安装后，向智能体发送商品图和下方任意一条示例需求。

```sh
npx skills add ./admuse-video --skill admuse-video
npx skills add ./admuse-image --skill admuse-image
npx skills add ./admuse-playable --skill admuse-playable
```

| 形式 | 以一张保温杯照片为例 |
| --- | --- |
| [Video](admuse-video/README.zh.md) | 上班族赶火车。特写拍下杯盖扣紧的一瞬间，切到包里，杯子旁边的文件依然干爽。 |
| [Image](admuse-image/README.zh.md) | 做一套九宫格。中心放杯子，周围展示杯盖细节和日常使用场景。每格都要看清商标。 |
| [Playable](admuse-playable/README.zh.md) | 拖动杯盖扣紧，再滑动倾斜杯身。松手后让杯子回正，展示包里依旧干爽。 |

## 工作台和资料

- [Video Studio](studio/video/README.md) · [Image & Playable Studio](studio/image-playable/README_CN.md)
- [视频素材库](ASSETS.md) · [StePO 提示词优化](admuse-image/stepo/README.md)
- [贡献指南](CONTRIBUTING.md) · [License](LICENSE) · [Video notices](admuse-video/NOTICE) · [Image notices](admuse-image/NOTICE) · [StePO MIT](admuse-image/stepo/LICENSE)

## 项目链接

[官网](https://tencent.github.io/Admuse/) · [Hugging Face](https://huggingface.co/rakowang089/AdMuse-Video) · [微信](assets/readme/wechat.png)

<p>
  <a href="assets/readme/wechat.png"><img src="assets/readme/wechat.png" width="224" alt="AdMuse 微信群二维码"></a><br>
  扫码加入 AdMuse 微信群
</p>

## Star 历史

<a href="https://www.star-history.com/?repos=Tencent%2FAdMuse&type=date&legend=top-left">
 <picture>
   <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=Tencent/Admuse&type=date&theme=dark&legend=top-left" />
   <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=Tencent/Admuse&type=date&legend=top-left" />
   <img width="640" alt="Star 历史图表" src="https://api.star-history.com/chart?repos=Tencent/Admuse&type=date&legend=top-left" />
 </picture>
</a>

---

代码基于 [Apache 2.0](LICENSE) · [素材](ASSETS.md) · [第三方声明](admuse-video/NOTICE)
