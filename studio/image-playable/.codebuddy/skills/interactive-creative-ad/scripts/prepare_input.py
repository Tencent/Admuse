#!/usr/bin/env python3
"""S1（J0 归一）：把用户给的各种输入变成引擎要的商品 JSON。

支持四种输入形态（可混着给）：
  1) 结构化参数   --name / --selling-point / --cta …
  2) 一段自然语言 --text "降噪耳机，48dB 深度降噪，晒单赠保护套"
  3) 用户指定玩法 --desired-gameplay "开箱揭晓"
  4) 额外要求     --brief "要年轻口语化，别用促销腔"

抽取分两级：
  · 规则（默认，秒出）：本地正则，卖点**原样保留**
  · 模型（`--llm`）：用户没给卖点、或一句话带过需要外推时才用。
    **外推出来的点必须单独标进 `inferred`**，交付时要求人工确认——
    不标注的外推等于编造。

    python3 scripts/prepare_input.py --out inputs/gap.json \
        --name GAP --selling-point "全场夏装 5 折起" --cta "马上逛夏装"

    python3 scripts/prepare_input.py --out inputs/item.json --llm \
        --text "降噪耳机，晒单有赠品" --desired-gameplay "揭晓"
"""

from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
from typing import Any

_SPLIT = re.compile(r"[，。；、！？\n\r,.;!?]+")
_CTA = {
    "zh": "立即选购",
    "zh-Hant": "立即選購",
    "en": "Shop Now",
    "ja": "今すぐ購入",
    "ko": "지금 구매",
    "es": "Comprar",
}

_EXTRACT_SYSTEM = """你是商品信息整理助手。把用户说的话整理成结构化商品信息。

【每个字段怎么判（判不出来就留空，不要编）】
· name：商品名。可以去掉「一瓶 / 一双」这类量词，不要改成另一个商品。
· title：广告标题，必须同时有商品名和用户说出的一条卖点。只有卖点、没有商品名，读者不知道在卖什么。
· selling_points：只能从 candidates（用户原话按标点切开的片段）里逐字挑选，修饰词也保留。
  用户怎么说就怎么写。删掉原话里的词，等于改写。
  挑在讲好处、促销、规格或使用结果的句子。
· cta：按钮上的行动号召，是让用户去做什么，不是把卖点再写一遍。10 字以内。
  读完如果不知道该做什么，就不是号召。
· category：只有用户自己说了类目才填写，否则留空。不要按常识补一个行业。

【外推】
用户没说的好处不要写进 selling_points。若必须补一句，放进 inferred_points，
并在 inferred_notes 写「这是外推，需人工确认」。不要按行业常识编卖点。

输出 JSON：
{"name":"商品名","category":"类目","title":"标题","selling_points":["从 candidates 里挑的原话"],
 "inferred_points":["外推的点"],"inferred_notes":"外推依据","cta":"行动号召"}
"""

_PUNCT = re.compile(r"[\s，。；、！？,.;!?：:（）()「」【】《》\-—_/]+")


def _norm(s: str) -> str:
    """归一化（去标点空白）后比较：只用来判断「说的是不是同一件事」。"""
    return _PUNCT.sub("", str(s or "")).lower()


def _ok_cta(s: str, sps: list[str]) -> str:
    """只做两件**非语义**的事：长度上限 + 「别把卖点当号召」的一致性检查。

    「像不像号召」是语义判断，交给模型——口径写在 `_EXTRACT_SYSTEM` 里（带正例/反例），
    不再用正则词表过滤：词表会误伤「领取优惠券」这类合法 CTA
    （2026-10-28 教训：规则式过滤是在替模型做它该做的判断，且会误伤）。
    """
    t = str(s or "").strip()
    if not t:
        return ""
    if len(t) > 12:                     # 按钮上放不下一句话
        return ""
    for sp in sps:
        if _norm(t) and _norm(t) == _norm(sp):
            return ""                   # 和某条卖点一模一样 = 把卖点当号召
    return t


def _verbatim_or_inferred(llm_sps: list[str], cands: list[str]) -> tuple[list[str], list[str]]:
    """模型给的卖点分流：**能对上原话的用原话原文**，对不上的一律降级为外推。

    为什么要这道闸：模型会顺手删掉原话里的修饰词。
    看着只是缩短，实际是替用户改了说法。
    判据：归一化后能落进某个原话片段（或反之）→ 用那个片段的**原文**；
    完全对不上 → 原话里没有，那就是外推。
    """
    keep: list[str] = []
    moved: list[str] = []
    for sp in llm_sps:
        n = _norm(sp)
        hit = ""
        if n:
            for c in cands:
                nc = _norm(c)
                if not nc:
                    continue
                if n in nc or nc in n:
                    if len(c) > len(hit):      # 取最长匹配的那一句（保留完整修饰语）
                        hit = c
        if hit and hit not in keep:
            keep.append(hit)
        else:
            moved.append(sp)
    return keep, moved


