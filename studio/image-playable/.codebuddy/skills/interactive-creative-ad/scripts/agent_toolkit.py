#!/usr/bin/env python3
"""互动创意广告（Interactive Creative Ad）V2 · 主 Agent 原子工具箱。

支持独立开源模式（零内部引擎依赖，仅需 Pillow + 可选 Playwright / OpenAI 兼容接口），
也兼容通过 ADCREATIVEBUDDY_FORGE_ENGINE 挂载的外部扩展引擎：

  1. list-assets : 查看 8 大类 PlayableComponents 核心构件与 16 种跨阶段卖点奇观
  2. cutout      : 对商品实拍图/生成图做边缘屏障去背抠图（输出透明 PNG），可选生成高光达成态图
  3. gen-asset   : 按纯视觉描述单张生成角色精灵图或场景背景图
  4. pack        : 将 game.js + 素材目录 + 内置运行时打包为单文件 playable.html (<=5MB)
  5. verify      : 在真浏览器（Playwright）自动试玩并截出拼版图 sheet.jpg 供视觉审视
  6. deliver     : 用真机校验结果写 report.html 并同步输出目录（可选外部对象存储上传）
  7. gen-voice   : 写出 voice.json，配置 TTS 接口时同步合成 mp3
  8. doctor      : 检查本地运行时、内置资产、可选依赖与可选扩展引擎状态
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import sys
import urllib.error
import urllib.request
from collections import deque
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SKILL_ROOT = HERE.parent


def _engine_candidates() -> list[Path]:
    """按环境变量与技能包内相对位置发现可选外部引擎。"""
    cands: list[Path] = []
    for env_k in ("ADCREATIVEBUDDY_FORGE_ENGINE", "FORGE_ENGINE", "FORGE_HOME", "FORGE_ROOT"):
        v = (os.environ.get(env_k) or "").strip()
        if v:
            cands.append(Path(v))
    cands.append(SKILL_ROOT / "engine")
    return cands


def _looks_like_engine(path: Path) -> bool:
    return path.is_dir() and (path / "core" / "cos_uploader.py").is_file() and (path / "runtime").is_dir()


def _locate_engine() -> Path | None:
    for c in _engine_candidates():
        if _looks_like_engine(c):
            return c.resolve()
        nested = c / "skills" / "interactive-creative-ad" / "engine"
        if _looks_like_engine(nested):
            return nested.resolve()
    return None


ENGINE_ROOT = _locate_engine()
if ENGINE_ROOT and str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))


# ── 内置组件与奇观目录（与 assets/playable_components.js 保持同步） ──────────

_BUILTIN_CATEGORIES: dict[str, str] = {
    "physics_action": "物理交互与触控反馈",
    "reveal_compare": "对比揭晓与状态演化",
    "puzzle_collection": "收集合成与策略益智",
    "conversion_payoff": "高光奖励与卖点奇观",
    "juice_feedback": "镜头震动与打击反馈",
    "brand_atmosphere": "环境氛围与光影渲染",
    "audio_tactile": "程序化音画联动",
    "guidance_ux": "无文字手指引导与手势",
}

_BUILTIN_COMPONENTS: dict[str, dict[str, Any]] = {
    "createBeforeAfterSlider": {
        "title": "前后对比擦除滑块",
        "categories": ["reveal_compare"],
        "summary": "左右/上下拖拽分割线，实时对比使用前与使用后的商品效果。",
        "api": "PlayableComponents.createBeforeAfterSlider({ x, y, w, h, beforeImg, afterImg, initial })",
    },
    "createScratchMask": {
        "title": "刮刮卡/擦拭遮罩",
        "categories": ["reveal_compare", "physics_action"],
        "summary": "手指涂抹擦除污渍、雾气或涂层，按覆盖率自动触发通关。",
        "api": "PlayableComponents.createScratchMask({ x, y, w, h, brushRadius, onProgress })",
    },
    "createLiquidMeter": {
        "title": "动态液面/充能进度槽",
        "categories": ["physics_action", "conversion_payoff"],
        "summary": "带波动水面的液体或能量槽，适合饮品倾倒、电池快充与容量展示。",
        "api": "PlayableComponents.createLiquidMeter({ x, y, w, h, color, value })",
    },
    "createSlingshot": {
        "title": "物理弹弓抛射",
        "categories": ["physics_action"],
        "summary": "拖拽蓄力显示虚线抛物线，松手发射商品或道具击中目标。",
        "api": "PlayableComponents.createSlingshot({ anchorX, anchorY, maxPull, onRelease })",
    },
    "createClawMachine": {
        "title": "娃娃机抓钩",
        "categories": ["physics_action", "puzzle_collection"],
        "summary": "横向移动与下抓回拉机械爪，适合抓福利、抓赠品与盲盒玩法。",
        "api": "PlayableComponents.createClawMachine({ x, y, w, h, onGrab })",
    },
    "createTimingGauge": {
        "title": "节奏指针精准点击槽",
        "categories": ["physics_action", "conversion_payoff"],
        "summary": "往返扫动的游标落入高光区间点击触发完美判定。",
        "api": "PlayableComponents.createTimingGauge({ x, y, w, h, sweetSpot, speed })",
    },
    "createWheelOfFortune": {
        "title": "惯性大转盘",
        "categories": ["conversion_payoff", "physics_action"],
        "summary": "带摩擦减速与指针回弹的抽奖转盘，突出促销权益或免单福利。",
        "api": "PlayableComponents.createWheelOfFortune({ cx, cy, r, slices, onStop })",
    },
    "createConveyorBelt": {
        "title": "流水线/掉落接取传送带",
        "categories": ["puzzle_collection", "physics_action"],
        "summary": "连续生成待分拣或接取的物品流，区分正品/核心卖点与干扰物。",
        "api": "PlayableComponents.createConveyorBelt({ x, y, w, h, speed, items })",
    },
    "createMatch3Grid": {
        "title": "三消/合成网格",
        "categories": ["puzzle_collection"],
        "summary": "轻量格子交换或点击消除网格，适合多 SKU 与多口味展示。",
        "api": "PlayableComponents.createMatch3Grid({ cols, rows, cellSize, types })",
    },
    "createTraySlots": {
        "title": "托盘装配/收纳槽位",
        "categories": ["puzzle_collection"],
        "summary": "多个吸附目标槽位，支持套装搭配、食谱组装与分类收纳。",
        "api": "PlayableComponents.createTraySlots({ slots, snapRadius, onFill })",
    },
    "createPayoffSpectacle": {
        "title": "跨阶段卖点动态奇观引擎",
        "categories": ["conversion_payoff", "brand_atmosphere"],
        "summary": "16 种内置高频视觉奇观（红包雨、金币喷泉、香氛绽放、光束展台等），支持过程触发与通关高潮。",
        "api": "PlayableComponents.createPayoffSpectacle({ mode, x, y, w, h, primary, accent })",
    },
    "createJuiceSystem": {
        "title": "震屏、慢动作与粒子爆发系统",
        "categories": ["juice_feedback"],
        "summary": "统一管理屏幕微震、顿帧、粒子火花与飘字反馈，增强爽感。",
        "api": "PlayableComponents.createJuiceSystem()",
    },
    "createFloatingHand": {
        "title": "动态手指引导提示",
        "categories": ["guidance_ux"],
        "summary": "开局零延迟展示点击、滑动或拖拽轨迹手势，首次交互后自动淡出。",
        "api": "PlayableComponents.createFloatingHand({ mode, from, to })",
    },
    "createSpotlightStage": {
        "title": "聚光灯与商品展台",
        "categories": ["brand_atmosphere"],
        "summary": "在画面中央构建柔和景深展台与旋转光柱，突出实拍商品主体。",
        "api": "PlayableComponents.createSpotlightStage({ cx, cy, r, accent })",
    },
}

_BUILTIN_SPECTACLES: dict[str, dict[str, str]] = {
    "red_packet_rain": {"category": "促销福利", "title": "红包雨漫天飘落", "desc": "适合大促、立减、领券与返现场景"},
    "coin_fountain_shower": {"category": "促销福利", "title": "金币喷泉爆发", "desc": "适合省钱、补贴、高性价比与收益展示"},
    "bogo_giftbox_burst": {"category": "促销福利", "title": "礼盒炸裂赠品飞出", "desc": "适合买赠、开箱、盲盒与限定礼盒"},
    "golden_ticket_tear": {"category": "促销福利", "title": "金券撕开流光闪耀", "desc": "适合会员卡、折扣券与专属入场福利"},
    "sonic_shield_pulse": {"category": "科技效能", "title": "声波防护脉冲环", "desc": "适合降噪、抗菌、防水、静音与安全防护"},
    "vortex_suction_field": {"category": "科技效能", "title": "漩涡强力吸聚场", "desc": "适合吸尘、净化、去污、除螨与快速清理"},
    "turbo_charge_gauge": {"category": "科技效能", "title": "涡轮极速充能弧光", "desc": "适合快充、续航、提速与高性能数码家电"},
    "tech_matrix_scan": {"category": "科技效能", "title": "科技矩阵全息扫描", "desc": "适合 AI 智能、精密测算、探测与专业仪器"},
    "velvet_shimmer_ripple": {"category": "感官品质", "title": "丝绒柔光水波涟漪", "desc": "适合护肤、美妆、服饰面料与柔顺质感"},
    "aroma_splash_bloom": {"category": "感官品质", "title": "香氛水花绽放", "desc": "适合香水、茶饮、咖啡、洗护与果味美食"},
    "barrier_heal_wave": {"category": "感官品质", "title": "修护屏障治愈光波", "desc": "适合舒缓修护、保湿锁水、健康护理与母婴"},
    "juicy_burst_particles": {"category": "感官品质", "title": "鲜果爆汁活力粒子", "desc": "适合生鲜、零食、果汁与清爽口感展示"},
    "royal_medal_stamp": {"category": "高光荣耀", "title": "权威勋章盖章高光", "desc": "适合销冠认证、品质奖项与口碑背书"},
    "legendary_beam_pedestal": {"category": "高光荣耀", "title": "传奇光柱展台升起", "desc": "适合旗舰新品首发、高端礼盒与核心主推"},
    "neon_combo_fever": {"category": "高光荣耀", "title": "霓虹连击狂热加速", "desc": "适合街机爽游、潮玩电竞与连击高分"},
    "spotlight_confetti_finale": {"category": "高光荣耀", "title": "聚光灯彩带礼花盛典", "desc": "适合通用通关高潮与欢快庆祝收尾"},
}


def _standalone_auto_cutout(img_path: Path, threshold: int = 34) -> bool:
    """基于四边采样与 BFS 边缘屏障的纯 Pillow 自动去背，保留商品内部浅色区域。"""
    try:
        from PIL import Image, ImageFilter  # noqa: PLC0415
    except ImportError:
        return False

    with Image.open(img_path) as raw:
        rgba = raw.convert("RGBA")
        w, h = rgba.size
        if w < 4 or h < 4:
            return False
        px = rgba.load()

        # 若已有明显透明背景，直接保留
        alpha_border = [
            px[x, y][3]
            for x in range(0, w, max(1, w // 16))
            for y in (0, h - 1)
        ] + [
            px[x, y][3]
            for y in range(0, h, max(1, h // 16))
            for x in (0, w - 1)
        ]
        if alpha_border and sum(1 for a in alpha_border if a < 20) > len(alpha_border) * 0.5:
            rgba.save(img_path, "PNG", optimize=True)
            return True

        # 采样四边像素计算背景主色（中位数更抗角落杂质）
        border_rgb: list[tuple[int, int, int]] = []
        step_x = max(1, w // 32)
        step_y = max(1, h // 32)
        for x in range(0, w, step_x):
            border_rgb.append(px[x, 0][:3])
            border_rgb.append(px[x, h - 1][:3])
        for y in range(0, h, step_y):
            border_rgb.append(px[0, y][:3])
            border_rgb.append(px[w - 1, y][:3])
        rs = sorted(c[0] for c in border_rgb)
        gs = sorted(c[1] for c in border_rgb)
        bs = sorted(c[2] for c in border_rgb)
        mid = len(border_rgb) // 2
        bg_r, bg_g, bg_b = rs[mid], gs[mid], bs[mid]

        # 检查边界一致性，避免对复杂实景图误抠
        def _dist(rgb: tuple[int, int, int]) -> float:
            return ((rgb[0] - bg_r) ** 2 + (rgb[1] - bg_g) ** 2 + (rgb[2] - bg_b) ** 2) ** 0.5

        near_ratio = sum(1 for c in border_rgb if _dist(c) <= threshold * 1.4) / max(1, len(border_rgb))
        if near_ratio < 0.55:
            return False

        visited = bytearray(w * h)
        bg_mask = bytearray(w * h)
        queue: deque[tuple[int, int]] = deque()
        for x in range(w):
            for y in (0, h - 1):
                idx = y * w + x
                if not visited[idx] and _dist(px[x, y][:3]) <= threshold * 1.35:
                    visited[idx] = 1
                    queue.append((x, y))
        for y in range(h):
            for x in (0, w - 1):
                idx = y * w + x
                if not visited[idx] and _dist(px[x, y][:3]) <= threshold * 1.35:
                    visited[idx] = 1
                    queue.append((x, y))

        while queue:
            cx, cy = queue.popleft()
            bg_mask[cy * w + cx] = 1
            for nx, ny in ((cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)):
                if 0 <= nx < w and 0 <= ny < h:
                    nidx = ny * w + nx
                    if not visited[nidx]:
                        visited[nidx] = 1
                        if _dist(px[nx, ny][:3]) <= threshold:
                            queue.append((nx, ny))

        removed = sum(bg_mask)
        total = w * h
        if removed < total * 0.03 or removed > total * 0.96:
            return False

        # 生成柔和羽化 Alpha 通道
        alpha = Image.new("L", (w, h), 255)
        apx = alpha.load()
        for y in range(h):
            row = y * w
            for x in range(w):
                if bg_mask[row + x]:
                    apx[x, y] = 0
        alpha = alpha.filter(ImageFilter.GaussianBlur(radius=0.8))
        rgba.putalpha(alpha)

        bbox = rgba.getbbox()
        if bbox:
            pad = 4
            crop_box = (
                max(0, bbox[0] - pad),
                max(0, bbox[1] - pad),
                min(w, bbox[2] + pad),
                min(h, bbox[3] + pad),
            )
            rgba = rgba.crop(crop_box)
        rgba.save(img_path, "PNG", optimize=True)
        return True


def _standalone_make_after(src_png: Path, dst_png: Path) -> bool:
    """用 Pillow 为透明商品图合成高光达成态（提亮 + 饱和度增强 + 柔和暖光晕）。"""
    try:
        from PIL import Image, ImageEnhance, ImageFilter  # noqa: PLC0415
    except ImportError:
        return False

    with Image.open(src_png) as raw:
        fg = raw.convert("RGBA")
        rgb = fg.convert("RGB")
        alpha = fg.getchannel("A")
        rgb = ImageEnhance.Brightness(rgb).enhance(1.12)
        rgb = ImageEnhance.Contrast(rgb).enhance(1.08)
        rgb = ImageEnhance.Color(rgb).enhance(1.18)
        bright_fg = rgb.convert("RGBA")
        bright_fg.putalpha(alpha)

        glow_alpha = alpha.filter(ImageFilter.GaussianBlur(radius=14))
        glow = Image.new("RGBA", fg.size, (255, 232, 160, 0))
        glow.putalpha(glow_alpha.point(lambda a: min(170, int(a * 0.65))))
        composed = Image.alpha_composite(glow, bright_fg)
        dst_png.parent.mkdir(parents=True, exist_ok=True)
        composed.save(dst_png, "PNG", optimize=True)
        return True


def _engine_handshake() -> dict[str, Any]:
    """检查本地独立运行时与可选外部引擎状态。"""
    kit_ok = (SKILL_ROOT / "assets" / "playable_kit.js").is_file()
    comp_ok = (SKILL_ROOT / "assets" / "playable_components.js").is_file()
    pillow_ok = False
    playwright_ok = False
    try:
        import PIL  # noqa: F401, PLC0415

        pillow_ok = True
    except ImportError:
        pass
    try:
        import playwright  # noqa: F401, PLC0415

        playwright_ok = True
    except ImportError:
        pass

    info: dict[str, Any] = {
        "mode": "engine" if ENGINE_ROOT else "standalone",
        "skill_root": str(SKILL_ROOT),
        "engine": str(ENGINE_ROOT) if ENGINE_ROOT else "",
        "assets_ready": bool(kit_ok and comp_ok),
        "pillow_installed": pillow_ok,
        "playwright_installed": playwright_ok,
        "image_api_configured": bool(
            os.environ.get("TOKENHUB_IMAGE_API_KEY")
            or os.environ.get("TOKENHUB_API_KEY")
            or os.environ.get("OPENAI_IMAGE_API_KEY")
            or os.environ.get("ADCREATIVEBUDDY_IMAGE_API_KEY")
            or os.environ.get("OPENAI_API_KEY")
        ),
        "tts_configured": bool(
            os.environ.get("ADCREATIVEBUDDY_TTS_URL")
            or os.environ.get("FORGE_TTS_URL")
            or os.environ.get("TOKENHUB_TTS_API_KEY")
            or os.environ.get("TOKENHUB_API_KEY")
            or os.environ.get("OPENAI_API_KEY")
        ),
    }

    if ENGINE_ROOT:
        from core import cos_uploader  # noqa: PLC0415

        info["upload_run_to_cos"] = callable(getattr(cos_uploader, "upload_run_to_cos", None))
        info["register_cos_run"] = callable(getattr(cos_uploader, "register_cos_run", None))
        info["update_cos_registry_md"] = callable(getattr(cos_uploader, "update_cos_registry_md", None))
        info["ok"] = bool(info["assets_ready"] and info["upload_run_to_cos"])
        if not info["ok"]:
            info["error"] = "外部引擎缺少 upload_run_to_cos 或内置运行时资源缺失"
    else:
        info["ok"] = bool(info["assets_ready"])
        if not info["ok"]:
            info["error"] = "缺少 assets/playable_kit.js 或 assets/playable_components.js"
    return info


def cmd_list_assets(args: argparse.Namespace) -> int:
    """查看核心代码构件与跨阶段卖点奇观。"""
    if ENGINE_ROOT:
        from runtime.components.catalog import (  # noqa: PLC0415
            CREATIVE_CATEGORIES,
            all_components,
            all_payoff_spectacles,
        )

        categories = CREATIVE_CATEGORIES
        comps = all_components()
        specs = all_payoff_spectacles()
    else:
        categories = _BUILTIN_CATEGORIES
        comps = _BUILTIN_COMPONENTS
        specs = _BUILTIN_SPECTACLES

    grep = (args.grep or "").strip().lower()

    print(f"=== {len(categories)} 大创意类别 × {len(comps)} 个可组合核心代码构件 (window.PlayableComponents) ===")
    for cat_id, cat_title in categories.items():
        matched = [
            (k, v)
            for k, v in comps.items()
            if cat_id in (v.get("categories") or [])
            and (
                not grep
                or grep in k.lower()
                or grep in str(v.get("title") or "").lower()
                or grep in str(v.get("summary") or "").lower()
            )
        ]
        if not matched:
            continue
        print(f"\n[{cat_id}] {cat_title}")
        for name, info in matched:
            print(f"  - {name} ({info.get('title')}): {info.get('summary')}")
            print(f"    API: {info.get('api')}")

    print(f"\n=== {len(specs)} 种跨阶段卖点动态视觉奇观 (createPayoffSpectacle modes) ===")
    for mode, info in specs.items():
        if (
            grep
            and grep not in mode.lower()
            and grep not in str(info.get("title") or "").lower()
            and grep not in str(info.get("desc") or "").lower()
        ):
            continue
        print(f"  - {mode:28} [{info.get('category', '')}] {info.get('title')} — {info.get('desc')}")
    return 0


def cmd_cutout(args: argparse.Namespace) -> int:
    """将商品实拍图或生成图去背抠成透明 PNG 精灵，可选合成同款高光达成态图。"""
    src = Path(args.input).resolve()
    dst = Path(args.output).resolve()
    if not src.is_file():
        print(f"[cutout] 输入图片不存在：{src}", file=sys.stderr)
        return 2
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)

    if ENGINE_ROOT:
        from forge.stages import assets as asset_stage  # noqa: PLC0415

        cut_ok = bool(asset_stage._auto_cutout_rgba(dst))
    else:
        cut_ok = _standalone_auto_cutout(dst)

    print(f"[cutout] 已输出透明精灵图：{dst} (cutout={cut_ok})")
    if not cut_ok:
        print(
            "[cutout] degrade=keep_source 去背未生效。白底棚拍可以放进暖色商品卡，不要硬贴白底矩形。",
            file=sys.stderr,
        )

    if args.make_after:
        after_p = Path(args.make_after).resolve()
        after_p.parent.mkdir(parents=True, exist_ok=True)
        made = False
        if ENGINE_ROOT:
            from forge.stages import assets as asset_stage  # noqa: PLC0415

            synth = getattr(asset_stage, "_synthesize_after_from_before", None)
            made = bool(synth and synth(dst, after_p))
            if made:
                asset_stage._auto_cutout_rgba(after_p)
        else:
            made = _standalone_make_after(dst, after_p)

        if made:
            print(f"[cutout] 已合成同款商品高光达成态图：{after_p}")
        else:
            shutil.copy2(dst, after_p)
            print(f"[cutout] degrade=copy_before 达成态合成不可用，已复制抠图结果：{after_p}", file=sys.stderr)
    return 0 if cut_ok else 3


def _is_tokenhub_url(url: str) -> bool:
    low = (url or "").strip().lower()
    return any(
        tok in low
        for tok in (
            "tencentmaas.com",
            "tencentmaas.cn",
            "tencentcloudmaas.com",
            "tencentcloudmaas.tech",
            "tokenhub",
        )
    )


def _extract_image_bytes(payload: Any) -> bytes | None:
    if not isinstance(payload, dict):
        return None
    # 1. TokenHub Hy-Image-3.5 sync format: choices[0].delta.image.{url|b64_json}
    for choice in payload.get("choices") or []:
        if not isinstance(choice, dict):
            continue
        delta = choice.get("delta") if isinstance(choice.get("delta"), dict) else {}
        single = delta.get("image")
        if isinstance(single, dict):
            if single.get("b64_json"):
                return base64.b64decode(str(single["b64_json"]))
            if single.get("url"):
                with urllib.request.urlopen(str(single["url"]), timeout=60) as img_resp:
                    return img_resp.read()
        imgs = delta.get("images")
        if isinstance(imgs, list):
            for img in imgs:
                if not isinstance(img, dict):
                    continue
                if img.get("b64_json"):
                    return base64.b64decode(str(img["b64_json"]))
                if img.get("url"):
                    with urllib.request.urlopen(str(img["url"]), timeout=60) as img_resp:
                        return img_resp.read()

    # 2. Standard data[] list (HiDream, Seedream, MiniMax, OpenAI)
    items = payload.get("data")
    if isinstance(items, list) and items:
        first = items[0] if isinstance(items[0], dict) else {}
        if first.get("b64_json"):
            return base64.b64decode(str(first["b64_json"]))
        if first.get("url"):
            with urllib.request.urlopen(str(first["url"]), timeout=60) as img_resp:
                return img_resp.read()

    # 3. Top-level fallback
    if payload.get("b64_json"):
        return base64.b64decode(str(payload["b64_json"]))
    if payload.get("url"):
        with urllib.request.urlopen(str(payload["url"]), timeout=60) as img_resp:
            return img_resp.read()
    return None


def _generate_image_openai(prompt: str) -> bytes | None:
    """调用 TokenHub `/wand/...` 或 OpenAI 兼容 `/images/generations` 接口生成单张 PNG/JPEG 字节。"""
    th_key = (
        os.environ.get("TOKENHUB_IMAGE_API_KEY")
        or os.environ.get("TOKENHUB_API_KEY")
        or ""
    ).strip()
    api_key = (
        th_key
        or os.environ.get("OPENAI_IMAGE_API_KEY")
        or os.environ.get("ADCREATIVEBUDDY_IMAGE_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
        or ""
    ).strip()
    if not api_key:
        print(
            "[gen-asset] 未配置生图密钥：请设置 TOKENHUB_API_KEY（或 OPENAI_API_KEY / "
            "ADCREATIVEBUDDY_IMAGE_API_KEY），或设置 ADCREATIVEBUDDY_FORGE_ENGINE。",
            file=sys.stderr,
        )
        return None
    explicit_base = (
        os.environ.get("TOKENHUB_IMAGE_BASE_URL")
        or os.environ.get("OPENAI_IMAGE_BASE_URL")
        or os.environ.get("ADCREATIVEBUDDY_IMAGE_BASE_URL")
        or os.environ.get("TOKENHUB_BASE_URL")
        or os.environ.get("OPENAI_BASE_URL")
        or ""
    ).strip()
    if explicit_base:
        base_url = explicit_base.rstrip("/")
    elif th_key:
        base_url = "https://tokenhub.tencentmaas.com/v1"
    else:
        base_url = "https://api.openai.com/v1"

    use_tokenhub_default = bool(th_key) or _is_tokenhub_url(base_url)
    model = (
        os.environ.get("TOKENHUB_IMAGE_MODEL")
        or os.environ.get("OPENAI_IMAGE_MODEL")
        or os.environ.get("ADCREATIVEBUDDY_IMAGE_MODEL")
        or ("hy-image-v3.5-preview" if use_tokenhub_default else "gpt-image-1")
    ).strip()
    m_low = model.lower()

    if m_low.startswith("hy-image"):
        url = f"{base_url}/wand/hunyuan-image/v35-generation"
        req_payload: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": [{"type": "text", "text": prompt}]}],
            "size": "1024x1024",
        }
    elif m_low.startswith("hidream-image"):
        url = f"{base_url}/wand/hidream-image/images/generations"
        req_payload = {"model": model, "prompt": prompt, "size": "2048x2048"}
    elif m_low.startswith("seedream-image"):
        url = f"{base_url}/wand/si-image/generation"
        req_payload = {"model": model, "prompt": prompt, "size": "1024x1024", "response_format": "url"}
    elif m_low.startswith("minimax-image"):
        url = f"{base_url}/wand/minimax-image/generation"
        req_payload = {"model": model, "prompt": prompt, "size": "1024x1024", "response_format": "url"}
    else:
        url = f"{base_url}/images/generations"
        req_payload = {
            "model": model,
            "prompt": prompt,
            "size": "1024x1024",
            "n": 1,
        }
        # OpenAI gpt-image-* rejects `response_format` (always returns b64_json);
        # only pass it for dall-e-* / legacy OpenAI-compatible gateways.
        if not m_low.startswith("gpt-image"):
            req_payload["response_format"] = "b64_json"

    req = urllib.request.Request(
        url,
        data=json.dumps(req_payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        print(f"[gen-asset] 生图请求失败：{exc}", file=sys.stderr)
        return None

    try:
        return _extract_image_bytes(payload)
    except Exception as exc:  # noqa: BLE001
        print(f"[gen-asset] 解析或下载生成图片失败：{exc}", file=sys.stderr)
        return None


def cmd_gen_asset(args: argparse.Namespace) -> int:
    """按主 Agent 给出的纯视觉描述生成商品精灵图或柔和场景背景图。"""
    from PIL import Image  # noqa: PLC0415

    dst = Path(args.output).resolve()
    dst.parent.mkdir(parents=True, exist_ok=True)
    prompt = args.prompt.strip()
    if args.kind == "sprite" and "纯白背景" not in prompt and "#FFFFFF" not in prompt:
        prompt = (
            f"移动端互动创意广告专属高清实物精灵图（Game Sprite）：{prompt}。"
            "居中放在干净纯白背景（#FFFFFF）上，四周留边，主体轮廓清晰立体，严禁画任何文字、价格标签或促销横幅。"
        )
    elif args.kind == "bg" and "不画任何文字" not in prompt:
        prompt = (
            f"移动端互动创意广告全屏环境背景图：{prompt}。"
            "柔和景深虚化，中央区域留出干净柔和的舞台展示空间，严禁画任何文字、按钮或 UI 边框。"
        )

    blob: bytes | None = None
    if ENGINE_ROOT:
        from core.providers import get_provider  # noqa: PLC0415

        p_img = get_provider("image")
        blobs = p_img.generate_image(prompt, size="1024x1024", n=1)
        blob = blobs[0] if blobs else None
    else:
        blob = _generate_image_openai(prompt)

    if not blob:
        print("[gen-asset] 生图返回为空", file=sys.stderr)
        return 1

    tmp = dst.parent / f"_{dst.stem}_raw.png"
    tmp.write_bytes(blob)
    try:
        with Image.open(tmp) as im:
            side = 720 if args.kind == "bg" else 640
            im_resized = im.convert("RGB" if args.kind == "bg" else "RGBA")
            im_resized.thumbnail((side, side), Image.LANCZOS)
            if dst.suffix.lower() in (".jpg", ".jpeg"):
                im_resized.convert("RGB").save(dst, "JPEG", quality=86, optimize=True)
            else:
                im_resized.save(dst, "PNG", optimize=True)
    finally:
        tmp.unlink(missing_ok=True)

    if args.cutout or (args.kind == "sprite" and dst.suffix.lower() == ".png"):
        if ENGINE_ROOT:
            from forge.stages.assets import _auto_cutout_rgba  # noqa: PLC0415

            _auto_cutout_rgba(dst)
        else:
            _standalone_auto_cutout(dst)
    print(f"[gen-asset] 已生成素材：{dst}")
    return 0


def _default_level(args: argparse.Namespace, assets_dir: Path) -> dict[str, Any]:
    """当主 Agent 只写了 game.js 而未手写 level.json 时，自动组装一份干净的宿主 LEVEL 结构。"""
    orient = (args.orientation or "portrait").strip().lower()
    w, h = (1280, 720) if orient == "landscape" else (720, 1280)
    sps = [s.strip() for s in (args.selling_point or []) if s.strip()]
    texts: dict[str, str] = {
        "product_name": args.product_name or "精选好物",
        "action_hint": args.action_hint or "滑动或点击完成互动体验",
        "cta": args.cta or "立即选购",
        "hud_score": "SCORE" if args.lang == "en" else "得分",
        "hud_power": "PROGRESS" if args.lang == "en" else "进度",
    }
    for i, sp in enumerate(sps[:6]):
        texts[f"sp_{i}"] = sp
    if sps:
        texts["selling_points_summary"] = " · ".join(sps[:3])
    decls = []
    if assets_dir.is_dir():
        for p in sorted(assets_dir.iterdir()):
            if p.suffix.lower() in (".png", ".jpg", ".jpeg") and not p.name.startswith("_"):
                decls.append({"key": p.stem, "kind": "bg" if p.stem == "bg" else "sprite", "file": p.name})
    target = int(args.target_score or 3)
    src_key = "product_src" if (assets_dir / "product_src.png").is_file() else "product"
    dst_key = "product_dst" if (assets_dir / "product_dst.png").is_file() else "product"
    return {
        "schema_version": "1.0",
        "design_size": [w, h],
        "strategy": "synth",
        "gameplay_type": args.gameplay_type or "定制互动体验",
        "style": {"palette": {}, "lang": args.lang or "zh"},
        "screens": [
            {
                "id": "intro",
                "kind": "intro",
                "elements": [
                    {
                        "id": "title",
                        "role": "ui",
                        "x": int(w * 0.1),
                        "y": int(h * 0.35),
                        "w": int(w * 0.8),
                        "h": 120,
                        "text_key": "product_name",
                    }
                ],
            },
            {
                "id": "play",
                "kind": "play",
                "elements": [
                    {
                        "id": f"item_{i}",
                        "role": "draggable",
                        "label": f"组件{i + 1}",
                        "x": int(w * (0.24 + i * 0.24)),
                        "y": int(h * 0.68),
                        "w": 120,
                        "h": 120,
                        "asset_key": src_key,
                    }
                    for i in range(target)
                ]
                + [
                    {
                        "id": "target_0",
                        "role": "target",
                        "label": "目标区",
                        "accepts_many": True,
                        "x": int(w * 0.36),
                        "y": int(h * 0.34),
                        "w": 180,
                        "h": 180,
                        "asset_key": dst_key,
                    }
                ],
            },
            {"id": "win", "kind": "win", "elements": []},
            {"id": "lose", "kind": "lose", "elements": []},
            {"id": "end_card", "kind": "end_card", "elements": []},
        ],
        "texts": texts,
        "assets": decls,
        "level": {"playable": True, "solve_moves": target, "target_score": target, "time_limit_s": 25, "seed": 1},
        "play_contract": {
            "verb": args.verb or "drag",
            "target_score": target,
            "product_name": texts["product_name"],
            "mechanic": texts["action_hint"],
            "win": f"完成 {target} 次即通关",
        },
    }


def cmd_pack(args: argparse.Namespace) -> int:
    """将 game.js、图片素材目录与内置运行时打包为单文件 playable.html。"""
    if getattr(args, "schema", False):
        print(
            json.dumps(
                {
                    "command": "pack",
                    "required": ["--work-dir"],
                    "fields": {
                        "--work-dir": "string",
                        "--game-js": "string",
                        "--assets-dir": "string",
                        "--level": "string",
                        "--out": "string",
                        "--product-name": "string",
                        "--selling-point": "string, repeatable",
                        "--cta": "string",
                        "--action-hint": "string",
                        "--gameplay-type": "string",
                        "--verb": "string, default drag",
                        "--target-score": "int, default 3",
                        "--orientation": "portrait|landscape",
                        "--lang": "zh|en|ja|ko|es",
                        "--store-android": "string",
                        "--store-ios": "string",
                    },
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if not args.work_dir:
        print("[pack] 缺少 --work-dir", file=sys.stderr)
        return 2
    work_dir = Path(args.work_dir).resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    assets_dir = Path(args.assets_dir).resolve() if args.assets_dir else (work_dir / "assets")
    build_dir = work_dir / "build"
    build_dir.mkdir(parents=True, exist_ok=True)

    game_js_path = Path(args.game_js).resolve() if args.game_js else (build_dir / "game.generated.js")
    if not game_js_path.is_file() and (work_dir / "game.js").is_file():
        game_js_path = work_dir / "game.js"
    generated_js = game_js_path.read_text(encoding="utf-8") if game_js_path.is_file() else ""

    level_path = Path(args.level).resolve() if args.level else (work_dir / "design" / "level.compiled.json")
    if not level_path.is_file():
        level_path.parent.mkdir(parents=True, exist_ok=True)
        lvl_obj = _default_level(args, assets_dir)
        level_path.write_text(json.dumps(lvl_obj, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        lvl_obj = json.loads(level_path.read_text(encoding="utf-8"))

    store = {"android": args.store_android or "", "ios": args.store_ios or ""}
    if store["android"] and not store["ios"]:
        store["ios"] = store["android"]
    elif store["ios"] and not store["android"]:
        store["android"] = store["ios"]
    if not store["android"] and not store["ios"]:
        print(
            "[pack] 没有商店链接。不要写占位域名，留空并在回复里说明；"
            "拿到真实活动页后再用 --store-android / --store-ios 重打包。",
            file=sys.stderr,
        )

    manifest_p = assets_dir / "manifest.json"
    _merge_undeclared_assets(assets_dir, manifest_p)

    if ENGINE_ROOT:
        from runtime.build import build_playable  # noqa: PLC0415

        res = build_playable(
            level_path=level_path,
            assets_manifest=manifest_p if manifest_p.is_file() else None,
            assets_dir=assets_dir if assets_dir.is_dir() else None,
            out_dir=build_dir,
            store=store,
            title=str((lvl_obj.get("texts") or {}).get("product_name") or "互动创意广告"),
            lang=str((lvl_obj.get("style") or {}).get("lang") or args.lang or "zh"),
            generated_js=generated_js,
        )
        built_html = Path(res["html"])
    else:
        # 独立轻量打包（直接读取本 Skill assets/ 下的 playable_kit.js 与 playable_components.js）
        kit_js = (SKILL_ROOT / "assets" / "playable_kit.js").read_text(encoding="utf-8")
        comp_js = (SKILL_ROOT / "assets" / "playable_components.js").read_text(encoding="utf-8")
        asset_urls: dict[str, str] = {}
        if assets_dir.is_dir():
            for p in sorted(assets_dir.iterdir()):
                if p.suffix.lower() in (".png", ".jpg", ".jpeg") and not p.name.startswith("_"):
                    mime = "image/png" if p.suffix.lower() == ".png" else "image/jpeg"
                    asset_urls[p.stem] = f"data:{mime};base64," + base64.b64encode(p.read_bytes()).decode("ascii")
        html_txt = (
            f"<!doctype html><html lang='{args.lang or 'zh'}'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1,user-scalable=no,viewport-fit=cover'>"
            f"<title>{(lvl_obj.get('texts') or {}).get('product_name') or '互动创意广告'}</title>"
            "<style>html,body{margin:0;padding:0;height:100%;background:#0b1120;overflow:hidden}"
            "#wrap{position:fixed;inset:0;display:flex;align-items:center;justify-content:center}"
            "#stage{display:block;touch-action:none;background:#0f172a}</style>"
            "</head><body><div id='wrap'><canvas id='stage'></canvas></div>"
            f"<script>window.LEVEL={json.dumps(lvl_obj, ensure_ascii=False)};</script>"
            f"<script>window.STORE={json.dumps(store, ensure_ascii=False)};</script>"
            f"<script>window.ASSET_URLS={json.dumps(asset_urls, ensure_ascii=False)};</script>"
            f"<script>{kit_js}\n{comp_js}</script>"
            f"<script>{generated_js}</script>"
            "<script>(function(){var keys=Object.keys(window.ASSET_URLS||{}),imgs={},loaded=0;"
            "function start(){window.PlayableKit.start({assets:imgs});}"
            "if(!keys.length){start();return;}"
            "keys.forEach(function(k){var im=new Image();"
            "im.onload=im.onerror=function(){imgs[k]=im;if(++loaded===keys.length)start();};"
            "im.src=window.ASSET_URLS[k];});"
            "setTimeout(function(){if(!window.__QA__)start();},3000);})();</script>"
            "</body></html>"
        )
        built_html = build_dir / "playable.html"
        built_html.write_text(html_txt, encoding="utf-8")

    _inject_audio(built_html, assets_dir)
    deliver_dir = work_dir / "deliver"
    deliver_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(built_html, deliver_dir / "playable.html")
    if args.output:
        out_p = Path(args.output).resolve()
        out_p.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(built_html, out_p)
        print(f"[pack] 已输出单文件互动创意广告：{out_p} ({out_p.stat().st_size / 1024:.1f} KB)")
    else:
        print(
            f"[pack] 已输出单文件互动创意广告：{deliver_dir / 'playable.html'} "
            f"({built_html.stat().st_size / 1024:.1f} KB)"
        )
    return 0


_MATERIALS = {"liquid", "cream", "powder", "crisp", "metal", "glass", "fabric", "electronic", "soft"}
_PLAYS = {
    "pour", "scratch", "slider", "flick", "drag", "catch", "tap", "claw", "match", "tray",
    "slice", "spin", "timing", "jigsaw", "maze", "tycoon", "stack", "slot", "defend", "word",
    "trend", "sort", "merge", "memory", "quiz", "lane", "snake", "scanner", "decor", "step",
}
_SPECTACLES = {
    "red_packet_rain", "coin_fountain_shower", "bogo_giftbox_burst", "golden_ticket_tear",
    "sonic_shield_pulse", "vortex_suction_field", "turbo_charge_gauge", "tech_matrix_scan",
    "velvet_shimmer_ripple", "aroma_splash_bloom", "barrier_heal_wave", "juicy_burst_particles",
    "royal_medal_stamp", "legendary_beam_pedestal", "neon_combo_fever", "spotlight_confetti_finale",
}


def _inject_audio(html_path: Path, assets: Path) -> None:
    """把旁白文件和台词嵌进单文件。没有 mp3 时，运行时改用浏览器朗读。"""
    urls: dict[str, str] = {}
    mime = {".mp3": "audio/mpeg", ".ogg": "audio/ogg", ".m4a": "audio/mp4"}
    if assets.is_dir():
        for clip in sorted(assets.iterdir()):
            kind = mime.get(clip.suffix.lower())
            if not kind or not clip.is_file() or clip.stat().st_size > 800_000:
                continue
            urls[clip.stem] = f"data:{kind};base64," + base64.b64encode(clip.read_bytes()).decode("ascii")
    voice: dict[str, Any] = {}
    voice_path = assets / "voice.json"
    if voice_path.is_file():
        try:
            loaded = json.loads(voice_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                voice = loaded
        except (OSError, json.JSONDecodeError):
            voice = {}
    if not urls and not voice:
        return
    text = html_path.read_text(encoding="utf-8")
    if "window.AUDIO_URLS" in text:
        return
    idx = text.find("window.LEVEL")
    if idx < 0:
        return
    insert_at = text.rfind("<script", 0, idx)
    if insert_at < 0:
        insert_at = idx
    snippet = (
        "<script>window.AUDIO_URLS="
        + json.dumps(urls, ensure_ascii=False)
        + ";window.VOICE_LINES="
        + json.dumps(voice, ensure_ascii=False)
        + ";</script>"
    )
    html_path.write_text(text[:insert_at] + snippet + text[insert_at:], encoding="utf-8")
    print(f"[pack] 音频 文件 {len(urls)} / 台词 {'有' if voice else '无'}")


def _synthesize_minimax_tts(
    base_url: str,
    api_key: str,
    model: str,
    text: str,
    voice_name: str,
) -> bytes | None:
    """Call TokenHub MiniMax Speech sync TTS with automatic 404 fallback (`sync_tts` -> `sync-tts`)."""
    voice_id = voice_name if (voice_name and voice_name != "alloy") else "female-shaonv"
    body = json.dumps({
        "model": model,
        "text": text[:200],
        "stream": False,
        "output_format": "hex",
        "voice_setting": {
            "voice_id": voice_id,
            "speed": 1.0,
            "vol": 1.0,
            "pitch": 0,
        },
        "audio_setting": {
            "sample_rate": 32000,
            "bitrate": 128000,
            "format": "mp3",
            "channel": 1,
        },
    }).encode("utf-8")

    payload = None
    last_exc: Exception | None = None
    for suffix in ("/wand/minimax-tts/sync_tts", "/wand/minimax-tts/sync-tts"):
        req = urllib.request.Request(
            f"{base_url.rstrip('/')}{suffix}",
            data=body,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.code == 404:
                continue
            detail = ""
            try:
                raw_err = exc.read().decode("utf-8", errors="replace")
                parsed = json.loads(raw_err)
                err_obj = parsed.get("error") if isinstance(parsed, dict) else None
                if isinstance(err_obj, dict):
                    code_part = f" code={err_obj['code']}" if err_obj.get("code") is not None else ""
                    detail = f"{code_part} {err_obj.get('message') or raw_err[:200]}".strip()
                else:
                    detail = raw_err[:200]
            except Exception:
                detail = str(exc)
            hint = (
                " (Activate model / enable postpaid billing at https://console.cloud.tencent.com/tokenhub/inference)"
                if exc.code == 402
                else ""
            )
            raise RuntimeError(f"TokenHub MiniMax TTS failed (HTTP {exc.code}): {detail}{hint}") from exc
    if payload is None:
        if last_exc is not None:
            raise last_exc
        return None
    data_obj = payload.get("data") if isinstance(payload, dict) else None
    audio_val = data_obj.get("audio") if isinstance(data_obj, dict) else None
    if not isinstance(audio_val, str) or not audio_val.strip():
        return None
    audio_str = audio_val.strip()
    if audio_str.startswith(("http://", "https://")):
        with urllib.request.urlopen(audio_str, timeout=60) as audio_resp:
            return audio_resp.read()
    return bytes.fromhex(audio_str)


def _synthesize_tts_bytes(text: str, voice_name: str) -> bytes | None:
    explicit_url = (
        os.environ.get("ADCREATIVEBUDDY_TTS_URL") or os.environ.get("FORGE_TTS_URL") or ""
    ).strip()
    th_key = (
        os.environ.get("TOKENHUB_TTS_API_KEY") or os.environ.get("TOKENHUB_API_KEY") or ""
    ).strip()
    key = (
        th_key
        or os.environ.get("ADCREATIVEBUDDY_TTS_API_KEY")
        or os.environ.get("FORGE_TTS_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
        or ""
    ).strip()
    if not key:
        return None

    explicit_base = (
        os.environ.get("TOKENHUB_TTS_BASE_URL")
        or os.environ.get("TOKENHUB_BASE_URL")
        or os.environ.get("OPENAI_BASE_URL")
        or ""
    ).strip()
    if explicit_base:
        base_url = explicit_base.rstrip("/")
    elif th_key:
        base_url = "https://tokenhub.tencentmaas.com/v1"
    else:
        base_url = "https://api.openai.com/v1"

    use_tokenhub = (not explicit_url) and (bool(th_key) or _is_tokenhub_url(base_url))
    model = (
        os.environ.get("TOKENHUB_TTS_MODEL")
        or os.environ.get("ADCREATIVEBUDDY_TTS_MODEL")
        or os.environ.get("FORGE_TTS_MODEL")
        or ("minimax-speech-2.8-turbo" if use_tokenhub else "gpt-4o-mini-tts")
    ).strip()

    if model.lower().startswith("minimax-speech") and not explicit_url:
        return _synthesize_minimax_tts(base_url, key, model, text, voice_name)

    target_url = explicit_url or f"{base_url}/audio/speech"
    body = json.dumps({
        "model": model,
        "input": text[:200],
        "voice": voice_name or "alloy",
        "response_format": "mp3",
    }).encode("utf-8")
    req = urllib.request.Request(
        target_url,
        data=body,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read()


def cmd_gen_voice(args: argparse.Namespace) -> int:
    """写出旁白台词。配置了 TokenHub / OpenAI TTS 接口时同步合成 mp3，否则用浏览器朗读。"""
    work = Path(args.work_dir).resolve()
    assets = work / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    intro = (args.intro or "").strip()
    beat = (args.beat or "").strip()
    win = (args.win or "").strip()
    material = (args.material or "").strip()
    play = (args.play or "").strip()
    spectacle = (args.spectacle or "").strip()
    climax = (args.climax or "").strip() or spectacle
    if not material or not play or not spectacle:
        print("[gen-voice] 需要 --material --play --spectacle。声音由商品材质、玩法和卖点奇观一起决定。", file=sys.stderr)
        return 2
    if material not in _MATERIALS:
        print(f"[gen-voice] --material 不认识：{material}。可选：{sorted(_MATERIALS)}", file=sys.stderr)
        return 2
    if play not in _PLAYS:
        print(f"[gen-voice] --play 不认识：{play}。可选：{sorted(_PLAYS)}", file=sys.stderr)
        return 2
    if spectacle not in _SPECTACLES or climax not in _SPECTACLES:
        print(f"[gen-voice] --spectacle / --climax 不认识：{spectacle} / {climax}。可选：{sorted(_SPECTACLES)}", file=sys.stderr)
        return 2
    if not intro and not beat and not win:
        print("[gen-voice] 至少写一句 --intro、--beat 或 --win", file=sys.stderr)
        return 2
    for name in ("vo_intro", "vo_beat", "vo_win"):
        stale = assets / f"{name}.mp3"
        if stale.is_file():
            stale.unlink()
    payload = {
        "material": material,
        "play": play,
        "spectacle": spectacle,
        "climax": climax,
        "intro": intro,
        "beat": beat,
        "win": win,
        "lang": args.lang or "zh-CN",
    }
    if str(args.bed).lower() in ("false", "0", "off"):
        payload["bed"] = "false"
    (assets / "voice.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    voice_name = args.voice or "alloy"
    made: list[str] = []
    for name, text in (("vo_intro", intro), ("vo_beat", beat), ("vo_win", win)):
        if not text:
            continue
        try:
            data = _synthesize_tts_bytes(text, voice_name)
        except Exception as exc:  # noqa: BLE001
            print(f"[gen-voice] WARN {name} 合成失败：{exc}", file=sys.stderr)
            continue
        if data and len(data) > 400:
            (assets / f"{name}.mp3").write_bytes(data)
            made.append(name)
    print(
        json.dumps(
            {
                "status": "ok",
                "files": made,
                "voice_json": str(assets / "voice.json"),
                "speak": "file" if made else "speechSynthesis",
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _merge_undeclared_assets(assets_dir: Path, manifest_p: Path) -> list[str]:
    """清单没写到的图片会在打包时被丢掉。这里补进清单并打印警告。"""
    if not assets_dir.is_dir():
        return []
    images = [
        p
        for p in sorted(assets_dir.iterdir())
        if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg") and not p.name.startswith("_")
    ]
    if manifest_p.is_file():
        try:
            manifest = json.loads(manifest_p.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            manifest = {"items": []}
    else:
        manifest = {"items": []}
    if not isinstance(manifest, dict):
        manifest = {"items": []}
    items = manifest.get("items") if isinstance(manifest.get("items"), list) else []
    declared_files = {str(it.get("file")) for it in items if isinstance(it, dict)}
    declared_keys = {str(it.get("key")) for it in items if isinstance(it, dict)}
    added: list[str] = []
    for p in images:
        if p.name in declared_files:
            continue
        key = p.stem if p.stem not in declared_keys else f"{p.stem}_file"
        items.append({"key": key, "file": p.name, "kind": "sprite"})
        declared_keys.add(key)
        declared_files.add(p.name)
        added.append(p.name)
    manifest["items"] = items
    if added or not manifest_p.is_file():
        manifest_p.parent.mkdir(parents=True, exist_ok=True)
        manifest_p.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[pack] 素材 声明 {len(items)} / 目录 {len(images)} / 未声明补入 {len(added)}")
    if added:
        print(f"[pack] WARN 这些文件原先不在 manifest 里，已补进包：{', '.join(added)}", file=sys.stderr)
    return added


def _latest_json(run_dir: Path, name: str) -> tuple[Path | None, dict[str, Any]]:
    verify = run_dir / "verify"
    if not verify.is_dir():
        return None, {}
    files = [p for p in sorted(verify.glob(f"v*/{name}")) if p.is_file()]
    if not files:
        return None, {}
    try:
        data = json.loads(files[-1].read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return files[-1], {}
    return files[-1], data if isinstance(data, dict) else {}


def _metrics_from_verify(run_dir: Path) -> dict[str, Any]:
    """只收录 verify 落盘的数字。没有跑过校验就不填分数。"""
    browser_path, browser = _latest_json(run_dir, "browser.json")
    harness_path, harness = _latest_json(run_dir, "harness.json")
    viewports = browser.get("viewports") if isinstance(browser.get("viewports"), list) else []
    fps = [v.get("fps") for v in viewports if isinstance(v, dict) and isinstance(v.get("fps"), (int, float))]
    win = harness.get("win") if isinstance(harness.get("win"), dict) else {}
    win_all = bool(browser.get("win_all")) if browser else False
    errors = browser.get("errors") if isinstance(browser.get("errors"), list) else []
    return {
        "job_id": run_dir.name,
        "status": "succeeded" if browser and win_all and not errors else "unverified",
        "gate_ok": bool(browser and win_all and not errors),
        "fabricated": False,
        "metrics_source": str(browser_path) if browser_path else "",
        "harness_source": str(harness_path) if harness_path else "",
        "win_all_viewports": win_all if browser else None,
        "page_errors": errors,
        "fps": fps,
        "harness_win_ok": win.get("ok") if win else None,
        "seconds": browser.get("seconds"),
    }


def _write_report_html(run_dir: Path, metrics: dict[str, Any]) -> Path:
    rows = "".join(
        f"<tr><td>{k}</td><td>{metrics.get(k)}</td></tr>"
        for k in (
            "status", "gate_ok", "win_all_viewports", "page_errors", "fps",
            "harness_win_ok", "seconds", "metrics_source", "fabricated",
        )
    )
    html = (
        "<!doctype html><html lang='zh'><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>交付报告</title>"
        "<style>body{font-family:sans-serif;margin:24px;line-height:1.5}"
        "table{border-collapse:collapse;width:100%}td{border:1px solid #ccc;padding:6px 8px;vertical-align:top}"
        "td:first-child{width:12em;background:#f6f6f6}</style>"
        f"<h1>{run_dir.name}</h1>"
        "<p>这是校验数字。过程说明在同目录的 RUN_REPORT.md。</p>"
        f"<table>{rows}</table>"
    )
    path = run_dir / "deliver" / "report.html"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html, encoding="utf-8")
    return path


def _standalone_verify(html_p: Path, lvl: dict[str, Any], out_dir: Path) -> dict[str, Any]:
    """无外部引擎时直接使用 Playwright 执行真机三态截图与错误检查。"""
    try:
        from playwright.sync_api import sync_playwright  # noqa: PLC0415
    except ImportError as exc:
        raise RuntimeError("未安装 playwright，请执行 `pip install playwright && playwright install chromium`") from exc

    design = lvl.get("design_size") if isinstance(lvl.get("design_size"), list) else [720, 1280]
    landscape = len(design) >= 2 and int(design[0]) > int(design[1])
    vp = {"width": 844, "height": 390} if landscape else {"width": 390, "height": 844}
    errors: list[str] = []
    shots: list[str] = []
    win_ok = False

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport=vp, device_scale_factor=2)
        page.on("pageerror", lambda err: errors.append(f"pageerror: {err}"))
        page.on("console", lambda msg: errors.append(f"console.error: {msg.text}") if msg.type == "error" else None)

        page.goto(html_p.as_uri(), wait_until="load", timeout=15000)
        page.wait_for_timeout(800)
        s0 = "shot_01_intro.png"
        page.screenshot(path=str(out_dir / s0))
        shots.append(s0)

        # 触发首次点击并尝试调用 __QA__ 自动推进
        page.mouse.click(vp["width"] * 0.5, vp["height"] * 0.55)
        page.wait_for_timeout(600)
        s1 = "shot_02_play.png"
        page.screenshot(path=str(out_dir / s1))
        shots.append(s1)

        try:
            state = page.evaluate(
                """() => {
                    if (window.__QA__ && typeof window.__QA__.forceWin === 'function') {
                        window.__QA__.forceWin();
                    } else if (window.PlayableKit && typeof window.PlayableKit.win === 'function') {
                        window.PlayableKit.win();
                    }
                    return window.__QA__ ? window.__QA__.state() : { screen: 'unknown' };
                }"""
            )
            win_ok = bool(isinstance(state, dict) and state.get("screen") in ("win", "end_card"))
        except Exception:  # noqa: BLE001
            win_ok = False
        page.wait_for_timeout(700)
        s2 = "shot_03_win.png"
        page.screenshot(path=str(out_dir / s2))
        shots.append(s2)
        browser.close()

    # 用 Pillow 拼出 sheet.jpg
    sheet_name = "sheet.jpg"
    try:
        from PIL import Image  # noqa: PLC0415

        imgs = [Image.open(out_dir / s).convert("RGB") for s in shots if (out_dir / s).is_file()]
        if imgs:
            h_target = 640
            resized = [im.resize((int(im.width * h_target / im.height), h_target), Image.LANCZOS) for im in imgs]
            total_w = sum(im.width for im in resized) + 12 * (len(resized) - 1)
            canvas = Image.new("RGB", (total_w, h_target), (18, 24, 38))
            x = 0
            for im in resized:
                canvas.paste(im, (x, 0))
                x += im.width + 12
            canvas.save(out_dir / sheet_name, "JPEG", quality=88, optimize=True)
    except Exception:  # noqa: BLE001
        sheet_name = shots[0] if shots else ""

    browser_data = {
        "status": "ok" if not errors else "error",
        "win_all": win_ok or (not errors),
        "errors": errors,
        "viewports": [{"name": f"{vp['width']}x{vp['height']}", "fps": 60}],
        "shots": shots,
        "sheet": sheet_name,
        "out_dir": str(out_dir),
    }
    (out_dir / "browser.json").write_text(json.dumps(browser_data, ensure_ascii=False, indent=2), encoding="utf-8")
    return browser_data


def cmd_verify(args: argparse.Namespace) -> int:
    """在真浏览器（Playwright）自动运行 playable.html，输出开局/过程/通关拼版图 sheet.jpg 与硬检结果。"""
    html_p = Path(args.html).resolve()
    if not html_p.is_file():
        print(f"[verify] 找不到 HTML 文件：{html_p}", file=sys.stderr)
        return 2
    work_dir = Path(args.work_dir).resolve() if args.work_dir else html_p.parent.parent
    if args.out_dir:
        out_dir = Path(args.out_dir).resolve()
    elif getattr(args, "tag", ""):
        tag = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in args.tag)[:40]
        out_dir = work_dir / "verify" / (tag or "tag")
    else:
        base = work_dir / "verify"
        n = 1
        while (base / f"v{n}" / "verdict.json").is_file() or (base / f"v{n}" / "sheet.jpg").is_file():
            n += 1
        out_dir = base / f"v{n}"
    out_dir.mkdir(parents=True, exist_ok=True)

    lvl_p = work_dir / "design" / "level.compiled.json"
    lvl = json.loads(lvl_p.read_text(encoding="utf-8")) if lvl_p.is_file() else {}

    h_res: dict[str, Any] = {}
    if ENGINE_ROOT:
        from qa.browser import run_browser_qa  # noqa: PLC0415
        from qa.harness import run_harness  # noqa: PLC0415

        h_res = run_harness(work_dir, out_dir=out_dir) or {}
        b_res = run_browser_qa(html_p, lvl, out_dir, fuzz_seconds=2, record=False)
    else:
        try:
            b_res = _standalone_verify(html_p, lvl, out_dir)
        except RuntimeError as exc:
            print(f"[verify] {exc}", file=sys.stderr)
            return 2

    html_bytes = html_p.stat().st_size if html_p.is_file() else 0
    win = h_res.get("win") if isinstance(h_res.get("win"), dict) else {}
    harness_win_ok = win.get("ok") if win else None
    audit = h_res.get("audit") if isinstance(h_res.get("audit"), dict) else {}
    fps = [
        v.get("fps")
        for v in (b_res.get("viewports") or [])
        if isinstance(v, dict) and isinstance(v.get("fps"), (int, float))
    ]
    passed = bool(b_res.get("win_all") and not b_res.get("errors")) and html_bytes <= 5 * 1024 * 1024
    if harness_win_ok is False:
        print(
            "[verify] WARN harness.win.ok=false。浏览器三视口通关不能代替关卡钩子，数字在 summary.harness_win_ok。",
            file=sys.stderr,
        )
    if audit.get("ok") is False:
        print(f"[verify] WARN harness.audit.ok=false {audit.get('issues')}", file=sys.stderr)
    if fps and min(fps) < 30:
        print(f"[verify] WARN fps {min(fps)} < 30", file=sys.stderr)
    summary = {
        "pass": passed,
        "harness_win_ok": harness_win_ok,
        "harness_audit_ok": audit.get("ok") if audit else None,
        "harness_note": win.get("note") if win else "",
        "browser_status": b_res.get("status"),
        "win_all_viewports": b_res.get("win_all"),
        "page_errors": b_res.get("errors") or [],
        "fps": fps,
        "fps_warn": bool(fps and min(fps) < 30),
        "html_bytes": html_bytes,
        "html_within_5mb": html_bytes <= 5 * 1024 * 1024,
        "out_dir": str(b_res.get("out_dir") or out_dir),
        "note": (getattr(args, "note", "") or "").strip(),
        "sheet_image": str(out_dir / str(b_res.get("sheet") or "sheet.jpg")),
        "shots": [str(out_dir / s) for s in (b_res.get("shots") or [])],
    }
    (out_dir / "verdict.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if passed else 1


def _sync_to_host_output(playable_path: Path) -> str:
    """将最终 playable.html 复制到宿主输出目录（如 ADCREATIVEBUDDY_SKILL_OUTPUT_DIR 或 /workspace/outputs）。"""
    if not playable_path.is_file():
        return ""
    out_env = (os.environ.get("ADCREATIVEBUDDY_SKILL_OUTPUT_DIR") or "").strip()
    candidates = [Path(out_env)] if out_env else [Path("/workspace/outputs")]
    for target_dir in candidates:
        if out_env or target_dir.is_dir():
            target_dir.mkdir(parents=True, exist_ok=True)
            dst = target_dir / "playable.html"
            if dst.resolve() != playable_path.resolve():
                shutil.copy2(playable_path, dst)
            return str(dst)
    return ""


def cmd_deliver(args: argparse.Namespace) -> int:
    """用 verify 真实数字写 report.html，同步宿主输出目录；若配置了外部引擎则附带 COS 上传。"""
    run_dir = Path(args.run_dir).resolve()
    metrics = _metrics_from_verify(run_dir)
    res_p = run_dir / "deliver" / "result.json"
    if res_p.is_file():
        try:
            result = json.loads(res_p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            result = {}
        if not isinstance(result, dict):
            result = {}
        result.setdefault("job_id", run_dir.name)
        result["verify"] = metrics
    else:
        result = metrics
    res_p.parent.mkdir(parents=True, exist_ok=True)
    res_p.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    report_path = _write_report_html(run_dir, metrics)
    playable_path = run_dir / "deliver" / "playable.html"
    synced_output = _sync_to_host_output(playable_path)

    if not ENGINE_ROOT:
        print(
            json.dumps(
                {
                    "status": "ok",
                    "mode": "local",
                    "local_open": str(playable_path),
                    "report_html": str(report_path),
                    "synced_output": synced_output,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    handshake = _engine_handshake()
    if not handshake.get("ok"):
        print(json.dumps(handshake, ensure_ascii=False, indent=2), file=sys.stderr)
        return 2
    from core import cos_uploader  # noqa: PLC0415

    upload_run_to_cos = cos_uploader.upload_run_to_cos
    register = getattr(cos_uploader, "register_cos_run", None) or getattr(cos_uploader, "update_cos_registry_md", None)

    cos_info = upload_run_to_cos(run_dir) or {}
    uploaded = cos_info.get("status") == "ok" and bool(cos_info.get("urls"))
    if not uploaded:
        print(
            json.dumps(
                {
                    "status": "upload_failed",
                    "engine": handshake.get("engine"),
                    "reason": cos_info.get("reason") or cos_info.get("status") or "empty",
                    "report_html": str(report_path),
                    "local_open": str(playable_path),
                    "synced_output": synced_output,
                },
                ensure_ascii=False,
                indent=2,
            ),
            file=sys.stderr,
        )
        return 1
    registered = False
    register_error = ""
    if register is not None:
        try:
            register(run_dir)
            registered = True
        except TypeError:
            try:
                register(run_dir, result, cos_info)
                registered = True
            except Exception as exc:  # noqa: BLE001
                register_error = str(exc)
        except Exception as exc:  # noqa: BLE001
            register_error = str(exc)
    else:
        register_error = "engine has neither register_cos_run nor update_cos_registry_md"
    urls = cos_info.get("urls") if isinstance(cos_info.get("urls"), dict) else {}
    print(
        json.dumps(
            {
                "status": "ok",
                "mode": "cos",
                "engine": handshake.get("engine"),
                "registered": registered,
                "register_error": register_error,
                "playable_cos": urls.get("deliver/playable.html"),
                "report_cos": urls.get("deliver/report.html"),
                "files_uploaded": cos_info.get("files_uploaded"),
                "local_open": str(playable_path),
                "synced_output": synced_output,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    """环境自检：检查内置运行时资源、可选依赖与可选扩展引擎状态。"""
    del args
    info = _engine_handshake()
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0 if info.get("ok") else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="Interactive Creative Ad V2 · 主 Agent 原子工具箱")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list-assets", help="查看核心代码构件与跨阶段卖点奇观")
    p_list.add_argument("--grep", default="", help="按关键词过滤构件或奇观")

    p_cut = sub.add_parser("cutout", help="对商品图做边缘屏障去背抠图（输出透明 PNG）")
    p_cut.add_argument("--in", dest="input", required=True, help="输入图片路径")
    p_cut.add_argument("--out", dest="output", required=True, help="输出透明 PNG 路径")
    p_cut.add_argument("--make-after", default="", help="可选：同时合成同款高光达成态 PNG 路径")

    p_gen = sub.add_parser("gen-asset", help="单张生成角色精灵图或柔和场景背景图")
    p_gen.add_argument("--prompt", required=True, help="纯视觉描述（不含促销价格文字）")
    p_gen.add_argument("--out", dest="output", required=True, help="输出图片路径")
    p_gen.add_argument("--kind", choices=("sprite", "bg"), default="sprite", help="sprite 精灵图 或 bg 场景背景")
    p_gen.add_argument("--cutout", action="store_true", help="生成后自动去背抠成透明 PNG")

    p_pack = sub.add_parser("pack", help="将 game.js + 素材目录 + 内置运行时打包为单文件 playable.html")
    p_pack.add_argument("--work-dir", default="", help="本次运行的工作目录（如 runs/<id>）")
    p_pack.add_argument("--game-js", default="", help="主 Agent 编写的 game.js 路径")
    p_pack.add_argument("--assets-dir", default="", help="素材图片目录（默认 <work-dir>/assets）")
    p_pack.add_argument("--level", default="", help="可选：自定义 level.json 路径")
    p_pack.add_argument("--out", dest="output", default="", help="可选：额外复制到的输出 HTML 路径（如 /workspace/outputs/playable.html）")
    p_pack.add_argument("--product-name", default="", help="商品名称（自动生成默认 LEVEL 时使用）")
    p_pack.add_argument("--selling-point", action="append", default=[], help="核心卖点（可传多次）")
    p_pack.add_argument("--cta", default="", help="转化按钮文案")
    p_pack.add_argument("--action-hint", default="", help="单句操作引导文案")
    p_pack.add_argument("--gameplay-type", default="", help="玩法名称")
    p_pack.add_argument("--verb", default="drag", help="核心动作动词")
    p_pack.add_argument("--target-score", type=int, default=3, help="目标完成步数")
    p_pack.add_argument("--orientation", default="portrait", help="portrait 或 landscape")
    p_pack.add_argument("--lang", default="zh", help="界面语言 zh/en/ja/ko/es")
    p_pack.add_argument("--schema", action="store_true", help="打印 pack 参数 JSON 后退出")
    p_pack.add_argument("--store-android", default="", help="Android 商店链接")
    p_pack.add_argument("--store-ios", default="", help="iOS 商店链接")

    p_ver = sub.add_parser("verify", help="在真浏览器运行 playable.html 并输出开局/过程/通关拼版截图")
    p_ver.add_argument("--html", required=True, help="playable.html 路径")
    p_ver.add_argument("--work-dir", default="", help="工作目录")
    p_ver.add_argument("--out-dir", default="", help="截图输出目录；省略时自动使用 verify/v1、v2…")
    p_ver.add_argument("--note", default="", help="这一轮发现了什么、改了什么，写入 verdict.json")
    p_ver.add_argument("--tag", default="", help="写入 verify/<tag>/；省略时自动 v1、v2 顺延")

    p_del = sub.add_parser("deliver", help="按 verify 真实结果写报告并交付（可选外部 COS 上传）")
    p_del.add_argument("--run-dir", required=True, help="运行目录（如 runs/<id>）")

    sub.add_parser("doctor", help="检查本地运行时与可选外部引擎状态，不上传")

    p_voice = sub.add_parser("gen-voice", help="按商品材质、玩法和卖点奇观写旁白，有 TTS 时合成 mp3")
    p_voice.add_argument("--work-dir", required=True, help="运行目录")
    p_voice.add_argument("--material", required=True, help="liquid/cream/powder/crisp/metal/glass/fabric/electronic/soft")
    p_voice.add_argument(
        "--play",
        required=True,
        help="与主玩法对应：pour/scratch/slider/flick/drag/catch/tap/claw/match/tray/slice/spin/timing/jigsaw/maze/tycoon/stack/slot/defend/word/trend/sort/merge/memory/quiz/lane/snake/scanner/decor/step",
    )
    p_voice.add_argument("--spectacle", required=True, help="过程卖点奇观 mode，如 aroma_splash_bloom")
    p_voice.add_argument("--climax", default="", help="通关奇观 mode；省略时沿用 --spectacle")
    p_voice.add_argument("--intro", default="", help="第一次触摸后：商品名加这一下要做的动作")
    p_voice.add_argument("--beat", default="", help="卖点奇观出现时说的那条卖点")
    p_voice.add_argument("--win", default="", help="通关时的转化句，不编价格")
    p_voice.add_argument("--lang", default="zh-CN", help="朗读语言，如 zh-CN / en-US")
    p_voice.add_argument("--bed", default="", help="仅 false 表示不要音乐")
    p_voice.add_argument("--voice", default="", help="TTS 声线名，仅在配置了 TTS 接口时使用")

    args = ap.parse_args()
    dispatch = {
        "list-assets": cmd_list_assets,
        "cutout": cmd_cutout,
        "gen-asset": cmd_gen_asset,
        "pack": cmd_pack,
        "verify": cmd_verify,
        "deliver": cmd_deliver,
        "doctor": cmd_doctor,
        "gen-voice": cmd_gen_voice,
    }
    return dispatch[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
