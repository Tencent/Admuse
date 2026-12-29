"""统一错误码与返回封套（与 DR 的 E01–E05 对齐）。

为什么单独一个文件
------------------
热点链路各脚本原先各自返回 ``{"ok": False, "message": ...}``，错误类型不可区分：
前端只能把「输入不合法」和「上游挂了」都显示成一句红字。DR 的做法是给每个错误
一个稳定码，前端据此决定「让用户改输入」还是「提示稍后重试」。

成功::

    {"ok": true, "data": {...}}

失败::

    {"ok": false, "code": "E01", "message": "...", "detail": {...}}
"""
from __future__ import annotations

from typing import Any

E01 = "E01"  # 输入/Schema 不合规 —— 用户可改
E02 = "E02"  # 超白名单 / 越权 —— 用户不可改，需申请
E03 = "E03"  # 样本量不足 —— 数据问题，可补数据
E04 = "E04"  # 上游数据缺失 —— 上游问题，稍后重试
E05 = "E05"  # 超时 / 外部失败 —— 稍后重试

CODE_LABEL = {
    E01: "输入不合规",
    E02: "权限受限",
    E03: "样本不足",
    E04: "数据缺失",
    E05: "外部失败",
}


class DrError(RuntimeError):
    """带错误码的业务异常；脚本内只抛这个，不抛裸异常。"""

    def __init__(self, code: str, message: str, detail: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail or {}

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "ok": False,
            "code": self.code,
            "label": CODE_LABEL.get(self.code, ""),
            "message": self.message,
        }
        if self.detail:
            out["detail"] = self.detail
        return out


def failure(exc: BaseException) -> dict[str, Any]:
    """把任意异常收敛成标准失败封套（脚本入口统一调用）。"""
    if isinstance(exc, DrError):
        return exc.as_dict()
    return {
        "ok": False,
        "code": E05,
        "label": CODE_LABEL[E05],
        "message": f"{type(exc).__name__}: {exc}",
    }