def _engine_root() -> Path | None:
    """引擎根：与 scripts/_engine.sh 同一套解析顺序（可选外部引擎）。"""
    def ok(d: str | Path) -> bool:
        p = Path(d) if d else None
        return bool(p and p.is_dir() and (p / "core").is_dir() and (
            (p / "forge" / "cli.py").is_file() or (p / "forge" / "__main__.py").is_file()))

    here = Path(__file__).resolve().parent
    skill_root = here.parent
    cand: list[str] = [
        os.environ.get("ADCREATIVEBUDDY_FORGE_ENGINE") or "",
        os.environ.get("FORGE_ENGINE") or "",
        os.environ.get("FORGE_HOME") or "",
        os.environ.get("FORGE_ROOT") or "",
        str(skill_root / "engine"),
    ]
    up = Path.cwd()
    for _ in range(4):
        cand.append(str(up))
        if str(up) == "/":
            break
        up = up.parent
    for item in cand:
        d = str(item or "").strip()
        if ok(d):
            return Path(d).resolve()
    return None


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in _SPLIT.split(text) if s.strip()]


def _rule_extract(name: str, text: str, given: list[str]) -> tuple[list[str], bool]:
    """规则抽取：返回 (卖点, 是否抽得够)。

    商品名以外的原句都算卖点，不靠某一类功效词。没有别的句子时才算没抽出。
    """
    if given:
        return given, True
    sents = _sentences(text)
    inferred_name = name or (sents[0][:24] if sents else "")
    hits = [s for s in sents if _norm(s) and _norm(s) != _norm(inferred_name)]
    if hits:
        return hits[:5], True
    return [], False


def _llm_extract(text: str, name: str, category: str,
                 cands: list[str] | None = None) -> dict[str, Any] | None:
    user = (
        "用户原话：\n" + (text or "").strip()[:1500] + "\n"
        + (f"已知商品名：{name}\n" if name else "")
        + (f"已知类目：{category}\n" if category else "")
        + "\ncandidates（用户原话按标点切出来的片段，selling_points 只能从这里挑、逐字照抄）：\n"
        + json.dumps(cands or [], ensure_ascii=False) + "\n"
        + "\n按系统提示输出 JSON。"
    )
    root = _engine_root()
    if root is not None:
        import sys
        sys.path.insert(0, str(root))
        try:
            from core.ask_json import ask_json  # noqa: PLC0415
            from core.providers import get_provider  # noqa: PLC0415
            p = get_provider("vlm")
            out = ask_json(p, system=_EXTRACT_SYSTEM, user=user,
                           required=["name", "selling_points"], max_retries=1,
                           stage="intake", step="extract", impl="extract")
            return out if isinstance(out, dict) else None
        except Exception:  # noqa: BLE001
            return None

    th_key = (os.environ.get("TOKENHUB_API_KEY") or "").strip()
    openai_key = (os.environ.get("OPENAI_API_KEY") or "").strip()
    api_key = th_key or openai_key
    if not api_key:
        return None
    import urllib.request

    explicit_base = (
        os.environ.get("TOKENHUB_BASE_URL") or os.environ.get("OPENAI_BASE_URL") or ""
    ).strip()
    if explicit_base:
        base_url = explicit_base.rstrip("/")
    elif th_key:
        base_url = "https://tokenhub.tencentmaas.com/v1"
    else:
        base_url = "https://api.openai.com/v1"
    default_model = "hy4-flash" if (th_key or "tokenhub" in base_url.lower() or "tencentmaas" in base_url.lower() or "tencentcloudmaas" in base_url.lower()) else "gpt-4o-mini"
    model = (
        os.environ.get("TOKENHUB_MODEL")
        or os.environ.get("ADCREATIVEBUDDY_MODEL")
        or os.environ.get("OPENAI_MODEL")
        or default_model
    ).strip()
    body = json.dumps({
        "model": model,
        "temperature": 0.1,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": _EXTRACT_SYSTEM},
            {"role": "user", "content": user},
        ],
    }).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=body,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        content = payload["choices"][0]["message"]["content"]
        parsed = json.loads(content)
        return parsed if isinstance(parsed, dict) else None
    except Exception:  # noqa: BLE001
        return None


