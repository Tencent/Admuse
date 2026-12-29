<p align="center"><a href="../README.zh.md">总览</a> &nbsp; · &nbsp; <a href="../admuse-video/README.zh.md">视频</a> &nbsp; · &nbsp; <a href="../admuse-image/README.zh.md">图像</a> &nbsp; · &nbsp; <strong>试玩</strong> &nbsp; · &nbsp; <a href="README.md">English</a></p>

<h1 align="center">AdMuse Playable</h1>

<p align="center">点一下，三颗樱桃消失。拉一下，足球飞进球门。</p>

<p align="center">
  <a href="https://arxiv.org/abs/2612.42888"><img height="20" alt="arXiv:2612.42888" src="https://img.shields.io/badge/arXiv-2612.42888-B31B1B?style=flat-square&amp;logo=arxiv&amp;logoColor=white"></a>
</p>

<p align="center"><a href="#零创">零创</a> · <a href="#试玩衍生">试玩衍生</a> · <a href="#商品互动">商品互动</a> · <a href="#快速开始">快速开始</a> · <a href="#离线验收">离线验收</a> · <a href="https://arxiv.org/pdf/2612.42888">技术报告（PDF）</a></p>

<p align="center"><a href="../assets/playable/index.html"><img src="../assets/playable/cover.webp" width="853" alt="妙妙和四款试玩：零食寻宝、雪山三消、霓虹夜场和弹射足球"></a></p>

**先玩一局。** 下载仓库，双击 [试玩大厅](../assets/playable/index.html)。点击动图直接玩，在同一页重玩、返回或下载单个 HTML。无需安装依赖，也不需要模型密钥。

