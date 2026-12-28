# Input Adapters & CreativeBrief Schema

All 5 input types can be freely combined in one run and converged into a single `CreativeBrief` JSON saved via `creative.py save-brief`.

## 1. Input Parsing Rules

- **Natural language**: extract theme/festival, categories, form (`2277`/`311`/`711`/`712`), quantity (`1–50`), audience, atmosphere, decorations, copy tone, and palette. Derive missing visual details from the theme instead of over-asking.
- **Product info**: capture `product.name`, `product.brand`, `product.selling_points` (list), `product.price` (only if user supplied it), and `product.cta`.
- **Images (product / style / logo)**:
  - Run `vision_analyze` on user-provided images before `save-brief`.
  - Real product photos → put paths in `product.images` and summarize immutable visual identity (packaging shape, color, material, visible brand text) in `product.visual_identity`.
  - Style reference images → put paths in `style_images` and note style cues in `image_style`.
  - Campaign/brand LOGO → put path in `logo_path` and optional `logo_position`.
- **Document (`.docx`)**:
  - Run `creative.py parse-docx '{"run_id":"...","path":"..."}'`.
  - Read extracted `text`, `tables`, and inspect relevant extracted `images` with `vision_analyze` if they show products or layout examples.
- **Hotspot event (`event_id` / `insight_id`)**:
  - Run `creative.py parse-hotspot '{"run_id":"...","event_id":"..."}'`.
  - If `parse-hotspot` returns `E02` (not borrowable), stop and explain `block_reasons`.
  - Carry verified `anchors` (`fact:*` / `symbol:*`) into `brief.hotspot` so plans cite real facts rather than invented claims.

## 2. CreativeBrief JSON Structure

```json
{
  "output_mode": "ad_deliverable",
  "theme": "圣诞礼盒推广",
  "form": 711,
  "categories": ["食品饮料|休闲零食|巧克力"],
  "quantity": 1,
  "audience": "年轻白领送礼人群",
  "atmosphere": "温暖、喜庆、精致仪式感",
  "image_style": "商业广告摄影质感，暖光微景深",
  "copy_tone": "短句口号，直击送礼场景",
  "decorations": ["松枝", "金色缎带", "雪花光斑"],
  "palette": {
    "main": "#C41E3A",
    "background": "#FFF5E6",
    "accent": "#D4AF37",
    "text": "#243D32",
    "cool": {"#164B43": "墨绿衬底"},
    "warm": {"#C41E3A": "圣诞红主色", "#D4AF37": "金色点缀"},
    "ratio": {"cool": 40, "warm": 60}
  },
  "product": {
    "name": "72%黑巧圣诞礼盒",
    "brand": "用户提供的真实品牌",
    "images": ["/workspace/uploads/choco_box.png"],
    "visual_identity": "墨绿烫金方形礼盒，中央金色丝带蝴蝶结",
    "selling_points": ["72%纯可可脂", "节日限定礼盒装"]
  },
  "style_images": [],
  "logo_path": "",
  "hotspot": {
    "event_id": "",
    "title": "",
    "anchors": []
  }
}
```