def main() -> int:
    ap = argparse.ArgumentParser(description="S1 商品信息归一（兼容自然语言，可选模型外推）")
    ap.add_argument("--out", required=True)
    ap.add_argument("--name", default="")
    ap.add_argument("--brand", default="")
    ap.add_argument("--category", default="")
    ap.add_argument("--title", default="")
    ap.add_argument("--selling-point", action="append", default=[], dest="selling_points")
    ap.add_argument("--cta", default="")
    ap.add_argument("--language", default="zh")
    ap.add_argument("--text", default="", help="一段自然语言描述")
    ap.add_argument("--desired-gameplay", default="", dest="desired_gameplay")
    ap.add_argument("--brief", default="")
    ap.add_argument("--llm", action="store_true",
                    help="规则抽不出卖点时（或想让模型外推）启用模型；外推项会标进 inferred")
    args = ap.parse_args()

    sps, confident = _rule_extract(args.name, args.text, args.selling_points)
    # 原话片段（按标点切出来、逐字未改）：模型只能从这里挑卖点，保证「原话不动」
    cands: list[str] = _sentences(args.text) or ([args.text.strip()] if args.text.strip() else [])
    source = "rule"
    inferred: list[str] = []
    inferred_notes = ""
    verbatim = True       # selling_points 是否逐字来自用户原话
    dropped: list[str] = []   # 模型给的哪些字段没过闸、用了规则兜底（要打出来，不能静默）

    # 规则没把握（一句话带过、没有卖点线索）且允许用模型 → 让模型整理 + 外推
    if (args.llm or not confident) and (args.text.strip() or args.name):
        got = _llm_extract(args.text, args.name, args.category, cands)
        if got:
            source = "llm"
            if got.get("name") and not args.name:
                args.name = str(got.get("name"))[:40]
            # 商品名先定下来：标题校验要用它判断「商品名有没有被弄丢」
            _name_now = args.name or (_sentences(args.text)[0][:24] if _sentences(args.text) else "")
            llm_sps = [str(x).strip() for x in (got.get("selling_points") or []) if str(x).strip()]
            if llm_sps:
                # 关键闸：能对上原话的用原话原文；对不上的（模型改写/新增）降级为外推
                keep, moved = _verbatim_or_inferred(llm_sps, cands)
                if keep:
                    sps = keep
                elif cands:
                    # 模型给的没一个能对上原话 → 按原话片段兜底，仍然不写模型的改写版
                    sps, verbatim = cands[:2], True
                    moved = moved + llm_sps
                else:
                    sps, verbatim = llm_sps, False
                moved = [m for m in moved if m and m not in sps]
            inferred = [str(x).strip() for x in (got.get("inferred_points") or []) if str(x).strip()] + moved
            model_notes = str(got.get("inferred_notes") or "")
            if moved:
                inferred_notes = (model_notes + "；" if model_notes else "") + \
                    "以下点模型做了改写或补写（原话里找不到），已降级为外推：" + "、".join(moved)
            else:
                inferred_notes = model_notes
            if got.get("category") and not args.category:
                args.category = str(got.get("category"))
            # CTA / title：口径已写在 prompt 里（带正例反例），代码**不做语义过滤**，
            # 只做两件非语义的事，剩下的交给模型判断。
            if got.get("cta") and not args.cta:
                ok_cta = _ok_cta(str(got.get("cta")), sps)
                if ok_cta:
                    args.cta = ok_cta
                else:
                    dropped.append(f"cta「{str(got.get('cta'))[:20]}」超长或与卖点重复 → 用规则兜底")
            if got.get("title") and not args.title:
                args.title = str(got.get("title"))[:40]      # 采信模型（判据在 prompt 里）
                if _name_now and _norm(_name_now) and _norm(_name_now) not in _norm(args.title):
                    # 不改写，只提示：标题没带商品名是"可能有问题"，改不改由人决定
                    dropped.append(f"title「{args.title[:20]}」不含商品名，建议人工确认（不自动改写）")

    name = args.name or (_sentences(args.text)[0][:24] if _sentences(args.text) else "")
    if not name:
        print("[prepare_input] 认不出商品名：给 --name，或 --text 里先说商品是什么", flush=True)
        return 2
    if not sps and args.text.strip():
        # 只拿商品名以外的原句做兜底；绝不把商品名自己再抄一遍当卖点
        sps = [s[:48] for s in _sentences(args.text) if _norm(s) and _norm(s) != _norm(name)][:2]
        confident = False
    if not sps:
        print("[prepare_input] 一句卖点都没有：给 --selling-point，或在 --text 里写上", flush=True)
        return 2

    data: dict[str, Any] = {
        "name": name,
        "brand": args.brand or name,
        "category": args.category,
        "title": args.title or (args.text.strip()[:40] or name),
        "selling_points": sps,
        "cta_text": args.cta or _CTA.get(args.language or "zh", "Shop Now"),
        "language": args.language or "zh",
        # verbatim=selling_points 是否逐字来自用户原话（模型抽取时由 _verbatim_or_inferred 保证）
        "extraction": {"source": source, "confident": bool(confident or source == "llm"),
                       "verbatim": bool(verbatim)},
    }
    if args.text.strip():
        data["raw_text"] = args.text.strip()
    if args.desired_gameplay.strip():
        data["desired_gameplay"] = args.desired_gameplay.strip()
    if args.brief.strip():
        data["brief"] = args.brief.strip()
    if inferred:
        # 外推项单独放：下游（J4 文案 / 交付合规标注）必须能区分「用户说的」和「模型补的」
        data["inferred"] = {"points": inferred, "notes": inferred_notes or "模型外推，需人工确认"}

    out = Path(args.out).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[prepare_input] 已写入 {out}（抽取方式：{source}）")
    for d in dropped:
        print(f"[prepare_input] ⚠ 模型输出被拒：{d}", flush=True)
    if source == "rule" and not confident:
        print("[prepare_input] ⚠ 没抽出明确卖点且模型不可用：卖点是按原话整句截取的，请人工核对"
              "（要模型外推就加 --llm）")
    if inferred:
        print(f"[prepare_input] ⚠ 含模型外推卖点 {len(inferred)} 条，交付前需人工确认：{inferred}")
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
