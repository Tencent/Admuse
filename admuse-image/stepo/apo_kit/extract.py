"""轨迹 / 指标文件里取字段用的小表达式。

语法：`字段.字段[键=值].0.字段|过滤器|后续路径`

- `a.b.c`：逐层取 dict 键；列表上写数字取下标。
- `[k=v]`：在列表里取第一个 `str(item[k]) == v` 的元素。
- `*` 或 `[*]`：对列表逐个元素取后续路径，结果是列表。
- `|json`：把字符串按 JSON 解析后继续取。
- 其它过滤器：`|keys` `|values` `|items`（dict → ["键: 值"]） `|len` `|first` `|last` `|str`
  `|truncate:N` `|join:分隔符`。
- 管道后面不是过滤器名时，当作接着取的路径。

取不到返回 None，不抛异常（轨迹缺字段是常态，审查时会显示为空）。
"""

from __future__ import annotations

import json
import re
from typing import Any

_TOKEN = re.compile(r"\[([^\]]*)\]|([^.\[\]]+)")
_FILTERS = {"json", "keys", "len", "first", "last", "str", "truncate", "join", "values", "items"}


def _tokens(path: str) -> list[str]:
    out: list[str] = []
    for match in _TOKEN.finditer(path):
        if match.group(1) is not None:
            out.append("[" + match.group(1) + "]")
        else:
            out.append(match.group(2))
    return out


def _step(obj: Any, token: str) -> Any:
    if obj is None:
        return None
    if token.startswith("[") and token.endswith("]"):
        inner = token[1:-1]
        if "=" in inner and isinstance(obj, list):
            key, want = inner.split("=", 1)
            for item in obj:
                if isinstance(item, dict) and str(item.get(key)) == want:
                    return item
            return None
        token = inner
    if isinstance(obj, dict):
        return obj.get(token)
    if isinstance(obj, list) and re.fullmatch(r"-?\d+", token):
        idx = int(token)
        return obj[idx] if -len(obj) <= idx < len(obj) else None
    return None


def _walk(obj: Any, tokens: list[str]) -> Any:
    for i, token in enumerate(tokens):
        if token in ("*", "[*]"):
            if not isinstance(obj, list):
                return None
            return [_walk(item, tokens[i + 1 :]) for item in obj]
        obj = _step(obj, token)
        if obj is None:
            return None
    return obj


def _apply_filter(value: Any, name: str, arg: str | None) -> Any:
    if name == "json":
        if isinstance(value, str):
            try:
                return json.loads(value)
            except json.JSONDecodeError:
                return None
        return value
    if name == "keys":
        return list(value.keys()) if isinstance(value, dict) else None
    if name == "values":
        return list(value.values()) if isinstance(value, dict) else None
    if name == "items":
        if not isinstance(value, dict):
            return None
        return [f"{k}: {v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}" for k, v in value.items()]
    if name == "len":
        return len(value) if hasattr(value, "__len__") else None
    if name == "first":
        return value[0] if isinstance(value, list) and value else None
    if name == "last":
        return value[-1] if isinstance(value, list) and value else None
    if name == "str":
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    if name == "truncate":
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        limit = int(arg or 2000)
        return text if len(text) <= limit else text[:limit] + f"…（截断，原长 {len(text)}）"
    if name == "join":
        sep = arg if arg is not None else "\n"
        return sep.join(str(x) for x in value) if isinstance(value, list) else value
    return value


def get_path(obj: Any, expr: str) -> Any:
    if expr is None:
        return None
    expr = str(expr).strip()
    if expr in ("", "."):
        return obj
    parts = expr.split("|")
    value = _walk(obj, _tokens(parts[0])) if parts[0].strip() not in ("", ".") else obj
    for part in parts[1:]:
        part = part.strip()
        name, _, arg = part.partition(":")
        if name in _FILTERS:
            value = _apply_filter(value, name, arg if _ else None)
        else:
            value = _walk(value, _tokens(part))
        if value is None:
            return None
    return value


def check_predicate(value: Any, spec: Any) -> bool:
    """判定条件：equals / in / not_in / truthy / regex / gt / lt，可组合（全部满足）。"""
    if spec is None:
        return bool(value)
    if not isinstance(spec, dict):
        return value == spec
    ok = True
    if "equals" in spec:
        ok &= _norm(value) == _norm(spec["equals"])
    if "in" in spec:
        ok &= _norm(value) in [_norm(x) for x in spec["in"]]
    if "not_in" in spec:
        ok &= _norm(value) not in [_norm(x) for x in spec["not_in"]]
    if "truthy" in spec:
        ok &= bool(value) == bool(spec["truthy"])
    if "regex" in spec:
        ok &= value is not None and re.search(str(spec["regex"]), str(value)) is not None
    if "gt" in spec:
        ok &= _num(value) is not None and _num(value) > float(spec["gt"])
    if "gte" in spec:
        ok &= _num(value) is not None and _num(value) >= float(spec["gte"])
    if "lt" in spec:
        ok &= _num(value) is not None and _num(value) < float(spec["lt"])
    if "lte" in spec:
        ok &= _num(value) is not None and _num(value) <= float(spec["lte"])
    return bool(ok)


def _norm(value: Any) -> Any:
    return value.upper() if isinstance(value, str) else value


def _num(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
