// Each entry is [file stem, title, input summary or interaction]. Chinese | English.
// The gallery runs directly from disk, so it does not fetch a manifest.
const groups = [
  {
    id: "create", title: "零创｜从需求做出第一局|From scratch",
    intro: "从文字、录屏或商店链接出发。点卡片直接操作，参考资料单独打开。|Start with text, a clip or a store page. Play the result or open the input separately.",
    sections: [
      { label: "文字需求|Text briefs", items: [
        ["kick", "三球决胜|First to three", "俯视足球，反向拉动棋子，先入三球获胜。|Pull a disc back to shoot. Score three goals."],
        ["water", "彩水分层|Water sort", "点两支试管，只能倒入空管或相同颜色。|Pour into an empty tube or onto the same color."],
        ["candy", "糖果拼图|Candy blocks", "拖动糖果块补齐一行，整行一起消除。|Drag candy into a gap to clear the row."],
        ["beach", "海滩找不同|Spot the difference", "找出五处变化，在下图点亮它们。|Mark five differences in the lower beach scene."],
        ["numbers", "数字凑十|Pairs and tens", "点两枚相邻的数字，相同或相加等于十就消除。|Tap neighbors that match or add up to ten."],
        ["burgers", "汉堡小铺|Burger rush", "点烤炉做汉堡，再按顾客的订单出餐。|Tap the grill, then serve the waiting customer."],
        ["gems", "宝石潮汐|Gem Tide", "点消三组相邻的同色宝石，空位向下补齐。|Clear three clusters. Let the columns refill."]
      ]},
      { label: "参考视频 · 可打开原始片段|Gameplay video · clips included", items: [
        ["lantern", "灯笼配对|Lantern pairs", "保留灯笼排布，点选相同或凑十的两枚灯笼。|Match lanterns by value or by a sum of ten."],
        ["duel", "头球对决|Header duel", "看球的落点，点按起跳，把球顶进对方球门。|Time a jump and head the ball past your rival."]
      ]},
      { label: "更多录屏创作 · 仅展示成品|More video briefs · outputs only", items: [
        ["tile-tower", "旋转牌塔|Tile tower", "滑动转塔，点选三张相同的牌。|Swipe to turn the tower. Tap three matching tiles."],
        ["feed-the-pup", "小狗开饭|Feed the pup", "收集三根香蕉，让小狗吃到点心。|Pick three bananas to feed the pup."],
        ["arena-hop", "连场挑战|Arena hop", "向后拖动发球，进球后换场地。|Pull back to shoot. Score to switch pitches."],
        ["neon-fruit", "霓虹果盘|Neon fruit", "在水果阵列中连线，留意剩余机会。|Connect fruit and watch the attempt counter."]
      ]},
      { label: "商店链接|Store URL", items: [
        ["alpine-triples", "雪山三消|Alpine triples", "点选露出的三张同类牌，腾出下方槽位。|Free up tray space by matching three exposed tiles."],
        ["ice", "擦冰解谜|Break the ice", "结合商店介绍和需求，来回滑动擦开冰层。|Based on the listing and brief: swipe across the ice."],
        ["striker", "三星射门|Three-star striker", "拉动蓝色棋子，避开红队的防守。|Aim the blue disc past the red defenders."]
      ]}
    ]
  },
  {
    id: "remix", title: "试玩衍生｜先玩原版，再试改版|Playable to playable",
    intro: "已有 HTML 是输入。点原版和改版，比较同一个动作在两版里的反馈。|The input is a playable HTML. Try the same gesture in both versions.",
    sections: [
      { label: "原版 HTML → 改版 HTML|Original HTML → revised HTML", items: [
        ["abyss", "深海迷宫|Deep sea maze", "保留箭头迷宫，把白色线稿换成发光的海底遗迹。|The same arrow maze, recast as glowing underwater ruins."],
        ["neon-strike", "霓虹夜场|Neon strike", "保留按键和起跳动作，对照球门边缘的修订。|Compare the goalposts while keeping the jump controls."],
        ["tile-tower", "旋转牌塔|Tile tower", "保留转塔和三张消除，对照开局手势及牌面。|Compare the opening cue and the tiles as you turn."],
        ["alpine-triples", "雪山三消|Alpine triples", "保留三张入槽，比较牌面尺寸和间距。|Compare tile sizes and spacing with the same tray rule."],
        ["flux-sunset", "球场换色|Flux Cup at sunset", "只换光照和配色，拖拽角度和进球规则不变。|Change the palette without changing the shot physics."]
      ]},
      { label: "更多衍生成品|More variations", items: [
        ["snack-hunt", "零食寻宝|Snack hunt", "在零食堆里找到同款，填满顶部的收集格。|Find matching snack packs to fill the slots."],
        ["flick-football", "弹射足球|Flick football", "拖动底线棋子，松手撞球破门。|Pull back the bottom disc and release."],
        ["snow-village", "雪夜小镇|Snow village", "倒计时结束后，点按雪地球场参与争球。|Tap the snowy pitch after the countdown."],
        ["carrom", "指尖桌球|Carrom", "先拖动底部滑杆摆位，再拖动白色击球子。|Position the striker with the slider, then pull it back."],
        ["arctic-kick", "冰原争顶|Arctic kick", "按右下角的跳跃键迎球。|Jump to intercept the ball on ice."],
        ["savanna-kick", "草原对决|Savanna kick", "同一组移动和跳跃操作，换到夕阳球场。|Move and jump against a sunset skyline."]
      ]}
    ]
  },
  {
    id: "product", title: "商品互动｜让卖点变成玩法|Interactive products",
    intro: "前两款取材于 AdMuse Image 的商品图。第三款从文案和矢量插画出发。|Two examples use product photos from AdMuse Image. The soda starts with copy and vector art.",
    sections: [
      { label: "商品图或文案 → 互动广告|Product photo or copy → playable ad", items: [
        ["coffee", "咖啡风味转盘|Coffee wheel", "转动轮盘，看看今天会遇到哪一款咖啡。|Spin the wheel to discover a coffee blend."],
        ["claw", "蘑菇玩偶机|Mushroom claw", "移动抓爪对准喜欢的玩偶，按键抓取。|Line up the claw and grab a plush mushroom."],
        ["zest", "调一罐汽水|Sunburst", "任选三片柑橘，每点一种就添一层颜色。|Pick three citrus slices to layer the drink."]
      ]}
    ]
  }
];
const sources = {
  lantern: "inputs/lantern.mp4", duel: "inputs/duel.mp4",
  coffee: "inputs/coffee.webp", claw: "inputs/forest.webp",
  "alpine-triples": "https://play.google.com/store/apps/details?id=com.gamovation.tileclub",
  ice: "https://play.google.com/store/apps/details?id=com.brain.logic.joygame",
  striker: "https://play.google.com/store/apps/details?id=com.miniclip.soccerstars&hl=en"
};
const originals = {
  abyss: "abyss-original", "neon-strike": "neon-original",
  "tile-tower": "tower-original", "alpine-triples": "alpine-original", "flux-sunset": "flux"
};
const examples = ["flux", "flux-sunset", "gems", "zest", "coffee", "claw"];
