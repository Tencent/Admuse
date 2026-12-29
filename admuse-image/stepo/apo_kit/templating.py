"""两种占位符：

- `{{slot}}`：通用 system prompt 里的任务槽位（task / metrics / ...），缺槽报错。
- `{name}`：命令行与路径模板（{run_dir} / {case_id} ...），只替换已知键，其余原样保留，
  所以命令里写 JSON 花括号也不会被吞。
"""

from __future__ import annotations

import re
from typing import Any, Mapping

_SLOT = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


class TemplateError(Exception):
    pass


def render_slots(text: str, values: Mapping[str, Any], *, strict: bool = True) -> str:
    missing: list[str] = []

    def sub(match: re.Match[str]) -> str:
        key = match.group(1)
        if key in values:
            value = values[key]
            return "" if value is None else str(value)
        missing.append(key)
        return match.group(0)

    out = _SLOT.sub(sub, text)
    if strict and missing:
        raise TemplateError(f"模板缺槽位：{sorted(set(missing))}")
    return out


def fill(template: str, values: Mapping[str, Any]) -> str:
    def sub(match: re.Match[str]) -> str:
        key = match.group(1)
        if key in values and values[key] is not None:
            return str(values[key])
        return match.group(0)

    return _PLACEHOLDER.sub(sub, template)


def unfilled(text: str) -> list[str]:
    return sorted(set(_PLACEHOLDER.findall(text)))
