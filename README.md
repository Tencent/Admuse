<p align="center">
  <a href="https://tencent.github.io/Admuse/"><img src="assets/readme/admuse.svg" width="288" alt="AdMuse"></a>
</p>

<p align="center"><strong>Overview</strong> &nbsp; · &nbsp; <a href="admuse-video/README.md">Video</a> &nbsp; · &nbsp; <a href="admuse-image/README.md">Image</a> &nbsp; · &nbsp; <a href="admuse-playable/README.md">Playable</a> &nbsp; · &nbsp; <a href="README.zh.md">简体中文</a></p>

<h3 align="center">Turn a product photo into a video, a set of images or a playable ad.</h3>

<table width="100%">
<tr>
<td width="100%" valign="top">
  <h2><a href="admuse-video/README.md">AdMuse Video →</a></h2>
  <p>Choose a sample, direct each shot and edit the cut. <a href="admuse-video/README.md#demo-gallery">Watch demos</a> · <a href="admuse-video/samples/CATALOG.md">Browse samples</a></p>
  <p align="center"><a href="admuse-video/README.md"><img src="assets/readme/asset-overview.webp" width="100%" alt="Video shots, presenters, captions and effects"></a></p>
</td>
</tr>
<tr>
<td width="100%" valign="top">
  <h2><a href="admuse-image/README.md">AdMuse Image →</a></h2>
  <p>Turn one product photo into a nine-panel story. <a href="admuse-image/README.md#demo-gallery">Browse 12 ad sets</a> · <a href="admuse-image/README.md#skill-comparisons">Compare results</a> · <a href="https://arxiv.org/abs/2612.42008">Technical report</a></p>
  <p align="center"><a href="admuse-image/README.md"><img src="assets/image/previews/admuse-image.webp" width="100%" alt="Cat food and a plush charm in two nine-panel ads"></a></p>
</td>
</tr>
<tr>
<td width="100%" valign="top">
  <h2><a href="admuse-playable/README.md">AdMuse Playable →</a></h2>
  <p>Play 33 HTML builds from briefs, clips, store pages and existing playables. <a href="admuse-playable/README.md#from-scratch">From scratch</a> · <a href="admuse-playable/README.md#playable-to-playable">Playable to playable</a> · <a href="admuse-playable/README.md#interactive-products">Interactive products</a> · <a href="https://arxiv.org/abs/2612.42888">Technical report</a></p>
  <p align="center"><a href="admuse-playable/README.md"><img src="assets/playable/cover.webp" width="100%" alt="Miaomiao with Snack hunt, Alpine triples, Neon strike and Flick football"></a></p>
</td>
</tr>
</table>

## Quickstart

From the repository root, install the skill for the format you want to make. Attach a product photo in your agent and try a prompt below.

```sh
npx skills add ./admuse-video --skill admuse-video
npx skills add ./admuse-image --skill admuse-image
npx skills add ./admuse-playable --skill admuse-playable
```

| Format | Try this with a photo of a travel mug |
| --- | --- |
| [Video](admuse-video/README.md) | Open with a commuter running for a train. Show the lid snapping shut in close-up, then cut to the cup inside a dry bag. |
| [Image](admuse-image/README.md) | Create a three-by-three grid. Put the mug in the center and use the surrounding panels for lid details and everyday scenes. Keep the logo legible. |
| [Playable](admuse-playable/README.md) | Drag the lid into place, then swipe to tilt the mug. On release, return it upright and reveal the dry bag. |

## Workspaces and resources

- [Video Studio](studio/video/README.md) · [Image & Playable Studio](studio/image-playable/README.md)
- [Video asset library](ASSETS.md) · [StePO prompt optimization](admuse-image/stepo/README.md)
- [Contributing](CONTRIBUTING.md) · [License](LICENSE) · [Video notices](admuse-video/NOTICE) · [Image notices](admuse-image/NOTICE) · [StePO MIT](admuse-image/stepo/LICENSE)

## Project links

[Website](https://tencent.github.io/Admuse/) · [Hugging Face](https://huggingface.co/rakowang089/AdMuse-Video) · [WeChat](assets/readme/wechat.png)

<p>
  <a href="assets/readme/wechat.png"><img src="assets/readme/wechat.png" width="224" alt="QR code for the AdMuse WeChat user group"></a><br>
  Scan to join the AdMuse WeChat user group
</p>

## Star History

<a href="https://www.star-history.com/?repos=Tencent%2FAdMuse&type=date&legend=top-left">
 <picture>
   <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=Tencent/Admuse&type=date&theme=dark&legend=top-left" />
   <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=Tencent/Admuse&type=date&legend=top-left" />
   <img width="640" alt="Star History Chart" src="https://api.star-history.com/chart?repos=Tencent/Admuse&type=date&legend=top-left" />
 </picture>
</a>

---

Code under [Apache 2.0](LICENSE) · [Assets](ASSETS.md) · [Third-party notices](admuse-video/NOTICE)
