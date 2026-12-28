"""Skill 发现器 · 扫 skills/ 目录读 SKILL.md frontmatter + 正文。

对标 tcs `BuiltinSkillRegistryService` + `AgentManifestSkill`：
  - frontmatter 字段：name / description / scope / media（可选）
  - 正文：Markdown，作为 system prompt 片段（append-system-prompt）追加
  - 工具不再由 SKILL.md 声明：平台工具（read/write/bash/image_generate…）常驻，
    业务能力放 `skills/<slug>/scripts/`，由平台工具 `run_skill_script` 执行。
  - `media: image|video` 标记脚本型媒体 skill，执行前会弹确认卡。

旧的 `tools:` / `allowed-tools:` frontmatter 已废弃，会被忽略并打印 warning。
"""
from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from server.agent.manifest import SkillRef
from server.config import SKILLS_DIR

logger = logging.getLogger("adcreativebuddy.skills")


@dataclass
class SkillDefinition:
    name: str
    description: str
    scope: str = "project"
    # 生图/生视频类脚本型 skill：执行前弹确认卡。空=普通 skill。
    media: str = ""
    # 归属的工作台（frontmatter `studio:`）；目前只支持 image（图片制作）。
    studio: str = ""
    # 可执行脚本入口声明（frontmatter `entry-scripts:`）。
    # None=未声明（scripts/ 下全部非测试脚本可执行）；list=只允许其中的脚本。
    entry_scripts: list[str] | None = None
    # 需要弹确认卡的脚本清单（frontmatter `media-scripts:`）。
    # None=未声明（media: image|video 时该 skill 所有脚本都弹卡，旧行为）；
    # list=只对清单内脚本弹卡（空列表 = 脚本全不弹，生图确认交给 image_generate 工具级确认）。
    media_scripts: list[str] | None = None
    allowed_tools: list[str] = field(default_factory=list)      # 兼容字段，已不解析
    tools: list[dict[str, Any]] = field(default_factory=list)   # 兼容字段，已不解析
    system_prompt_fragment: str = ""                             # SKILL.md 正文
    path: Path | None = None

    def as_skill_ref(self) -> SkillRef:
        return SkillRef(name=self.name, description=self.description, scope=self.scope)


# ── 脚本入口治理（对标 tcs guard-skill-dir 的「已审核固定入口」）─────

_SCRIPT_SUFFIXES = (".py", ".js", ".mjs", ".cjs")
_TEST_STEM_RE = re.compile(r"^(test_.+|.+_test|selftest.*)$")


def _is_test_script(name: str) -> bool:
    """test_*.py / *_test.py / selftest*.py / *.test.mjs 一律不算可执行入口。"""
    if ".test." in name:
        return True
    return bool(_TEST_STEM_RE.match(Path(name).stem))


def _opt_str_list(raw: Any) -> list[str] | None:
    """frontmatter 列表字段：None=未声明；否则转干净字符串列表（允许空列表）。"""
    if raw is None:
        return None
    if isinstance(raw, str):
        items = [p.strip() for p in raw.split(",")]
    elif isinstance(raw, list):
        items = [str(p).strip() for p in raw]
    else:
        return None
    return [p for p in items if p]


_SCRIPTS_CACHE: dict[str, tuple[float, list[str]]] = {}
_SCRIPTS_CACHE_TTL = 120.0


def executable_scripts(skill: SkillDefinition) -> list[str]:
    """该 skill 可被 run_skill_script 执行的脚本（相对 scripts/ 的路径）。

    先剔除测试脚本；entry_scripts 声明后只保留声明项（tcs 精确白名单的对齐）。
    网络盘上 rglob 一次要几十毫秒（首页/能力市场每次都调），所以按 skill 做 30s 缓存。
    """
    if not skill.path:
        return []
    cache_key = str(skill.path)
    now = time.time()
    hit = _SCRIPTS_CACHE.get(cache_key)
    if hit and now - hit[0] < _SCRIPTS_CACHE_TTL:
        return hit[1]
    found_list = _executable_scripts_uncached(skill)
    _SCRIPTS_CACHE[cache_key] = (now, found_list)
    return found_list


def _executable_scripts_uncached(skill: SkillDefinition) -> list[str]:
    if not skill.path:
        return []
    scripts_dir = skill.path / "scripts"
    if not scripts_dir.is_dir():
        return []
    try:
        found = sorted(
            str(p.relative_to(scripts_dir))
            for p in scripts_dir.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts
            and p.suffix.lower() in _SCRIPT_SUFFIXES
        )
    except Exception:
        return []
    found = [s for s in found if not _is_test_script(s)]
    if skill.entry_scripts is not None:
        declared = set(skill.entry_scripts)
        found = [s for s in found if s in declared]
    return found


def is_executable_script(skill: SkillDefinition, script_name: str) -> bool:
    return script_name in executable_scripts(skill)


# ── frontmatter 解析（支持简单嵌套、列表、JSON 对象）─────────

_FM_START = re.compile(r"^---\s*$")


def _parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """切出 frontmatter 字典 + 正文；frontmatter 不存在时返回空字典 + 全文作为正文。"""
    lines = text.splitlines()
    if not lines or not _FM_START.match(lines[0]):
        return {}, text
    end = -1
    for i in range(1, len(lines)):
        if _FM_START.match(lines[i]):
            end = i
            break
    if end == -1:
        return {}, text
    block = "\n".join(lines[1:end])
    body = "\n".join(lines[end + 1:]).strip()
    try:
        import yaml  # 可选依赖
        fm = yaml.safe_load(block) or {}
        if not isinstance(fm, dict):
            fm = {}
    except Exception:
        fm = _naive_yaml(block)
    return fm, body


