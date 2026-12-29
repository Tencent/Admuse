"""加载用户插件：`plugins/runner.py:run` 或 `my_pkg.module:func`。

文件路径相对 PROJECT_ROOT（apo.yaml 所在目录），所以项目整个目录搬到别的机器照样能加载。
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import sys
import threading
from pathlib import Path
from typing import Any, Callable


class PluginError(Exception):
    pass


_PLUGIN_LOCK = threading.Lock()


def load_callable(spec: str, root: Path) -> Callable[..., Any]:
    if not spec or ":" not in spec:
        raise PluginError(f"插件写法是 `文件.py:函数` 或 `模块:函数`，收到 {spec!r}")
    target, func_name = spec.rsplit(":", 1)
    if target.endswith(".py") or "/" in target or "\\" in target:
        path = Path(target).expanduser()
        if not path.is_absolute():
            path = (root / path).resolve()
        if not path.is_file():
            raise PluginError(f"插件文件不存在：{path}")
        mod_name = "apo_plugin_" + hashlib.md5(str(path).encode()).hexdigest()[:10]
        with _PLUGIN_LOCK:
            module = sys.modules.get(mod_name)
            if module is None:
                if str(path.parent) not in sys.path:
                    sys.path.insert(0, str(path.parent))
                loader_spec = importlib.util.spec_from_file_location(mod_name, path)
                if loader_spec is None or loader_spec.loader is None:
                    raise PluginError(f"无法加载插件 {path}")
                module = importlib.util.module_from_spec(loader_spec)
                sys.modules[mod_name] = module
                loader_spec.loader.exec_module(module)
    else:
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        module = importlib.import_module(target)
    func = getattr(module, func_name, None)
    if not callable(func):
        raise PluginError(f"{target} 里没有可调用的 {func_name}")
    return func
