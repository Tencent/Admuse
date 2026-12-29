"""只读 catalog 接口。

  GET /api/models      → OpenAI-compatible /v1/models 的分类清单 + 当前默认
  GET /api/skills      → 本仓 skills/ 目录（卡片简介）
  GET /api/skills/{name} → 单个 skill 详情（脚本清单 + SKILL.md 正文）
  GET /api/subagents   → 本仓 subagents/ 目录
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from server.agent.model_catalog import list_models
from server.agent.model_config import load_model_config, role_default
from server.agent.subagent import load_subagents
from server.skills_registry.loader import load_skills

router = APIRouter()


@router.get("/models")
def get_models(refresh: bool = Query(False, description="强制旁路 5min 缓存")) -> dict:
    data = dict(list_models(force_refresh=refresh))
    cfg = load_model_config()
    # 模型偏好集合来自服务端 config/models.json（前端下拉只展示这些）
    data["defaults"] = {
        "llm": role_default("agent"),
        "image": role_default("image"),
        "video": role_default("video"),
        "vision": role_default("vision"),
    }
    data["roles"] = cfg["roles"]
    data["confirm_before_use"] = cfg["confirm_before_use"]
    return data


@router.get("/skills")
def get_skills(sort: str = Query("usage", description="usage=按使用频率 | name=按名称"),
               studio: str = Query("", description="按工作台过滤，如 image")) -> dict:
    """能力市场清单。默认按**使用频率**排序（次数相同按名称），便于把真正常用的
    能力排到前面；`sort=name` 可切回字母序。`studio=image` 过滤图片制作技能。"""
    from server.agent.skill_usage import usage_counts
    from server.skills_registry.loader import executable_scripts

    want_studio = (studio or "").strip().lower()
    skills = [s for s in load_skills()
              if not want_studio or s.studio == want_studio]
    usage = usage_counts()
    rows = [
        {
            "name": s.name,
            "description": s.description,
            "scope": s.scope,
            "media": s.media,
            "studio": s.studio,
            "scripts": executable_scripts(s),
            "usage": int(usage.get(s.name, 0)),
        }
        for s in skills
    ]
    if sort == "name":
        rows.sort(key=lambda r: r["name"])
    else:
        rows.sort(key=lambda r: (-r["usage"], r["name"]))
    return {"skills": rows, "sort": sort}


@router.get("/skills/{name}")
def get_skill_detail(name: str) -> dict:
    """单个 skill 的完整信息（能力市场「更多」详情页用）。

    卡片只展示定长简介；脚本清单 / SKILL.md 正文这类「具体内容」只在详情页返回。
    """
    from server.agent.skill_usage import usage_counts
    from server.skills_registry.loader import executable_scripts, load_skills

    skills = load_skills()
    skill = next((s for s in skills if s.name == name), None)
    if skill is None:
        raise HTTPException(status_code=404, detail=f"skill not found: {name}")
    usage = usage_counts()
    if skill.entry_scripts is not None:
        scripts = list(skill.entry_scripts)
    else:
        # 只列顶层入口脚本（lib/ 之类的内部模块不算能力入口）
        scripts = [s for s in executable_scripts(skill) if "/" not in s]
    return {
        "name": skill.name,
        "description": skill.description,
        "scope": skill.scope,
        "media": skill.media,
        "studio": skill.studio,
        "scripts": scripts,
        "usage": int(usage.get(skill.name, 0)),
        "body": skill.system_prompt_fragment or "",
    }


@router.get("/subagents")
def get_subagents() -> dict:
    subs = load_subagents()
    return {
        "subagents": [
            {
                "name": s.name,
                "description": s.description,
                "model": s.model,
                "tools": s.tools,
            }
            for s in subs
        ],
    }
