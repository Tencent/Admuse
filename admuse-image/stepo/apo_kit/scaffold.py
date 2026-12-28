"""`apo-kit init`：把内置模板拷成一个新项目。"""

from __future__ import annotations

import shutil
from pathlib import Path

TEMPLATE_ROOT = Path(__file__).resolve().parent / "templates"


def available_templates() -> list[str]:
    return sorted(p.name for p in TEMPLATE_ROOT.iterdir() if p.is_dir())


def init_project(target: Path, *, template: str = "blank", force: bool = False) -> Path:
    src = TEMPLATE_ROOT / template
    if not src.is_dir():
        raise SystemExit(f"没有模板 `{template}`，可选：{available_templates()}")
    target = target.expanduser().resolve()
    if target.exists() and any(target.iterdir()) and not force:
        raise SystemExit(f"{target} 非空；加 --force 覆盖同名文件")
    shutil.copytree(src, target, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__", "workspace", "state"))
    for dotted in ("gitignore", "env.example"):
        plain = target / dotted
        if plain.exists():
            plain.rename(target / f".{dotted}")
    return target