代码托管页有时只显示源码。也可以在仓库根目录运行 `python3 admuse-playable/examples/serve_gallery.py`，再打开 [本地试玩大厅](http://127.0.0.1:18796/)。

[打开图像与试玩工作台](../studio/image-playable/README_CN.md) · [查看技能入口](SKILL.md) · [浏览交互组件](skills/interactive-creative-ad/references/components_guide.md)

## 四种输入，四个可玩的结果

<table width="100%">
<tr>
<td width="25%" align="center" valign="top">
  <strong>文字</strong><br>俯视足球，先入三球获胜。<br><br><a href="../assets/playable/games/kick.html"><img src="../assets/playable/previews/kick.webp" width="164" alt="三球决胜"></a><br><a href="../assets/playable/games/kick.html">▶ 三球决胜</a>
</td>
<td width="25%" align="center" valign="top">
  <strong>录屏</strong><br><a href="../assets/playable/inputs/lantern.mp4">输入 · 原录屏</a><br><br><a href="../assets/playable/games/lantern.html"><img src="../assets/playable/previews/lantern.webp" width="164" alt="灯笼配对"></a><br><a href="../assets/playable/games/lantern.html">▶ 灯笼配对</a>
</td>
<td width="25%" align="center" valign="top">
  <strong>链接</strong><br><a href="https://play.google.com/store/apps/details?id=com.gamovation.tileclub">输入 · 商店页</a><br><br><a href="../assets/playable/games/alpine-triples.html"><img src="../assets/playable/previews/alpine-triples.webp" width="164" alt="雪山三消"></a><br><a href="../assets/playable/games/alpine-triples.html">▶ 雪山三消</a>
</td>
<td width="25%" align="center" valign="top">
  <strong>已有 HTML</strong><br><a href="../assets/playable/games/abyss-original.html">▶ 玩线稿原版</a><br><br><a href="../assets/playable/games/abyss.html"><img src="../assets/playable/previews/abyss.webp" width="164" alt="深海迷宫"></a><br><a href="../assets/playable/games/abyss.html">▶ 深海迷宫</a>
</td>
</tr>
</table>

## 零创

没有可运行的母版时，先把参考中的动作做成一局游戏。比如，灯笼配对要判断数值是否匹配，头球对决要根据落点决定起跳时机。下面的文字是需求摘要，视频左侧是输入片段，右侧是可操作的结果。

### 文字需求

<table width="100%">
<tr>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/kick.html"><img src="../assets/playable/previews/kick.webp" width="202" alt="三球决胜"></a><br>
  <strong><a href="../assets/playable/games/kick.html">▶ 三球决胜</a></strong><br>
  俯视足球，反向拉动棋子，先入三球获胜。
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/water.html"><img src="../assets/playable/previews/water.webp" width="202" alt="彩水分层"></a><br>
  <strong><a href="../assets/playable/games/water.html">▶ 彩水分层</a></strong><br>
  点两支试管，只能倒入空管或相同颜色。
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/candy.html"><img src="../assets/playable/previews/candy.webp" width="202" alt="糖果拼图"></a><br>
  <strong><a href="../assets/playable/games/candy.html">▶ 糖果拼图</a></strong><br>
  拖动糖果块补齐一行，整行一起消除。
</td>
</tr>
</table>

<table width="100%">
<tr>
<td width="25%" align="center" valign="top">
  <a href="../assets/playable/games/beach.html"><img src="../assets/playable/previews/beach.webp" width="202" alt="海滩找不同"></a><br>
  <strong><a href="../assets/playable/games/beach.html">▶ 海滩找不同</a></strong><br>
  找出五处变化，在下图点亮它们。
</td>
<td width="25%" align="center" valign="top">
  <a href="../assets/playable/games/numbers.html"><img src="../assets/playable/previews/numbers.webp" width="202" alt="数字凑十"></a><br>
  <strong><a href="../assets/playable/games/numbers.html">▶ 数字凑十</a></strong><br>
  点两枚相邻的数字，相同或相加等于十就消除。
</td>
<td width="25%" align="center" valign="top">
  <a href="../assets/playable/games/burgers.html"><img src="../assets/playable/previews/burgers.webp" width="202" alt="汉堡小铺"></a><br>
  <strong><a href="../assets/playable/games/burgers.html">▶ 汉堡小铺</a></strong><br>
  点烤炉做汉堡，再按顾客的订单出餐。
</td>
<td width="25%" align="center" valign="top">
  <a href="../assets/playable/games/gems.html"><img src="../assets/playable/gems.webp" width="202" alt="宝石潮汐"></a><br>
  <strong><a href="../assets/playable/games/gems.html">▶ 宝石潮汐</a></strong><br>
  点消三组相邻的同色宝石，空位向下补齐。
</td>
</tr>
</table>

### 参考视频 · 可打开原始片段

<table width="100%">
<tr>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/inputs/lantern.mp4"><img src="../assets/playable/inputs/lantern.webp" width="176" alt="灯笼配对"></a><br><a href="../assets/playable/inputs/lantern.mp4">输入 · 原录屏</a>
</td>
<td width="33%" align="center" valign="top">
  <strong><a href="../assets/playable/games/lantern.html">▶ 灯笼配对</a></strong><br><br>保留灯笼排布，点选相同或凑十的两枚灯笼。
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/lantern.html"><img src="../assets/playable/previews/lantern.webp" width="176" alt="灯笼配对"></a><br><a href="../assets/playable/games/lantern.html">▶ 玩成品</a>
</td>
</tr>
<tr>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/inputs/duel.mp4"><img src="../assets/playable/inputs/duel.webp" width="176" alt="头球对决"></a><br><a href="../assets/playable/inputs/duel.mp4">输入 · 原录屏</a>
</td>
<td width="33%" align="center" valign="top">
  <strong><a href="../assets/playable/games/duel.html">▶ 头球对决</a></strong><br><br>看球的落点，点按起跳，把球顶进对方球门。
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/duel.html"><img src="../assets/playable/previews/duel.webp" width="176" alt="头球对决"></a><br><a href="../assets/playable/games/duel.html">▶ 玩成品</a>
</td>
</tr>
</table>

### 更多录屏创作 · 仅展示成品

<table width="100%">
<tr>
<td width="25%" align="center" valign="top">
  <a href="../assets/playable/games/tile-tower.html"><img src="../assets/playable/previews/tile-tower.webp" width="202" alt="旋转牌塔"></a><br>
  <strong><a href="../assets/playable/games/tile-tower.html">▶ 旋转牌塔</a></strong><br>
  滑动转塔，点选三张相同的牌。
</td>
<td width="25%" align="center" valign="top">
  <a href="../assets/playable/games/feed-the-pup.html"><img src="../assets/playable/previews/feed-the-pup.webp" width="202" alt="小狗开饭"></a><br>
  <strong><a href="../assets/playable/games/feed-the-pup.html">▶ 小狗开饭</a></strong><br>
  收集三根香蕉，让小狗吃到点心。
</td>
<td width="25%" align="center" valign="top">
  <a href="../assets/playable/games/arena-hop.html"><img src="../assets/playable/previews/arena-hop.webp" width="202" alt="连场挑战"></a><br>
  <strong><a href="../assets/playable/games/arena-hop.html">▶ 连场挑战</a></strong><br>
  向后拖动发球，进球后换场地。
</td>
<td width="25%" align="center" valign="top">
  <a href="../assets/playable/games/neon-fruit.html"><img src="../assets/playable/previews/neon-fruit.webp" width="202" alt="霓虹果盘"></a><br>
  <strong><a href="../assets/playable/games/neon-fruit.html">▶ 霓虹果盘</a></strong><br>
  在水果阵列中连线，留意剩余机会。
</td>
</tr>
</table>

### 商店链接

<table width="100%">
<tr>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/alpine-triples.html"><img src="../assets/playable/previews/alpine-triples.webp" width="202" alt="雪山三消"></a><br>
  <strong><a href="../assets/playable/games/alpine-triples.html">▶ 雪山三消</a></strong><br>
  点选露出的三张同类牌，腾出下方槽位。<br>
  <a href="https://play.google.com/store/apps/details?id=com.gamovation.tileclub">输入 · 商店页</a>
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/ice.html"><img src="../assets/playable/previews/ice.webp" width="202" alt="擦冰解谜"></a><br>
  <strong><a href="../assets/playable/games/ice.html">▶ 擦冰解谜</a></strong><br>
  结合商店介绍和需求，来回滑动擦开冰层。<br>
  <a href="https://play.google.com/store/apps/details?id=com.brain.logic.joygame">输入 · 商店页</a>
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/striker.html"><img src="../assets/playable/previews/striker.webp" width="202" alt="三星射门"></a><br>
  <strong><a href="../assets/playable/games/striker.html">▶ 三星射门</a></strong><br>
  拉动蓝色棋子，避开红队的防守。<br>
  <a href="https://play.google.com/store/apps/details?id=com.miniclip.soccerstars&amp;hl=en">输入 · 商店页</a>
</td>
</tr>
</table>

## 试玩衍生

已有可运行的 HTML 时，比较两版对同一次操作的响应。先试深海迷宫：点能沿箭头方向移出的线条，再换一版找同一条路。球场换色则共用同一份射门逻辑，只换配色。

### 原版 HTML → 改版 HTML

<table width="100%">
<tr>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/abyss-original.html"><img src="../assets/playable/previews/abyss-original.webp" width="154" alt="深海迷宫 · 玩原版"></a><br><a href="../assets/playable/games/abyss-original.html">▶ 玩原版</a>
</td>
<td width="33%" align="center" valign="top">
  <strong><a href="../assets/playable/games/abyss.html">深海迷宫</a></strong><br><br>保留箭头迷宫，把白色线稿换成发光的海底遗迹。
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/abyss.html"><img src="../assets/playable/previews/abyss.webp" width="154" alt="深海迷宫 · 玩改版"></a><br><a href="../assets/playable/games/abyss.html">▶ 玩改版</a>
</td>
</tr>
<tr>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/neon-original.html"><img src="../assets/playable/previews/neon-original.webp" width="154" alt="霓虹夜场 · 玩原版"></a><br><a href="../assets/playable/games/neon-original.html">▶ 玩原版</a>
</td>
<td width="33%" align="center" valign="top">
  <strong><a href="../assets/playable/games/neon-strike.html">霓虹夜场</a></strong><br><br>保留按键和起跳动作，对照球门边缘的修订。
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/neon-strike.html"><img src="../assets/playable/previews/neon-strike.webp" width="154" alt="霓虹夜场 · 玩改版"></a><br><a href="../assets/playable/games/neon-strike.html">▶ 玩改版</a>
</td>
</tr>
<tr>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/tower-original.html"><img src="../assets/playable/previews/tower-original.webp" width="154" alt="旋转牌塔 · 玩原版"></a><br><a href="../assets/playable/games/tower-original.html">▶ 玩原版</a>
</td>
<td width="33%" align="center" valign="top">
  <strong><a href="../assets/playable/games/tile-tower.html">旋转牌塔</a></strong><br><br>保留转塔和三张消除，对照开局手势及牌面。
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/tile-tower.html"><img src="../assets/playable/previews/tile-tower.webp" width="154" alt="旋转牌塔 · 玩改版"></a><br><a href="../assets/playable/games/tile-tower.html">▶ 玩改版</a>
</td>
</tr>
<tr>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/alpine-original.html"><img src="../assets/playable/previews/alpine-original.webp" width="154" alt="雪山三消 · 玩原版"></a><br><a href="../assets/playable/games/alpine-original.html">▶ 玩原版</a>
</td>
<td width="33%" align="center" valign="top">
  <strong><a href="../assets/playable/games/alpine-triples.html">雪山三消</a></strong><br><br>保留三张入槽，比较牌面尺寸和间距。
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/alpine-triples.html"><img src="../assets/playable/previews/alpine-triples.webp" width="154" alt="雪山三消 · 玩改版"></a><br><a href="../assets/playable/games/alpine-triples.html">▶ 玩改版</a>
</td>
</tr>
<tr>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/flux.html"><img src="../assets/playable/flux.webp" width="154" alt="球场换色 · 玩原版"></a><br><a href="../assets/playable/games/flux.html">▶ 玩原版</a>
</td>
<td width="33%" align="center" valign="top">
  <strong><a href="../assets/playable/games/flux-sunset.html">球场换色</a></strong><br><br>只换光照和配色，拖拽角度和进球规则不变。
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/flux-sunset.html"><img src="../assets/playable/flux-sunset.webp" width="154" alt="球场换色 · 玩改版"></a><br><a href="../assets/playable/games/flux-sunset.html">▶ 玩改版</a>
</td>
</tr>
</table>

### 更多衍生成品

以下只展示成品，不把相似的游戏当作原版。

<table width="100%">
<tr>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/snack-hunt.html"><img src="../assets/playable/previews/snack-hunt.webp" width="202" alt="零食寻宝"></a><br>
  <strong><a href="../assets/playable/games/snack-hunt.html">▶ 零食寻宝</a></strong><br>
  在零食堆里找到同款，填满顶部的收集格。
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/flick-football.html"><img src="../assets/playable/previews/flick-football.webp" width="202" alt="弹射足球"></a><br>
  <strong><a href="../assets/playable/games/flick-football.html">▶ 弹射足球</a></strong><br>
  拖动底线棋子，松手撞球破门。
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/snow-village.html"><img src="../assets/playable/previews/snow-village.webp" width="202" alt="雪夜小镇"></a><br>
  <strong><a href="../assets/playable/games/snow-village.html">▶ 雪夜小镇</a></strong><br>
  倒计时结束后，点按雪地球场参与争球。
</td>
</tr>
<tr>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/carrom.html"><img src="../assets/playable/previews/carrom.webp" width="202" alt="指尖桌球"></a><br>
  <strong><a href="../assets/playable/games/carrom.html">▶ 指尖桌球</a></strong><br>
  先拖动底部滑杆摆位，再拖动白色击球子。
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/arctic-kick.html"><img src="../assets/playable/previews/arctic-kick.webp" width="202" alt="冰原争顶"></a><br>
  <strong><a href="../assets/playable/games/arctic-kick.html">▶ 冰原争顶</a></strong><br>
  按右下角的跳跃键迎球。
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/savanna-kick.html"><img src="../assets/playable/previews/savanna-kick.webp" width="202" alt="草原对决"></a><br>
  <strong><a href="../assets/playable/games/savanna-kick.html">▶ 草原对决</a></strong><br>
  同一组移动和跳跃操作，换到夕阳球场。
</td>
</tr>
</table>

## 商品互动

同一张商品图可以成为玩家实际操作的对象。咖啡转盘从包装中选出一款风味，玩偶机让你瞄准想要的颜色，汽水罐会记住放入配料的顺序。前两款用 AdMuse Image 的商品图新做，第三款用文案和矢量插画。

### 商品图或文案 → 互动广告

<table width="100%">
<tr>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/coffee.html"><img src="../assets/playable/previews/coffee.webp" width="202" alt="咖啡风味转盘"></a><br>
  <strong><a href="../assets/playable/games/coffee.html">▶ 咖啡风味转盘</a></strong><br>
  转动轮盘，看看今天会遇到哪一款咖啡。<br>
  <a href="../assets/playable/inputs/coffee.webp">输入 · 商品图</a>
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/claw.html"><img src="../assets/playable/previews/claw.webp" width="202" alt="蘑菇玩偶机"></a><br>
  <strong><a href="../assets/playable/games/claw.html">▶ 蘑菇玩偶机</a></strong><br>
  移动抓爪对准喜欢的玩偶，按键抓取。<br>
  <a href="../assets/playable/inputs/forest.webp">输入 · 商品图</a>
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/zest.html"><img src="../assets/playable/zest.webp" width="202" alt="调一罐汽水"></a><br>
  <strong><a href="../assets/playable/games/zest.html">▶ 调一罐汽水</a></strong><br>
  任选三片柑橘，每点一种就添一层颜色。
</td>
</tr>
</table>

示例源码：[咖啡转盘](examples/coffee/wheel.html) · [玩偶机](examples/claw/game.html) · [调汽水](examples/zest.js)。

30 张卡片共用 33 份 HTML，包含 5 份原版。雪山三消和旋转牌塔各有一个成品同时用于展示零创和版本对比。项目样例和教学示例的区别见[素材说明](../assets/playable/README.md)。

## 快速开始

**先玩一局。** 在仓库根目录用 Python 3.10+ 运行下列命令。示例无需模型密钥。

```sh
python3 -m pip install -r admuse-playable/requirements.txt
python3 admuse-playable/examples/build.py
```

用浏览器打开 `workspace/playable/flux.html`。按住球，向左下方稍稍拉动，瞄准右侧光圈后松手。进两球后点 **Play again** 重玩。同目录还有黄昏球场 `flux-sunset.html`、宝石 `gems.html` 和汽水 `zest.html`。

**做自己的试玩。** 在仓库根目录安装技能并检查环境：

```sh
npx skills add ./admuse-playable --skill admuse-playable
python3 admuse-playable/skills/interactive-creative-ad/scripts/agent_toolkit.py doctor
```

把一张有权使用的饮料照片发给智能体，试试这条需求：

> 做一个竖屏试玩。保留罐身轮廓和商标，让我依次点选三片柑橘。每点一片，罐里就升起一层果汁，重复点不加量。集齐后展示成品，允许重玩。交付一个离线 HTML。

实拍图可以直接抠图。需要新背景或精灵图时，优先用智能体自带的生图工具，也可以[配置模型服务](docs/providers.md)。[安装与依赖说明](docs/setup.md)

使用 Python 3.10+ 和 Pillow 可单独重建两个商品案例：

```sh
python3 admuse-playable/examples/coffee/build.py
python3 admuse-playable/examples/claw/build.py
```

## 离线验收

生成示例后，可选装 Playwright，在断网的 Chromium 中用鼠标和触屏事件跑完四个文件：

```sh
python3 -m pip install playwright
python3 -m playwright install chromium
python3 admuse-playable/examples/check.py
```

脚本会检查打偏和扑救不加分、单颗宝石不消除、重复点配料不加量，以及通关后能否重玩。它也会报告页面异常和 HTTP(S) 请求。

[关卡配置与打包](examples/build.py) · [共享舞台](examples/stage.js) · [验收脚本](examples/check.py) · [素材来源与使用范围](../assets/playable/README.md)
