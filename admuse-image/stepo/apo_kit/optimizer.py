"""优化器后端：读优化包，产出新版本 prompt 目录 + candidate.json，并执行 ASC 作用域校验与反过拟合校验。

- `backend: llm`：直接调 chat 模型，按块输出完整新文件（任何机器都能跑）。
- `backend: command`：通过无工具（tools 为空）的 command 后端运行外部 agent 命令，
  优化包从 stdin 送入，stdout 返回结构化修改块与 candidate.json。
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

from .config import Config
from .experience import check_expectation, load_schema
from .lineage import Lineage
from .llm import LLMError, chat, extract_json, last_user_text, settings_for
from .packet import build_packet
from .runner import RunContext
from .scope_controller import (
    amplitude_mode,
    compute_edit_delta as compute_edit_delta,
    edit_lr_enabled,
    read_pending_decision,
    scope_enabled,
    validate_scope,
)
from .templating import fill


class OptimizerError(Exception):
    pass


_FILE_BLOCK = re.compile(r"<<<FILE\s+(.+?)>>>\s*\n(.*?)\n?<<<END>>>", re.S)
_PATCH_BLOCK = re.compile(r"<<<PATCH\s+(.+?)>>>\s*\n(.*?)\n?<<<END>>>", re.S)
_SR_BLOCK = re.compile(r"<{5,9}\s*SEARCH\s*\n(.*?)\n={5,9}\s*\n(.*?)\n>{5,9}\s*REPLACE", re.S)
_CAND_BLOCK = re.compile(r"<<<CANDIDATE>>>\s*(.*?)\s*<<<END>>>", re.S)
_SLUG = re.compile(r"[^a-z0-9_]+")


def _fuzzy_line_anchor_replace(cur: str, old_s: str, new_s: str) -> str | None:
    """当 SEARCH 块因个别标点/空格细微差异未精确命中时，基于首尾非空锚点行 + SequenceMatcher (>=0.92) 做唯一定位替换。"""
    import difflib

    old_lines = [ln.strip() for ln in old_s.strip().splitlines() if ln.strip()]
    if len(old_lines) < 2:
        return None
    first_anchor = old_lines[0][:40]
    last_anchor = old_lines[-1][-40:]
    start_pos = cur.find(first_anchor)
    if start_pos == -1 or cur.find(first_anchor, start_pos + 1) != -1:
        return None
    end_search_from = start_pos + len(first_anchor)
    end_pos = cur.find(last_anchor, end_search_from)
    if end_pos == -1:
        return None
    line_end = cur.find("\n", end_pos + len(last_anchor))
    span_end = line_end if line_end != -1 else len(cur)
    candidate_span = cur[start_pos:span_end]
    if abs(len(candidate_span) - len(old_s.strip())) > max(200, int(len(old_s) * 0.15)):
        return None
    ratio = difflib.SequenceMatcher(None, candidate_span, old_s.strip()).ratio()
    if ratio >= 0.92:
        return cur[:start_pos] + new_s.strip() + cur[span_end:]
    return None


def apply_search_replace_patch(base_text: str, patch_body: str, fname: str) -> tuple[str, list[str]]:
    """将 <<<PATCH fname>>> 内的 SEARCH/REPLACE 块（或 JSON 替换数组）应用到 base_text。"""
    cur = base_text
    errs: list[str] = []
    sr_matches = list(_SR_BLOCK.finditer(patch_body))
    pairs: list[tuple[str, str]] = []
    if sr_matches:
        for m in sr_matches:
            pairs.append((m.group(1), m.group(2)))
    else:
        try:
            parsed = extract_json(patch_body)
            items = (
                parsed
                if isinstance(parsed, list)
                else (parsed.get("edits") or parsed.get("line_replacements") or [])
                if isinstance(parsed, dict)
                else []
            )
            for item in items:
                if isinstance(item, dict) and item.get("old") is not None and item.get("new") is not None:
                    pairs.append((str(item["old"]), str(item["new"])))
        except Exception:  # noqa: BLE001
            pass
    if not pairs:
        return cur, [f"`{fname}` 的 <<<PATCH>>> 块内未识别到合法的 `<<<<<<< SEARCH ... ======= ... >>>>>>> REPLACE` 结构"]
    for idx, (old_s, new_s) in enumerate(pairs, 1):
        if old_s in cur:
            cur = cur.replace(old_s, new_s, 1)
        elif old_s.strip() and old_s.strip() in cur:
            cur = cur.replace(old_s.strip(), new_s.strip(), 1)
        else:
            fuzzy_res = _fuzzy_line_anchor_replace(cur, old_s, new_s)
            if fuzzy_res is not None:
                cur = fuzzy_res
            else:
                preview = old_s.strip().replace("\n", "\\n")[:140]
                errs.append(f"`{fname}` 第 {idx} 处 SEARCH 原文未能在当前 Parent 中精确匹配到：`{preview}`（请确保 SEARCH 块与 Parent 原文逐字一致）")
    return cur, errs


def version_name(cfg: Config, lineage: Lineage, round_no: int, slug: str, parent: str) -> str:
    template = str(cfg.section("optimizer").get("version_name") or "apo_r{round}_{slug}")
    slug = _SLUG.sub("_", (slug or "cand").lower()).strip("_")[:32] or "cand"
    base = fill(template, {"round": f"{round_no:03d}", "slug": slug, "parent": parent})
    name, k = base, 2
    while name in lineage.data["versions"] or cfg.version_dir(name).exists():
        name, k = f"{base}_{k}", k + 1
    return name


def _line_set(path: Path) -> set[str]:
    if not path.is_file():
        return set()
    return {ln.strip() for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()}


def base_drift(cfg: Config, lineage: Lineage, parent: str, cand_dir: Path) -> str | None:
    """候选丢了 parent 的大部分内容、却和谱系里另一个版本高度重合 → 换了底座（agent 读了别的版本目录）。"""
    cand = set().union(*(_line_set(cand_dir / f) for f in cfg.target_files))
    if not cand:
        return None

    def lines_of(version: str) -> set[str]:
        return set().union(*(_line_set(cfg.version_dir(version) / f) for f in cfg.target_files))

    parent_lines = lines_of(parent)
    if parent_lines and len(cand & parent_lines) / len(parent_lines) >= 0.5:
        return None
    own = len(cand & parent_lines) / len(cand)
    others = [
        (len(cand & lines_of(v)) / len(cand), v)
        for v in lineage.data["versions"]
        if v != parent and cfg.version_dir(v).resolve() != cand_dir.resolve()
    ]
    best = max(others, default=(0.0, ""))
    if best[0] >= 0.5 and best[0] - own >= 0.15:
        return f"候选 {best[0]:.0%} 的行来自 `{best[1]}`，只有 {own:.0%} 来自本轮 parent `{parent}`：换了底座，必须在 parent 上改"
    return None


def validate_candidate(
    cfg: Config,
    parent: str,
    cand_dir: Path,
    candidate: dict[str, Any],
    lineage: Lineage | None = None,
    *,
    tr_state: dict[str, Any] | None = None,
) -> list[str]:
    problems = []
    changed = False
    for name in cfg.target_files:
        path = cand_dir / name
        if not path.is_file() or not path.read_text(encoding="utf-8").strip():
            problems.append(f"候选缺文件或为空：{name}")
            continue
        old = cfg.version_dir(parent) / name
        if not old.is_file() or old.read_text(encoding="utf-8") != path.read_text(encoding="utf-8"):
            changed = True
    if not changed and not problems:
        problems.append("候选和 parent 完全相同")
    for item in cfg.invariants:
        targets = [item.get("file")] if item.get("file") else cfg.target_files
        for name in targets:
            path = cand_dir / str(name)
            text = path.read_text(encoding="utf-8") if path.is_file() else ""
            for needle in item.get("must_contain") or []:
                if needle not in text:
                    problems.append(f"`{name}` 丢了必须保留的 `{needle}`")
    if not candidate.get("mechanism"):
        problems.append("candidate.json 缺 `mechanism`")
    dc = candidate.get("diagnosis_check")
    if not isinstance(dc, list) or not dc:
        problems.append(
            "candidate.json 缺 `diagnosis_check`（逐类核查表）：每类要写 cluster/status/evidence/adopted/rejected_or_revised/causal_chain，"
            "证明已回到当前 parent prompt 核对聚类，而不是把聚类改法压成口号"
        )
    else:
        for i, item in enumerate(dc, 1):
            if not isinstance(item, dict):
                problems.append(f"diagnosis_check 第 {i} 条不是对象")
                continue
            lack = [k for k in ("cluster", "status", "evidence", "adopted", "causal_chain") if not str(item.get(k) or "").strip()]
            if lack:
                problems.append(f"diagnosis_check 第 {i} 条缺字段：{lack}")
            if str(item.get("status") or "") not in ("仍然存在", "部分解决", "已解决", "聚类误诊"):
                problems.append(f"diagnosis_check 第 {i} 条 status 必须是 仍然存在/部分解决/已解决/聚类误诊")
    problems.extend(check_expectation(load_schema(cfg), candidate))
    drift = base_drift(cfg, lineage, parent, cand_dir) if lineage is not None else None
    if drift:
        problems.append(drift)

    from .prune import audit_anti_overfitting

    for name in cfg.target_files:
        p_path = cfg.version_dir(parent) / name
        b_path = cfg.version_dir(cfg.baseline_version) / name
        c_path = cand_dir / name
        if p_path.is_file() and c_path.is_file():
            p_text = p_path.read_text(encoding="utf-8")
            b_text = b_path.read_text(encoding="utf-8") if b_path.is_file() else p_text
            c_text = c_path.read_text(encoding="utf-8")
            ao = audit_anti_overfitting(b_text, p_text, c_text, cfg=cfg)
            if not ao["pass"]:
                for v_msg in ao["violations"]:
                    problems.append(f"`{name}` 反过拟合校验未通过：{v_msg}（请改为跨样本通用的机制表述，删掉个案编号/专有品牌/特定SKU短语）")

    if not problems and amplitude_mode(cfg) != "none":
        sc_problems, edit_stats = validate_scope(
            cfg,
            parent,
            cand_dir,
            candidate,
            read_pending_decision(cfg) if scope_enabled(cfg) else None,
        )
        candidate["edit_delta"] = edit_stats
        problems.extend(sc_problems)
    return problems


def _mock_llm_output(cfg: Config, parent: str, round_no: int):
    def mock(messages: list[dict[str, Any]]) -> str:
        user = last_user_text(messages)
        if scope_enabled(cfg):
            dec = read_pending_decision(cfg) or {}
            budget = {"max_mechanisms": int(dec.get("max_mechanisms") or 3)}
        else:
            budget = {"max_mechanisms": 3}
        fixes = []
        for line in user.splitlines():
            line = line.strip()
            if line.startswith("- prompt：") or line.startswith("- prompt 改法："):
                fixes.append(line.split("：", 1)[1].strip())
        max_k = budget["max_mechanisms"]
        fixes = list(dict.fromkeys(f for f in fixes if f))[:max_k]
        if not fixes:
            fixes = [
                "关键对象必须先完成证据核验再进入后续推理，禁止跳过核验直接生成",
                "进入最终产物的每条主张须先通过来源与合规核验，无支撑的主张必须剔除或中性化",
            ][:max_k]
        blocks = []
        for name in cfg.target_files:
            text = (cfg.version_dir(parent) / name).read_text(encoding="utf-8").rstrip()
            add = "\n".join(f"- 必须严格执行：{f}" for f in fixes)
            blocks.append(f"<<<FILE {name}>>>\n{text}\n\n## 第 {round_no} 轮补充规则\n{add}\n<<<END>>>")
        schema = load_schema(cfg)
        expectation = {
            f.key: ({m.id: "+2.5pp：聚类改法直接对准主尺失败类" for m in schema.metrics} if f.per_metric else f"mock：{f.title}")
            for f in schema.proposal
        }
        cand = {
            "slug": f"mock{round_no}",
            "mechanism": "mock：在裁定政体内并入高杠杆聚类改法",
            "changes": fixes,
            "diagnosis_check": [
                {
                    "cluster": "c1",
                    "status": "仍然存在",
                    "evidence": "mock：当前 parent prompt 未见该机制的完整因果链",
                    "adopted": "structure_change/reasoning_order/prompt_change 均采纳（mock）",
                    "rejected_or_revised": "无",
                    "causal_chain": "当前写法 → 模型行为 → 产物 → 目标尺（mock）",
                }
            ],
            "expectation": expectation,
            "risks": "",
        }
        if edit_lr_enabled(cfg):
            dec = read_pending_decision(cfg) or {}
            cand["edit_plan"] = {
                "target_edit_chars": dec.get("budget_chars") or 1000,
                "clusters_targeted": [],
                "rationale": "mock 按编辑距离预算执行",
            }
        return "\n".join(blocks) + "\n<<<CANDIDATE>>>\n" + json.dumps(cand, ensure_ascii=False) + "\n<<<END>>>"

    return mock


def _parse_llm_optimizer_output(cfg: Config, parent: str, raw: str) -> tuple[dict[str, str], dict[str, Any], list[str]]:
    """从 LLM 输出中解析各目标文件的新全文（支持 <<<FILE>>>、<<<PATCH>>> 与 JSON 兜底）及 candidate.json。"""
    files: dict[str, str] = {}
    parse_errs: list[str] = []
    for m in _FILE_BLOCK.finditer(raw):
        fname = m.group(1).strip().strip("`")
        files[fname] = m.group(2)
    for m in _PATCH_BLOCK.finditer(raw):
        fname = m.group(1).strip().strip("`")
        base_f = cfg.version_dir(parent) / fname
        orig_txt = base_f.read_text(encoding="utf-8") if base_f.is_file() else ""
        if fname in files:
            patched_orig, errs_orig = apply_search_replace_patch(orig_txt, m.group(2), fname)
            if not errs_orig:
                files[fname] = patched_orig
                continue
        base_txt = files.get(fname) if fname in files else orig_txt
        patched_txt, p_errs = apply_search_replace_patch(base_txt, m.group(2), fname)
        if p_errs:
            if fname not in files:
                parse_errs.extend(p_errs)
        else:
            files[fname] = patched_txt

    candidate: dict[str, Any] = {}
    cand_parse_err: str | None = None
    for cm in reversed(list(re.finditer(r"<<<CANDIDATE>>>", raw))):
        sub = raw[cm.end() :]
        end_idx = sub.find("<<<END>>>")
        if end_idx != -1:
            sub = sub[:end_idx]
        try:
            parsed_cand = extract_json(sub)
            if isinstance(parsed_cand, dict):
                candidate = parsed_cand
                cand_parse_err = None
                break
        except LLMError as exc:
            cand_parse_err = f"<<<CANDIDATE>>> 块 JSON 解析失败：{exc}"
    if not candidate and cand_parse_err:
        parse_errs.append(cand_parse_err)
    if not files or not candidate:
        stripped = _FILE_BLOCK.sub("", _PATCH_BLOCK.sub("", raw))
        try:
            obj = extract_json(stripped)
            if isinstance(obj, dict):
                if not files and isinstance(obj.get("files"), dict):
                    for k, v in obj["files"].items():
                        if isinstance(v, str) and v.strip():
                            files[str(k)] = v
                if not candidate:
                    if isinstance(obj.get("candidate"), dict):
                        candidate = obj["candidate"]
                    elif "mechanism" in obj or "diagnosis_check" in obj:
                        candidate = {k: v for k, v in obj.items() if k not in ("files", "patches")}
        except Exception:  # noqa: BLE001
            pass
    lack = [f for f in cfg.target_files if f not in files]
    if lack and not parse_errs:
        parse_errs.append(f"优化器输出缺少目标文件块（请用 `<<<PATCH {lack[0]}>>>` 或 `<<<FILE {lack[0]}>>>` 输出）：{lack}")
    return files, candidate, parse_errs


def _run_llm_backend(
    cfg: Config,
    lineage: Lineage,
    analysis: RunContext,
    round_no: int,
    parent: str,
    parent_reason: str | None,
    feedback: str | None,
) -> tuple[str, dict[str, Any]]:
    packet = build_packet(cfg, lineage, analysis, round_no=round_no, parent=parent, parent_reason=parent_reason, feedback=feedback)
    settings = settings_for(cfg, "optimizer")
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": packet["system"]},
        {"role": "user", "content": packet["user"]},
    ]
    inner_attempts = max(1, int(cfg.section("optimizer").get("llm_inner_attempts") or 3))
    staging = version_name(cfg, lineage, round_no, "llm_staging", parent)
    staging_dir = cfg.version_dir(staging)
    best_files: dict[str, str] = {}
    best_cand: dict[str, Any] = {}
    last_errs: list[str] = []

    for att in range(1, inner_attempts + 1):
        raw = chat(
            settings,
            messages,
            purpose=f"optimizer_r{round_no:03d}_a{att}",
            mock=_mock_llm_output(cfg, parent, round_no),
        )
        resp_name = f"round_{round_no:03d}.response.md" if att == 1 else f"round_{round_no:03d}.response_a{att}.md"
        (cfg.workspace / "packets" / resp_name).write_text(raw, encoding="utf-8")
        files, candidate, parse_errs = _parse_llm_optimizer_output(cfg, parent, raw)
        if files:
            best_files = files
        if candidate:
            best_cand = candidate
        if parse_errs:
            last_errs = parse_errs
        else:
            if staging_dir.exists():
                shutil.rmtree(staging_dir)
            if cfg.version_dir(parent).is_dir():
                shutil.copytree(cfg.version_dir(parent), staging_dir)
            staging_dir.mkdir(parents=True, exist_ok=True)
            for name, text in files.items():
                if name in cfg.target_files:
                    (staging_dir / name).write_text(text.rstrip() + "\n", encoding="utf-8")
            temp_cand = {
                **candidate,
                "version": staging,
                "parent": parent,
                "parent_reason": parent_reason,
                "round": round_no,
                "analysis_run": analysis.run_id,
            }
            expected = next((v for v in (temp_cand.get("expectation") or {}).values() if isinstance(v, dict)), None)
            if expected and not temp_cand.get("predicted_effect"):
                temp_cand["predicted_effect"] = expected
            val_errs = validate_candidate(cfg, parent, staging_dir, temp_cand, lineage)
            if staging_dir.exists():
                shutil.rmtree(staging_dir)
            if not val_errs:
                last_errs = []
                break
            last_errs = val_errs

        if att < inner_attempts:
            print(
                f"[apo-kit] optimizer (llm) 第 {att}/{inner_attempts} 次输出未通过校验，发起多轮自修：{'; '.join(last_errs)}",
                flush=True,
            )
            messages = messages + [
                {"role": "assistant", "content": raw},
                {
                    "role": "user",
                    "content": (
                        "你的上一次输出未通过代码静态校验，具体问题如下：\n"
                        + "\n".join(f"- {e}" for e in last_errs)
                        + "\n\n请针对上述问题立即修正，并重新输出完整的 `<<<PATCH ...>>>`（或 `<<<FILE ...>>>`）与 `<<<CANDIDATE>>>` 块："
                    ),
                },
            ]

    if staging_dir.exists():
        shutil.rmtree(staging_dir)
    if not best_files or any(f not in best_files for f in cfg.target_files):
        raise OptimizerError(
            f"优化器输出缺文件块或 PATCH 未匹配：{'；'.join(last_errs)}（原始输出见 packets/round_{round_no:03d}.response.md）"
        )
    version = version_name(cfg, lineage, round_no, str(best_cand.get("slug") or ""), parent)
    cand_dir = cfg.version_dir(version)
    if cfg.version_dir(parent).is_dir():
        shutil.copytree(cfg.version_dir(parent), cand_dir)
    cand_dir.mkdir(parents=True, exist_ok=True)
    (cand_dir / "candidate.json").unlink(missing_ok=True)
    for name, text in best_files.items():
        if name in cfg.target_files:
            (cand_dir / name).write_text(text.rstrip() + "\n", encoding="utf-8")
    return version, best_cand


def _run_command_backend(
    cfg: Config,
    lineage: Lineage,
    analysis: RunContext,
    round_no: int,
    parent: str,
    parent_reason: str | None,
    feedback: str | None,
) -> tuple[str, dict[str, Any]]:
    """通过无工具（tools 为空）的 command 后端（如 cursor-agent --mode ask --allowed-tools ""）执行优化：
    Agent 仅读取 stdin 内联优化包并直接向 stdout 输出 <<<PATCH>>>/<<<FILE>>> 与 <<<CANDIDATE>>> 文本，
    由 Python 负责解析、落盘与静态校验闭环。
    """
    from .agent import call_agent

    packet = build_packet(
        cfg,
        lineage,
        analysis,
        round_no=round_no,
        parent=parent,
        candidate_dir=None,
        parent_reason=parent_reason,
        feedback=feedback,
    )
    inner_attempts = max(1, int(cfg.section("optimizer").get("llm_inner_attempts") or 3))
    staging = version_name(cfg, lineage, round_no, "cmd_staging", parent)
    staging_dir = cfg.version_dir(staging)
    best_files: dict[str, str] = {}
    best_cand: dict[str, Any] = {}
    last_errs: list[str] = []
    cur_user = packet["user"]

    for att in range(1, inner_attempts + 1):
        raw = call_agent(
            cfg,
            "optimizer",
            system=packet["system"],
            user=cur_user,
            log_stem=f"optimizer_r{round_no:03d}_a{att}",
            mock=_mock_llm_output(cfg, parent, round_no),
            max_attempts=2,
        )
        resp_name = f"round_{round_no:03d}.response.md" if att == 1 else f"round_{round_no:03d}.response_a{att}.md"
        (cfg.workspace / "packets" / resp_name).write_text(raw, encoding="utf-8")
        files, candidate, parse_errs = _parse_llm_optimizer_output(cfg, parent, raw)
        if files:
            best_files = files
        if candidate:
            best_cand = candidate
        if parse_errs:
            last_errs = parse_errs
        else:
            if staging_dir.exists():
                shutil.rmtree(staging_dir)
            if cfg.version_dir(parent).is_dir():
                shutil.copytree(cfg.version_dir(parent), staging_dir)
            staging_dir.mkdir(parents=True, exist_ok=True)
            for name, text in files.items():
                if name in cfg.target_files:
                    (staging_dir / name).write_text(text.rstrip() + "\n", encoding="utf-8")
            temp_cand = {
                **candidate,
                "version": staging,
                "parent": parent,
                "parent_reason": parent_reason,
                "round": round_no,
                "analysis_run": analysis.run_id,
            }
            expected = next((v for v in (temp_cand.get("expectation") or {}).values() if isinstance(v, dict)), None)
            if expected and not temp_cand.get("predicted_effect"):
                temp_cand["predicted_effect"] = expected
            val_errs = validate_candidate(cfg, parent, staging_dir, temp_cand, lineage)
            if staging_dir.exists():
                shutil.rmtree(staging_dir)
            if not val_errs:
                last_errs = []
                break
            last_errs = val_errs

        if att < inner_attempts:
            print(
                f"[apo-kit] optimizer (command/toolless) 第 {att}/{inner_attempts} 次输出未通过校验，发起自修：{'; '.join(last_errs)}",
                flush=True,
            )
            last_patch_idx = max(raw.rfind("<<<PATCH"), raw.rfind("<<<FILE"))
            clean_raw = raw[last_patch_idx:] if last_patch_idx > 0 else raw
            base_user_for_retry = packet["user"]
            cur_user = (
                base_user_for_retry
                + "\n\n---\n\n## 你上一轮的输出\n\n"
                + clean_raw
                + "\n\n---\n\n## 代码静态校验反馈（请立即修正）\n\n"
                + "你的上一次输出未通过代码静态校验，具体问题如下：\n"
                + "\n".join(f"- {e}" for e in last_errs)
                + "\n\n请针对上述问题立即修正，并重新直接输出完整的 `<<<PATCH ...>>>`（或 `<<<FILE ...>>>`）与 `<<<CANDIDATE>>>` 文本块（严禁调用任何工具）："
            )

    if staging_dir.exists():
        shutil.rmtree(staging_dir)
    if not best_files or any(f not in best_files for f in cfg.target_files):
        raise OptimizerError(
            f"优化器输出缺文件块或 PATCH 未匹配：{'；'.join(last_errs)}（原始输出见 packets/round_{round_no:03d}.response.md）"
        )
    version = version_name(cfg, lineage, round_no, str(best_cand.get("slug") or ""), parent)
    cand_dir = cfg.version_dir(version)
    if cfg.version_dir(parent).is_dir():
        shutil.copytree(cfg.version_dir(parent), cand_dir)
    cand_dir.mkdir(parents=True, exist_ok=True)
    (cand_dir / "candidate.json").unlink(missing_ok=True)
    for name, text in best_files.items():
        if name in cfg.target_files:
            (cand_dir / name).write_text(text.rstrip() + "\n", encoding="utf-8")
    return version, best_cand


def run_optimizer(
    cfg: Config,
    lineage: Lineage,
    analysis: RunContext,
    *,
    round_no: int,
    parent: str,
    parent_reason: str | None = None,
    feedback: str | None = None,
) -> tuple[str, dict[str, Any]]:
    backend = str(cfg.section("optimizer").get("backend") or "llm")
    if backend == "command":
        version, candidate = _run_command_backend(cfg, lineage, analysis, round_no, parent, parent_reason, feedback)
    elif backend == "llm":
        version, candidate = _run_llm_backend(cfg, lineage, analysis, round_no, parent, parent_reason, feedback)
    else:
        raise OptimizerError(f"未知 optimizer.backend={backend}（llm | command）")
    cand_dir = cfg.version_dir(version)
    candidate = {
        **candidate,
        "version": version,
        "parent": parent,
        "parent_reason": parent_reason,
        "round": round_no,
        "analysis_run": analysis.run_id,
    }
    expected = next((v for v in (candidate.get("expectation") or {}).values() if isinstance(v, dict)), None)
    if expected and not candidate.get("predicted_effect"):
        candidate["predicted_effect"] = expected
    problems = validate_candidate(cfg, parent, cand_dir, candidate, lineage)
    (cand_dir / "candidate.json").write_text(json.dumps(candidate, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if problems:
        rejected = cfg.versions_dir / "_rejected" / version
        k = 2
        while rejected.exists():
            rejected, k = cfg.versions_dir / "_rejected" / f"{version}__{k}", k + 1
        rejected.parent.mkdir(parents=True, exist_ok=True)
        cand_dir.rename(rejected)
        raise OptimizerError(f"候选 `{version}` 不合格（已移到 {rejected}）：" + "；".join(problems))
    (cand_dir / "candidate.json").write_text(json.dumps(candidate, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    lineage.ensure(version, parent=parent, status="candidate", candidate=candidate)
    lineage.save()
    return version, candidate