def _naive_yaml(block: str) -> dict[str, Any]:
    """pyyaml 不可用时的降级：顶层 key: value / key: [a,b] / 单层列表。"""
    out: dict[str, Any] = {}
    cur_key: str | None = None
    cur_list: list[str] | None = None
    for raw in block.splitlines():
        line = raw.rstrip()
        if not line.strip() or line.strip().startswith("#"):
            continue
        if line.startswith(("  - ", "\t- ", "- ")):
            val = line.lstrip(" \t-").strip().strip("'\"")
            if cur_list is None:
                cur_list = []
            cur_list.append(val)
            if cur_key:
                out[cur_key] = cur_list
            continue
        if ":" not in line:
            continue
        if cur_key and cur_list is not None:
            out[cur_key] = cur_list
            cur_list = None
        key, _, value = line.partition(":")
        key = key.strip()
        value = value.strip()
        if not value:
            cur_key, cur_list = key, []
            continue
        if value.startswith("[") and value.endswith("]"):
            inner = value[1:-1]
            parts = [p.strip().strip("'\"") for p in inner.split(",") if p.strip()]
            out[key] = parts
            cur_key, cur_list = None, None
            continue
        out[key] = value.strip("'\"")
        cur_key, cur_list = None, None
    if cur_key and cur_list is not None:
        out[cur_key] = cur_list
    return out


# ── 发现 ──────────────────────────────────────────────────

_SKILLS_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}
_SKILLS_CACHE_TTL = 120.0    # 秒：仓库在网络盘上，逐个读 SKILL.md 约 150ms+（CLI 每轮直读磁盘，不受影响）
_SKILLS_CACHE_LOCK = threading.Lock()


def load_skills() -> list[SkillDefinition]:
    """扫描 .codebuddy/skills 并解析 frontmatter（30s TTL 缓存）。

    仓库在网络盘（/group/…）上时，逐个读 SKILL.md + listdir scripts/ 要上百毫秒；
    首页/能力市场每次都调它，所以做短 TTL 缓存。技能包变更最迟 30s 生效
    （CLI 侧 Skill 工具是每轮直接从磁盘读，不受影响）。
    """
    now = time.time()
    with _SKILLS_CACHE_LOCK:
        if _SKILLS_CACHE["data"] is not None and now - _SKILLS_CACHE["ts"] < _SKILLS_CACHE_TTL:
            return _SKILLS_CACHE["data"]
    skills = _load_skills_uncached()
    with _SKILLS_CACHE_LOCK:
        _SKILLS_CACHE.update(ts=time.time(), data=skills)
    return skills


def _load_skills_uncached() -> list[SkillDefinition]:
    skills: list[SkillDefinition] = []
    seen_names: set[str] = set()
    if not SKILLS_DIR.is_dir():
        logger.warning("skills_dir_missing · %s", SKILLS_DIR)
        return skills

    for entry in sorted(SKILLS_DIR.iterdir()):
        if not entry.is_dir():
            continue
        # 备份/临时目录（xxx.bak_20261126 / xxx.old / .xxx）不是有效 skill：
        # 直接跳过，避免同名 skill 被重复加载或覆盖正式版本。
        if (entry.name.startswith(".") or ".bak" in entry.name
                or entry.name.endswith(("~", ".old", ".orig"))):
            logger.info("skill.skip_backup_dir · %s", entry)
            continue
        skill_md = entry / "SKILL.md"
        if not skill_md.is_file():
            continue
        try:
            text = skill_md.read_text(encoding="utf-8")
            fm, body = _parse_frontmatter(text)
        except Exception as exc:
            logger.warning("skill_parse_fail · path=%s err=%s", skill_md, exc)
            continue
        name = fm.get("name") or entry.name
        if name != entry.name:
            # AGS 按目录名打包/执行；name 与目录不一致的技能无法被 allowed_skills 命中。
            # 为保证能力市场只展示真实可用的技能，直接跳过并告警。
            logger.warning("skill.name_dir_mismatch · name=%s dir=%s 已忽略"
                           "（frontmatter name 必须等于目录名）", name, entry.name)
            continue
        if name in seen_names:
            logger.warning("skill.duplicate_name · name=%s path=%s 已忽略（保留先加载的）",
                           name, entry)
            continue
        seen_names.add(name)
        description = fm.get("description") or ""
        scope = fm.get("scope") or "project"
        media = str(fm.get("media") or "").strip().lower()
        if media not in ("", "image", "video"):
            logger.warning("skill.media_invalid · name=%s media=%r", name, media)
            media = ""
        studio = str(fm.get("studio") or "").strip().lower()
        if studio not in ("", "image"):
            logger.warning("skill.studio_invalid · name=%s studio=%r", name, studio)
            studio = ""
        # 旧版 frontmatter（tools/allowed-tools）已废弃：工具由平台工具 + scripts/ 提供
        if fm.get("tools") or fm.get("allowed-tools") or fm.get("allowed_tools"):
            logger.warning(
                "skill.deprecated_frontmatter · name=%s 仍声明 tools/allowed-tools，"
                "已忽略；请改成 scripts/ + run_skill_script", name)
        skills.append(SkillDefinition(
            name=name, description=description, scope=scope, media=media,
            studio=studio,
            entry_scripts=_opt_str_list(fm.get("entry-scripts")),
            media_scripts=_opt_str_list(fm.get("media-scripts")),
            system_prompt_fragment=body, path=entry,
        ))
        logger.info("skill.loaded · name=%s media=%s studio=%s desc=%s",
                    name, media or "-", studio or "-", description[:80])

    return skills


def load_skill_refs() -> list[SkillRef]:
    """向后兼容原调用者（chat.create_session 等）。"""
    return [s.as_skill_ref() for s in load_skills()]
