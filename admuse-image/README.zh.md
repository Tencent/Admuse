<p align="center"><a href="../README.zh.md">总览</a> &nbsp; · &nbsp; <a href="../admuse-video/README.zh.md">视频</a> &nbsp; · &nbsp; <strong>图像</strong> &nbsp; · &nbsp; <a href="../admuse-playable/README.zh.md">试玩</a> &nbsp; · &nbsp; <a href="README.md">English</a></p>

<h1 align="center">AdMuse Image</h1>

<p align="center">一件商品，九张图，一个故事。</p>

<p align="center"><a href="#快速开始">快速开始</a> · <a href="#案例画廊">12 组案例</a> · <a href="#技能对比">5 组对比</a> · <a href="#stepo">StePO</a> · <a href="#模型卡片">模型卡片</a> · <a href="https://huggingface.co/spaces/ZhangxinruBIT/AdMuse-Image">Hugging Face</a></p>

<p align="center">
  <a href="../assets/image/admuse-image.png"><img src="../assets/image/previews/admuse-image.webp" width="853" alt="Cat food and a penguin charm shown in two nine-panel ads"></a>
</p>

同样是商品广告，猫粮适合从一家人的喂猫日常讲起，企鹅挂件则适合拉近镜头，展示绒毛和挂在包上的样子。AdMuse Image 把九格一起规划，让每一张图承担不同的任务。

[观看红锅短片](https://github.com/user-attachments/assets/1aa0845a-8b9c-49b5-9ac5-678a88624601) · [打开图像与试玩工作台](../studio/image-playable/README_CN.md) · [查看技能入口](SKILL.md)

## 快速开始

在本地仓库根目录运行以下命令。[环境说明](docs/first-start.md)介绍了 Python、Pillow 和九宫格处理工具。

```sh
npx skills add ./admuse-image --skill admuse-image
python3 -m pip install -r admuse-image/requirements.txt
```

把参考图发给智能体，试试这条需求。

> 给这套茶具做一组九宫格广告。中间放整套茶具，三张特写分别拍釉色、杯沿和出水，其他格子拍朋友们一起喝茶的下午。

可以使用智能体自带的生图工具，也可以[配置模型服务](docs/providers.md)。保留规划和参考图，下一版就能只改需要调整的格子。

| 任务 | 技能 |
| --- | --- |
| 按参考九宫格的版式替换商品 | [九宫格复刻](skills/nine-grid-ad-replica/SKILL.md) |
| 单图换品或生成四个创意方向 | [单图广告](skills/ad-image-replica/SKILL.md) |
| 规划电商详情页或商品组图 | [电商套图](skills/ad-ecommerce-set/SKILL.md) |
| 扩展构图以适配其他比例 | [多比例扩图](skills/ad-multi-ratio/SKILL.md) |
| 为不同人群设计同一商品的九宫格 | [人群九图](skills/persona-nine/SKILL.md) |

## 案例画廊

### 精选广告

点击任意九宫格查看原图。

<table>
<tr>
<td align="center" valign="top" width="33%">
  <a href="../assets/image/lip.jpg"><img src="../assets/image/previews/lip.webp" width="250" alt="Velvet lip tint. A swatch, a close-up and the full look."></a><br>
  <strong><a href="../assets/image/lip.jpg">丝绒唇釉</a></strong><br>
  从试色到完整妆容
</td>
<td align="center" valign="top" width="33%">
  <a href="../assets/image/power.jpg"><img src="../assets/image/previews/power.webp" width="250" alt="Car charger. Ports, cable and in-car setup."></a><br>
  <strong><a href="../assets/image/power.jpg">车载充电器</a></strong><br>
  接口、线材和车内使用场景
</td>
<td align="center" valign="top" width="33%">
  <a href="../assets/image/loquat.jpg"><img src="../assets/image/previews/loquat.webp" width="250" alt="Loquat tea. Fresh fruit, ice and a summer picnic."></a><br>
  <strong><a href="../assets/image/loquat.jpg">枇杷茶</a></strong><br>
  鲜果、冰块和夏日野餐
</td>
</tr>
<tr>
<td align="center" valign="top" width="33%">
  <a href="../assets/image/tea.jpg"><img src="../assets/image/previews/tea.webp" width="250" alt="Blue and white porcelain. One moon frames nine views."></a><br>
  <strong><a href="../assets/image/tea.jpg">青花瓷</a></strong><br>
  一轮明月串起九个角度
</td>
<td align="center" valign="top" width="33%">
  <a href="../assets/image/forest.jpg"><img src="../assets/image/previews/forest.webp" width="250" alt="Mushroom toys. A whole collection in one meadow."></a><br>
  <strong><a href="../assets/image/forest.jpg">蘑菇玩偶</a></strong><br>
  同一片草地上的全套玩偶
</td>
<td align="center" valign="top" width="33%">
  <a href="../assets/image/gift.jpg"><img src="../assets/image/previews/gift.webp" width="250" alt="Beauty gift set. Lipsticks and a gift box in deep red."></a><br>
  <strong><a href="../assets/image/gift.jpg">美妆礼盒</a></strong><br>
  深红色的口红和礼盒
</td>
</tr>
</table>

#### 更多商品与风格

<table>
<tr>
<td align="center" valign="top" width="33%">
  <a href="../assets/image/apple.jpg"><img src="../assets/image/previews/apple.webp" width="250" alt="Green apple juice. From orchard to bottle."></a><br>
  <strong><a href="../assets/image/apple.jpg">青苹果汁</a></strong><br>
  从果园到装瓶
</td>
<td align="center" valign="top" width="33%">
  <a href="../assets/image/coffee.jpg"><img src="../assets/image/previews/coffee.webp" width="250" alt="Coffee selection. Three blends and their serving styles."></a><br>
  <strong><a href="../assets/image/coffee.jpg">咖啡组合</a></strong><br>
  三种拼配和冲泡方式
</td>
<td align="center" valign="top" width="33%">
  <a href="../assets/image/home.jpg"><img src="../assets/image/previews/home.webp" width="250" alt="Warm interiors. A room-by-room tour."></a><br>
  <strong><a href="../assets/image/home.jpg">家居空间</a></strong><br>
  从一间房走到下一间
</td>
</tr>
<tr>
<td align="center" valign="top" width="33%">
  <a href="../assets/image/sock.jpg"><img src="../assets/image/previews/sock.webp" width="250" alt="Colorful socks. Patterns, texture and fit."></a><br>
  <strong><a href="../assets/image/sock.jpg">彩色袜子</a></strong><br>
  展示图案、质感和上脚效果
</td>
<td align="center" valign="top" width="33%">
  <a href="../assets/image/color.jpg"><img src="../assets/image/previews/color.webp" width="250" alt="Art markers. From the box to the color chart."></a><br>
  <strong><a href="../assets/image/color.jpg">马克笔</a></strong><br>
  从包装盒到色卡
</td>
<td align="center" valign="top" width="33%">
  <a href="../assets/image/bead.jpg"><img src="../assets/image/previews/bead.webp" width="250" alt="Bead craft kit. From loose beads to finished charms."></a><br>
  <strong><a href="../assets/image/bead.jpg">串珠套装</a></strong><br>
  从散珠到挂件
</td>
</tr>
</table>

## 技能对比

下面五组示例对比了同一需求下，使用与未使用生产技能时的输出。参考广告仅用于演示。

### 唇釉

重点看管盖的大理石纹、竖排标识和模特，以及九格之间的镜像关系。

<p align="center">
  <a href="../assets/image/skill-compare-lip-tint.jpg"><img src="../assets/image/previews/skill-compare-lip-tint.webp" width="100%" alt="Lip tint. Reference, product photos, the grid without the skill and the grid with the skill."></a>
</p>

### 在线钢琴课

对照两次直接生成的结果，查看讲师形象、课程卖点和领取步骤。

<p align="center">
  <a href="../assets/image/skill-compare-piano-course.jpg"><img src="../assets/image/previews/skill-compare-piano-course.webp" width="100%" alt="Piano course. Reference, product photos, two grids without the skill and the grid with the skill."></a>
</p>

### 电影工作室游戏

观察上方六格能否连成完整场景，以及下方三格的游戏信息是否保留。

<p align="center">
  <a href="../assets/image/skill-compare-movie-studio.jpg"><img src="../assets/image/previews/skill-compare-movie-studio.webp" width="100%" alt="Movie studio game. Reference, gameplay frames, the grid without the skill and the grid with the skill."></a>
</p>

### 个人贷款

对比聊天式排版和普通横幅，查看转账卡片与底部说明的位置。

<p align="center">
  <a href="../assets/image/skill-compare-loan-chat.jpg"><img src="../assets/image/previews/skill-compare-loan-chat.webp" width="100%" alt="Personal loan. Reference, product photos, the image without the skill and the image with the skill."></a>
</p>

### 恋爱游戏

留意羽饰、服装、人物姿势和标题首字的差别。

<p align="center">
  <a href="../assets/image/skill-compare-romance-game.jpg"><img src="../assets/image/previews/skill-compare-romance-game.webp" width="100%" alt="Romance game. Reference, key art, the image without the skill and the image with the skill."></a>
</p>

## StePO

[StePO](stepo/README.md) 用同一批任务反复评测规划器的提示词，比较哪些修改起效，再压缩多余的指令。可以先运行离线广告语示例，观察一轮修改如何被保留或撤回。示例使用模拟模型，无需 API 密钥。

在独立的 Python 环境里，从仓库根目录运行以下命令。

```bash
cd admuse-image/stepo
python3 -m pip install -e .
cd examples/01_quickstart_mock
APO_LLM_BACKEND=mock bash scripts/run_quickstart.sh
```

重跑示例会重置该示例的运行状态。[架构说明](stepo/docs/ARCHITECTURE.md) · [配置指南](stepo/docs/CONFIGURATION.md) · [MIT 许可证](stepo/LICENSE)

## 模型卡片

研究流程里，规划器为每一格安排内容和参考图。渲染器生成画面后，质检模型逐格核对商品细节。排序模型根据预估的点击吸引力对通过质检的整组方案排序，为挑选更能吸引用户的广告提供依据。实际点击率增幅仍需线上实验验证。

| 模型 | 示例输出 |
| --- | --- |
| Plan | 九条画面指令及各自的参考图 |
| Critic | 整组是否通过、问题格号和依据 |
| Reward | 同一需求下多组候选的相对排序 |

[在 Hugging Face 查看三张双语模型卡片](https://huggingface.co/spaces/ZhangxinruBIT/AdMuse-Image)。交互演示使用虚构音箱和示例分数。仓库包含技能与本地工作台，不含模型权重或训练数据。

[素材说明](../assets/image/README.md) · [许可证](LICENSE) · [版权声明](NOTICE)
