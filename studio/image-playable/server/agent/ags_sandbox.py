"""腾讯云 AGS（E2B 兼容协议）沙箱生命周期、文件同步与流式执行管理器。

职责：
  1. 会话级沙箱复用（ensure / touch / destroy / usage）
  2. 沙箱内路径对齐（/workspace、/root/.codebuddy/skills、/workspace/.scripts）
  3. 资产幂等上传（codebuddy-headless.js、CODEBUDDY.md、agents、按 allowed_skills 过滤的 skills）
  4. 流式运行 CLI（返回 subprocess.Popen 兼容句柄，无缝接入 CodeBuddyKernel 解析器）
  5. 跨沙箱文件读写与目录回传（供宿主侧 HTTP MCP 工具、HTML 预览与跨沙箱续聊 transcript 使用）
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import queue
import shlex
import tarfile
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from server.config import (
    REPO_ROOT,
    SKILLS_DIR,
    SUBAGENTS_DIR,
    ags_config,
    ags_transcript_dir,
)

logger = logging.getLogger("adcreativebuddy.ags")

REMOTE_HOME = "/home/user"
REMOTE_CLI_ROOT = "/home/user/adcreativebuddy/cli"
REMOTE_CLI = "/home/user/adcreativebuddy/cli/dist/codebuddy-headless.js"
REMOTE_WORKSPACE = "/workspace"
REMOTE_SKILLS = "/workspace/.codebuddy/skills"
REMOTE_AGENTS = "/workspace/.codebuddy/agents"
REMOTE_SETTINGS = "/workspace/.codebuddy/settings.json"
REMOTE_MCP_JSON = "/workspace/.codebuddy/mcp.json"
REMOTE_CODEBUDDY_MD = "/workspace/CODEBUDDY.md"
REMOTE_ASSETS_HASH = "/home/user/.adcreativebuddy_assets.sha256"
REMOTE_PROJECT_DIR = "/home/user/.codebuddy/projects/workspace"

_SKIP_DIR_NAMES = {".git", "node_modules", "__pycache__", ".pytest_cache", ".venv"}
_MAX_OUTPUT_FILE_BYTES = 100 * 1024 * 1024  # 单产物回传上限 100MB

# 进程内资产包缓存（Stale-While-Revalidate）：
# 避免每次 ensure 或 TTL 到期时在用户请求主路径上同步冷读共享网络盘 300+ skill 文件（曾耗 29~42s）。
# - 缓存命中未过期：直接 0ms 返回；
# - 缓存已过期：立即 0ms 返回旧缓存，并在后台守护线程静默刷新（同一 key 防惊群）；
# - 内存同时保存文件级快照（~33MB），任意 allowed_skills 子集也能 <50ms 组装，不再二次扫共享盘。
_ASSETS_CACHE_LOCK = threading.Lock()
_ASSETS_BUILD_LOCK = threading.Lock()
_ASSETS_CACHE: dict[tuple[str, ...], tuple[float, bytes, str]] = {}
_ASSETS_SNAPSHOT: tuple[float, list[tuple[str, str, bytes, int]]] | None = None
_ASSETS_SNAPSHOT_REFRESHING = False
_ASSETS_CACHE_TTL = float(os.environ.get("AGS_ASSETS_CACHE_TTL", "3600") or "3600")


def _redact(text: Any) -> str:
    s = str(text or "")
    cfg = ags_config()
    for secret in (
        cfg.get("api_key") or "",
        os.environ.get("E2B_API_KEY") or "",
        os.environ.get("TOKENHUB_API_KEY") or "",
        os.environ.get("OPENAI_API_KEY") or "",
        os.environ.get("CODEBUDDY_API_KEY") or "",
    ):
        if secret and len(secret) >= 8:
            s = s.replace(secret, "[redacted]")
    return s


def _load_e2b_sandbox():
    """懒加载 e2b.Sandbox，并注入 NO_PROXY / E2B_* 环境变量。"""
    cfg = ags_config()
    if cfg["domain"]:
        os.environ["E2B_DOMAIN"] = cfg["domain"]
    if cfg["api_key"]:
        os.environ["E2B_API_KEY"] = cfg["api_key"]
    no_proxy = os.environ.get("NO_PROXY") or ""
    needed = ("*.tencentags.com", "*.tencentyun.com", "127.0.0.1", "localhost")
    parts = [p.strip() for p in no_proxy.split(",") if p.strip()]
    for item in needed:
        if item not in parts:
            parts.append(item)
    merged = ",".join(parts)
    os.environ["NO_PROXY"] = merged
    os.environ["no_proxy"] = merged

    import e2b.envd.rpc as rpc
    rpc.default_username = "user"
    from e2b import Sandbox
    return Sandbox


@dataclass
class EnsureResult:
    sandbox_id: str
    reused: bool
    cli_uploaded: bool
    assets_synced: bool
    transcript_restored: bool
    cli_version: str = ""
    prewarmed: bool = False


class _LineQueueReader:
    """支持 `for line in proc.stdout:` 的阻塞行流。"""

    def __init__(self, q: queue.Queue[str | None]) -> None:
        self._q = q
        self._eof = False

    def __iter__(self):
        return self

    def __next__(self) -> str:
        if self._eof:
            raise StopIteration
        item = self._q.get()
        if item is None:
            self._eof = True
            raise StopIteration
        return item

    def close(self) -> None:
        self._eof = True


class AgsProcessHandle:
    """subprocess.Popen 兼容句柄，包装 AGS 后台命令流。"""

    def __init__(self, sbx: Any, cmd_handle: Any) -> None:
        self._sbx = sbx
        self._handle = cmd_handle
        self._stdout_q: queue.Queue[str | None] = queue.Queue()
        self._stderr_q: queue.Queue[str | None] = queue.Queue()
        self.stdout = _LineQueueReader(self._stdout_q)
        self.stderr = _LineQueueReader(self._stderr_q)
        self.pid: int = int(getattr(cmd_handle, "pid", 0) or 0)
        self._done = threading.Event()
        self._returncode: int | None = None
        self._killed = False
        self._thread = threading.Thread(target=self._pump, daemon=True)
        self._thread.start()

    def _pump(self) -> None:
        out_buf = ""
        err_buf = ""
        try:
            for stdout_chunk, stderr_chunk, _pty in self._handle:
                if stdout_chunk:
                    out_buf += stdout_chunk
                    while "\n" in out_buf:
                        line, out_buf = out_buf.split("\n", 1)
                        self._stdout_q.put(line + "\n")
                if stderr_chunk:
                    err_buf += stderr_chunk
                    while "\n" in err_buf:
                        line, err_buf = err_buf.split("\n", 1)
                        self._stderr_q.put(line + "\n")
        except Exception as exc:
            if not self._killed:
                self._stderr_q.put(f"[ags stream error] {_redact(exc)}\n")
        finally:
            if out_buf:
                self._stdout_q.put(out_buf)
            if err_buf:
                self._stderr_q.put(err_buf)
            result = getattr(self._handle, "_result", None)
            if result is not None and getattr(result, "exit_code", None) is not None:
                self._returncode = int(result.exit_code)
            else:
                self._returncode = -9 if self._killed else 0
            self._stdout_q.put(None)
            self._stderr_q.put(None)
            self._done.set()

    def poll(self) -> int | None:
        return self._returncode if self._done.is_set() else None

    def wait(self, timeout: float | None = None) -> int:
        if not self._done.wait(timeout=timeout):
            import subprocess
            raise subprocess.TimeoutExpired(cmd="ags-cli", timeout=timeout or 0)
        return int(self._returncode or 0)

    def kill(self) -> None:
        self._killed = True
        try:
            if self.pid:
                self._sbx.commands.kill(self.pid)
        except Exception as exc:
            logger.debug("ags.kill_ignore · pid=%s · %s", self.pid, _redact(exc))

    def terminate(self) -> None:
        self.kill()

    @property
    def returncode(self) -> int | None:
        return self._returncode


def _read_assets_snapshot_from_disk() -> list[tuple[str, str, bytes, int]]:
    """从磁盘扫描全量静态资产，返回 [(skill_name_or_empty, arcname, data, mode), ...]。"""
    t0 = time.monotonic()
    items: list[tuple[str, str, bytes, int]] = []

    def _add_file(skill_name: str, local: Path, arcname: str) -> None:
        if not local.is_file():
            return
        try:
            data = local.read_bytes()
        except OSError:
            return
        mode = 0o755 if os.access(local, os.X_OK) else 0o644
        items.append((skill_name, arcname, data, mode))

    def _add_dir(skill_name: str, local_root: Path, arc_prefix: str, max_file_bytes: int = 20 * 1024 * 1024) -> None:
        if not local_root.is_dir():
            return
        for p in sorted(local_root.rglob("*")):
            if any(part in _SKIP_DIR_NAMES for part in p.parts):
                continue
            if not p.is_file():
                continue
            try:
                if p.stat().st_size > max_file_bytes:
                    continue
            except OSError:
                continue
            rel = p.relative_to(local_root).as_posix()
            _add_file(skill_name, p, f"{arc_prefix}/{rel}")

    _add_file("", REPO_ROOT / "CODEBUDDY.md", "CODEBUDDY.md")
    _add_file("", REPO_ROOT / ".codebuddy" / "settings.json", ".codebuddy/settings.json")
    _add_dir("", SUBAGENTS_DIR, ".codebuddy/agents")

    # 平台脚本（如 scripts/download.js）放到 /workspace/.scripts
    scripts_dir = REPO_ROOT / "scripts"
    if scripts_dir.is_dir():
        for fname in ("download.js",):
            f = scripts_dir / fname
            if f.is_file():
                _add_file("", f, f".scripts/{fname}")

    if SKILLS_DIR.is_dir():
        for entry in sorted(SKILLS_DIR.iterdir()):
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            _add_dir(entry.name, entry, f".codebuddy/skills/{entry.name}")

    total_bytes = sum(len(x[2]) for x in items)
    logger.info("ags.assets_snapshot · files=%d bytes=%d elapsed=%.2fs",
                len(items), total_bytes, time.monotonic() - t0)
    return items


def _get_assets_snapshot(*, force: bool = False) -> list[tuple[str, str, bytes, int]]:
    """获取全量静态资产内存快照（Stale-While-Revalidate，避免用户侧等待共享盘 IO）。"""
    global _ASSETS_SNAPSHOT, _ASSETS_SNAPSHOT_REFRESHING
    now = time.monotonic()
    if not force:
        with _ASSETS_CACHE_LOCK:
            snap = _ASSETS_SNAPSHOT
            if snap is not None:
                if (now - snap[0]) >= _ASSETS_CACHE_TTL and not _ASSETS_SNAPSHOT_REFRESHING:
                    _ASSETS_SNAPSHOT_REFRESHING = True
                    threading.Thread(
                        target=_refresh_assets_snapshot_bg,
                        name="ags-assets-refresh",
                        daemon=True,
                    ).start()
                return snap[1]

    with _ASSETS_BUILD_LOCK:
        if not force:
            with _ASSETS_CACHE_LOCK:
                if _ASSETS_SNAPSHOT is not None:
                    return _ASSETS_SNAPSHOT[1]
        items = _read_assets_snapshot_from_disk()
        ts = time.monotonic()
        with _ASSETS_CACHE_LOCK:
            _ASSETS_SNAPSHOT = (ts, items)
            _ASSETS_CACHE.clear()
        return items


def _refresh_assets_snapshot_bg() -> None:
    """后台静默刷新磁盘资产快照与默认全量 tar，不阻塞任何在线请求。"""
    global _ASSETS_SNAPSHOT, _ASSETS_SNAPSHOT_REFRESHING
    try:
        items = _read_assets_snapshot_from_disk()
        tar_bytes, digest = _pack_tar_from_snapshot(items, [])
        ts = time.monotonic()
        with _ASSETS_CACHE_LOCK:
            _ASSETS_SNAPSHOT = (ts, items)
            _ASSETS_CACHE.clear()
            _ASSETS_CACHE[()] = (ts, tar_bytes, digest)
    except Exception as exc:
        logger.warning("ags.assets_bg_refresh_fail · %s", _redact(exc))
    finally:
        with _ASSETS_CACHE_LOCK:
            _ASSETS_SNAPSHOT_REFRESHING = False


def _pack_tar_from_snapshot(
    items: list[tuple[str, str, bytes, int]],
    allowed: list[str],
) -> tuple[bytes, str]:
    """从内存文件快照纯内存拼装无压缩 tar + sha256（通常 <50ms）。"""
    t0 = time.monotonic()
    allowed_set = set(allowed)
    hasher = hashlib.sha256()
    hasher.update(json.dumps(allowed, ensure_ascii=False).encode())

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for skill_name, arcname, data, mode in items:
            if skill_name and allowed_set and skill_name not in allowed_set:
                continue
            hasher.update(arcname.encode())
            hasher.update(hashlib.sha256(data).digest())
            info = tarfile.TarInfo(name=arcname)
            info.size = len(data)
            info.mode = mode
            tf.addfile(info, io.BytesIO(data))

    tar_bytes = buf.getvalue()
    digest = hasher.hexdigest()[:16]
    logger.info("ags.assets_pack · allow=%s bytes=%d hash=%s elapsed=%.2fs",
                allowed or "(all)", len(tar_bytes), digest, time.monotonic() - t0)
    return tar_bytes, digest


def _build_assets_tar(allowed_skills: list[str] | None, *, force: bool = False) -> tuple[bytes, str]:
    """把 CODEBUDDY.md、.codebuddy/agents、settings.json、受权 skills 打包成 tar + hash。

    特性：
      - 无压缩 tar（mode="w"），避免对 27MB 已压缩 PNG 重复 gzip 浪费 CPU；
      - Stale-While-Revalidate：缓存过期后立刻 0ms 返回旧值，后台线程静默刷新；
      - 内存文件快照：任意 allowed_skills 子集均纯内存拼包（<50ms），绝不二次冷读共享盘。
    """
    global _ASSETS_SNAPSHOT_REFRESHING
    allowed = sorted({s.strip() for s in (allowed_skills or []) if s and s.strip()})
    cache_key = tuple(allowed)
    now = time.monotonic()
    if not force:
        with _ASSETS_CACHE_LOCK:
            cached = _ASSETS_CACHE.get(cache_key)
            if cached is not None:
                if (now - cached[0]) >= _ASSETS_CACHE_TTL and not _ASSETS_SNAPSHOT_REFRESHING:
                    _ASSETS_SNAPSHOT_REFRESHING = True
                    threading.Thread(
                        target=_refresh_assets_snapshot_bg,
                        name="ags-assets-refresh",
                        daemon=True,
                    ).start()
                return cached[1], cached[2]

    items = _get_assets_snapshot(force=force)
    tar_bytes, digest = _pack_tar_from_snapshot(items, allowed)
    with _ASSETS_CACHE_LOCK:
        _ASSETS_CACHE[cache_key] = (time.monotonic(), tar_bytes, digest)
    return tar_bytes, digest


def normalize_sandbox_path(path: str, default_root: str = REMOTE_WORKSPACE) -> str:
    """将 /workspace/**、/tmp/** 或相对路径规整为沙箱内绝对路径，防 .. 越界。"""
    raw = (path or "").strip()
    if not raw or raw == ".":
        return default_root
    if raw == "/workspace" or raw.startswith("/workspace/"):
        base = REMOTE_WORKSPACE
        rel = raw[len("/workspace"):].lstrip("/")
    elif raw == "/tmp" or raw.startswith("/tmp/"):
        base = "/tmp"
        rel = raw[len("/tmp"):].lstrip("/")
    elif raw.startswith("/"):
        raise ValueError(f"不允许访问沙箱外路径：{raw}")
    else:
        base = default_root
        rel = raw
    parts: list[str] = []
    for seg in rel.split("/"):
        if not seg or seg == ".":
            continue
        if seg == "..":
            if not parts:
                raise ValueError(f"路径越界：{raw}")
            parts.pop()
        else:
            parts.append(seg)
    return base if not parts else f"{base}/{'/'.join(parts)}"


class AgsSandboxManager:
    """线程安全的 AGS 沙箱管理器。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._session_locks: dict[str, threading.Lock] = {}
        # 进程内快速状态缓存：避免复用沙箱时重复检查 CLI / 资产 hash / 运行时 env
        self._session_sbx: dict[str, str] = {}
        self._cli_ready_sbx: set[str] = set()
        self._assets_hash_sbx: dict[str, str] = {}
        self._sbx_env: dict[str, dict[str, str]] = {}
        # 后台 prewarm 刚建好、尚未被首条真实消息认领的沙箱，避免首轮误报「复用」
        self._prewarmed_unclaimed: set[str] = set()

    def warmup_assets_cache(self) -> None:
        """启动时预热全量 skills 资产包进内存，避免首个会话冷读共享网络盘。"""
        try:
            _build_assets_tar(None)
        except Exception as exc:
            logger.warning("ags.assets_warmup_fail · %s", _redact(exc))

    def _lock_for(self, session_id: str) -> threading.Lock:
        with self._lock:
            lk = self._session_locks.get(session_id)
            if lk is None:
                lk = threading.Lock()
                self._session_locks[session_id] = lk
            return lk

    def _connect(self, sandbox_id: str, timeout: int | None = None) -> Any:
        Sandbox = _load_e2b_sandbox()
        cfg = ags_config()
        t = timeout if timeout is not None else cfg["timeout"]
        return Sandbox.connect(
            sandbox_id,
            timeout=t,
            api_key=cfg["api_key"],
            domain=cfg["domain"],
        )

    def _init_layout(self, sbx: Any) -> None:
        """初始化 /workspace、/root/.codebuddy/skills 软链与基础目录结构。"""
        cmd = (
            "sudo mkdir -p /workspace/outputs /workspace/work /workspace/downloads /workspace/tmp "
            "/workspace/.codebuddy /root/.codebuddy /home/user/.codebuddy/projects/workspace "
            "/home/user/adcreativebuddy/cli/dist && "
            "sudo chown -R user:user /workspace /home/user/adcreativebuddy /home/user/.codebuddy && "
            "sudo ln -sfn /workspace/.codebuddy/skills /root/.codebuddy/skills"
        )
        res = sbx.commands.run(cmd, timeout=30, user="user")
        if res.exit_code != 0:
            raise RuntimeError(f"初始化沙箱目录失败：{(res.stderr or res.stdout).strip()}")

    def _detect_runtime_env(self, sbx: Any) -> dict[str, str]:
        """探测沙箱内定制镜像预置的工具链路径并缓存。

        AGS envd 拉起子进程时会重置环境变量，不会自动透传 Dockerfile ENV，
        因此在 ensure 阶段探测一次真实存在的路径，由 run_cli_stream / run_command 自动注入。
        """
        cached = self._sbx_env.get(sbx.sandbox_id)
        if cached is not None:
            return cached
        probe_cmd = (
            "[ -d /usr/lib/node_modules ] && echo 'NODE_PATH=/usr/lib/node_modules'; "
            "[ -d /opt/ms-playwright ] && echo 'PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright'; "
            "[ -d /opt/models/rembg ] && echo 'U2NET_HOME=/opt/models/rembg'; "
            "[ -f /opt/models/rembg/u2net.onnx ] && echo 'ASSET_REMBG_MODEL_PATH=/opt/models/rembg/u2net.onnx'; "
            "[ -d /usr/lib/node_modules/gltf-validator ] && echo 'ASSET_GLTF_VALIDATOR=/usr/lib/node_modules/gltf-validator'; "
            "[ -x /usr/bin/ffprobe ] && echo 'FFPROBE_BIN=/usr/bin/ffprobe'; "
            "[ -x /usr/bin/blender ] && echo 'ASSET_BLENDER_PATH=/usr/bin/blender'; "
            "[ -d /usr/lib/jvm/default-java ] && echo 'JAVA_HOME=/usr/lib/jvm/default-java'; "
            "true"
        )
        detected: dict[str, str] = {}
        try:
            res = sbx.commands.run(probe_cmd, timeout=15, user="user")
            for line in (res.stdout or "").splitlines():
                if "=" in line:
                    k, _, v = line.partition("=")
                    k, v = k.strip(), v.strip()
                    if k and v:
                        detected[k] = v
        except Exception as exc:
            logger.warning("ags.detect_env_fail · sbx=%s · %s", sbx.sandbox_id, _redact(exc))
        self._sbx_env[sbx.sandbox_id] = detected
        return detected

    def _upload_cli(self, sbx: Any, cli_bundle: str) -> bool:
        if sbx.sandbox_id in self._cli_ready_sbx:
            return False
        local = Path(cli_bundle) if cli_bundle else None
        has_local = bool(local and local.is_file())
        probe = sbx.commands.run(
            f"wc -c < {shlex.quote(REMOTE_CLI)} 2>/dev/null || echo 0",
            cwd=REMOTE_HOME,
            timeout=20,
            user="user",
        )
        remote_size_raw = (probe.stdout or "0").strip().split()[-1]
        try:
            remote_size = int(remote_size_raw)
        except ValueError:
            remote_size = 0

        if not has_local:
            # 宿主机没有本地 bundle（跨机器部署场景）：直接复用定制镜像里预装的 CLI
            if remote_size > 0:
                self._cli_ready_sbx.add(sbx.sandbox_id)
                return False
            raise RuntimeError(
                "沙箱内未预装 CodeBuddy CLI 且宿主机缺少 AGS_CLI_BUNDLE；"
                "请使用预装 CLI 的定制 AGS 模板或设置 AGS_CLI_BUNDLE"
            )

        assert local is not None
        size = local.stat().st_size
        if remote_size == size:
            self._cli_ready_sbx.add(sbx.sandbox_id)
            return False
        t0 = time.monotonic()
        with local.open("rb") as fh:
            sbx.files.write(REMOTE_CLI, fh, user="user", request_timeout=180, gzip=True)
        # 若同级存在 package.json / product*.json 也一并上传
        cli_root = local.parent.parent
        for extra in [*cli_root.glob("product*.json"), cli_root / "package.json"]:
            if extra.is_file():
                sbx.files.write(
                    f"{REMOTE_CLI_ROOT}/{extra.name}",
                    extra.read_bytes(),
                    user="user",
                    request_timeout=30,
                )
        self._cli_ready_sbx.add(sbx.sandbox_id)
        logger.info("ags.cli_uploaded · sbx=%s size=%d elapsed=%.2fs",
                    sbx.sandbox_id, size, time.monotonic() - t0)
        return True

    def _sync_assets(self, sbx: Any, allowed_skills: list[str] | None) -> bool:
        tar_bytes, digest = _build_assets_tar(allowed_skills)
        if self._assets_hash_sbx.get(sbx.sandbox_id) == digest:
            return False
        probe = sbx.commands.run(
            f"cat {shlex.quote(REMOTE_ASSETS_HASH)} 2>/dev/null || true",
            timeout=15,
            user="user",
        )
        if (probe.stdout or "").strip() == digest:
            self._assets_hash_sbx[sbx.sandbox_id] = digest
            return False
        t0 = time.monotonic()
        tmp_tar = "/tmp/.adcreativebuddy_assets.tar"
        sbx.files.write(tmp_tar, tar_bytes, user="user", request_timeout=120)
        # 清理旧 skills/agents 避免 allowed_skills 变更后残留未授权 skill
        extract_cmd = (
            "rm -rf /workspace/.codebuddy/skills /workspace/.codebuddy/agents && "
            "mkdir -p /workspace/.codebuddy/skills /workspace/.codebuddy/agents && "
            f"tar -xf {shlex.quote(tmp_tar)} -C /workspace && "
            f"rm -f {shlex.quote(tmp_tar)} && "
            f"printf '%s' {shlex.quote(digest)} > {shlex.quote(REMOTE_ASSETS_HASH)} && "
            "sudo ln -sfn /workspace/.codebuddy/skills /root/.codebuddy/skills"
        )
        res = sbx.commands.run(extract_cmd, timeout=60, user="user")
        if res.exit_code != 0:
            raise RuntimeError(f"同步沙箱资产失败：{(res.stderr or res.stdout).strip()}")
        self._assets_hash_sbx[sbx.sandbox_id] = digest
        logger.info("ags.assets_synced · sbx=%s bytes=%d hash=%s elapsed=%.2fs",
                    sbx.sandbox_id, len(tar_bytes), digest, time.monotonic() - t0)
        return True

    def _restore_host_outputs(self, sbx: Any, host_ws: Path) -> int:
        """重建沙箱时把宿主 session workspace 已有的 outputs/ 与 downloads/ 灌回沙箱。"""
        if not host_ws.is_dir():
            return 0
        count = 0
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=3) as tf:
            for sub in ("outputs", "downloads"):
                sub_dir = host_ws / sub
                if not sub_dir.is_dir():
                    continue
                for p in sub_dir.rglob("*"):
                    if not p.is_file():
                        continue
                    try:
                        if p.stat().st_size > _MAX_OUTPUT_FILE_BYTES:
                            continue
                    except OSError:
                        continue
                    rel = p.relative_to(host_ws).as_posix()
                    tf.add(p, arcname=rel)
                    count += 1
        if count == 0:
            return 0
        tmp_tar = "/tmp/.adcreativebuddy_restore_ws.tar.gz"
        sbx.files.write(tmp_tar, buf.getvalue(), user="user", request_timeout=120)
        sbx.commands.run(
            f"tar -xzf {shlex.quote(tmp_tar)} -C /workspace && rm -f {shlex.quote(tmp_tar)}",
            timeout=60,
            user="user",
        )
        return count

    def _restore_transcript(self, sbx: Any, session_id: str) -> bool:
        local = ags_transcript_dir() / f"{session_id}.jsonl"
        if not local.is_file():
            return False
        data = local.read_bytes()
        if not data:
            return False
        remote = f"{REMOTE_PROJECT_DIR}/{session_id}.jsonl"
        sbx.files.write(remote, data, user="user", request_timeout=60)
        logger.info("ags.transcript_restored · sid=%s sbx=%s bytes=%d",
                    session_id, sbx.sandbox_id, len(data))
        return True

    def ensure(
        self,
        *,
        session_id: str,
        existing_sandbox_id: str,
        allowed_skills: list[str] | None,
        mcp_url: str,
        host_ws: Path,
        _is_prewarm: bool = False,
    ) -> EnsureResult:
        """确保该会话拥有可用的 AGS 沙箱，并装配好 CLI、资产、MCP 配置与历史状态。"""
        cfg = ags_config()
        if not cfg["api_key"].startswith("e2b_"):
            raise RuntimeError("AGS 未配置：缺少以 e2b_ 开头的 E2B_API_KEY")
        if not cfg["template"]:
            raise RuntimeError("AGS 未配置：缺少 E2B_TEMPLATE")

        Sandbox = _load_e2b_sandbox()
        timeout = cfg["timeout"]

        with self._lock_for(session_id):
            sbx = None
            reused = False
            candidate_id = existing_sandbox_id or self._session_sbx.get(session_id, "")
            if candidate_id:
                try:
                    sbx = Sandbox.connect(
                        candidate_id,
                        timeout=timeout,
                        api_key=cfg["api_key"],
                        domain=cfg["domain"],
                    )
                    sbx.set_timeout(timeout)
                    reused = True
                except Exception as exc:
                    text = str(exc).lower()
                    if "unauthorized" in text or "invalid api key" in text or "401" in text:
                        raise RuntimeError(_redact(f"AGS 鉴权失败：{exc}")) from exc
                    self._cli_ready_sbx.discard(candidate_id)
                    self._assets_hash_sbx.pop(candidate_id, None)
                    self._sbx_env.pop(candidate_id, None)
                    self._prewarmed_unclaimed.discard(candidate_id)
                    logger.info("ags.reconnect_miss · sid=%s old_sbx=%s · 将新建沙箱",
                                session_id, candidate_id)

            if sbx is None:
                t0 = time.monotonic()
                sbx = Sandbox.create(
                    template=cfg["template"],
                    timeout=timeout,
                    api_key=cfg["api_key"],
                    domain=cfg["domain"],
                )
                logger.info("ags.created · sid=%s sbx=%s template=%s elapsed=%.2fs",
                            session_id, sbx.sandbox_id, cfg["template"], time.monotonic() - t0)

            try:
                if not reused:
                    self._init_layout(sbx)
                self._detect_runtime_env(sbx)
                cli_uploaded = self._upload_cli(sbx, cfg["cli_bundle"])
                assets_synced = self._sync_assets(sbx, allowed_skills)

                # 写入本轮专属的宿主 HTTP MCP 配置（不含任何永久密钥）
                if mcp_url:
                    mcp_cfg = {
                        "mcpServers": {
                            "adcreativebuddy-tools": {
                                "type": "http",
                                "url": mcp_url,
                            }
                        }
                    }
                    sbx.files.write(
                        REMOTE_MCP_JSON,
                        json.dumps(mcp_cfg, ensure_ascii=False, indent=2),
                        user="user",
                        request_timeout=30,
                    )

                transcript_restored = False
                if not reused:
                    self._restore_host_outputs(sbx, host_ws)
                    transcript_restored = self._restore_transcript(sbx, session_id)

                self._session_sbx[session_id] = sbx.sandbox_id
                prewarmed = False
                reported_reused = reused
                if _is_prewarm:
                    if not reused:
                        self._prewarmed_unclaimed.add(sbx.sandbox_id)
                elif sbx.sandbox_id in self._prewarmed_unclaimed:
                    # 首条消息认领后台预热好的新沙箱：对用户而言是首次新建，不是跨轮复用
                    self._prewarmed_unclaimed.discard(sbx.sandbox_id)
                    reported_reused = False
                    prewarmed = True

                return EnsureResult(
                    sandbox_id=sbx.sandbox_id,
                    reused=reported_reused,
                    cli_uploaded=cli_uploaded,
                    assets_synced=assets_synced,
                    transcript_restored=transcript_restored,
                    prewarmed=prewarmed,
                )
            except Exception:
                if not reused and sbx is not None:
                    try:
                        sbx.kill()
                    except Exception:
                        pass
                raise

    def prewarm(self, session: Any, host_ws: Path,
                is_alive: Callable[[], bool] | None = None) -> None:
        """后台预热新会话的 AGS 沙箱（建沙箱 + 传 CLI + 传资产），缩短首条消息等待。

        `is_alive` 在 ensure 完成后调用；会话已被删除时立即销毁沙箱，避免 prewarm
        与删除并发时泄漏。
        """
        try:
            res = self.ensure(
                session_id=session.id,
                existing_sandbox_id=str(getattr(session, "ags_sandbox_id", "") or ""),
                allowed_skills=list(getattr(session, "allowed_skills", []) or []),
                mcp_url="",
                host_ws=host_ws,
                _is_prewarm=True,
            )
            if is_alive is not None and not is_alive():
                self.destroy(res.sandbox_id)
                logger.info("ags.prewarm_discarded · sid=%s sbx=%s",
                            getattr(session, "id", "?"), res.sandbox_id)
                return
            if getattr(session, "ags_sandbox_id", "") != res.sandbox_id:
                session.ags_sandbox_id = res.sandbox_id
                on_change = getattr(session, "_on_change", None)
                if callable(on_change):
                    on_change()
        except Exception as exc:
            logger.warning("ags.prewarm_fail · sid=%s · %s", getattr(session, "id", "?"), _redact(exc))

    def run_cli_stream(
        self,
        sandbox_id: str,
        cli_flags: list[str],
        envs: dict[str, str],
        cwd: str = REMOTE_WORKSPACE,
    ) -> AgsProcessHandle:
        """在 AGS 沙箱中流式启动 CodeBuddy CLI。"""
        sbx = self._connect(sandbox_id)
        cmd = " ".join(shlex.quote(part) for part in ["node", REMOTE_CLI, *cli_flags])
        full_envs = {
            "HOME": REMOTE_HOME,
            "USER": "user",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "TERM": "dumb",
            "NO_PROXY": "*",
            "no_proxy": "*",
            **self._sbx_env.get(sandbox_id, {}),
            **envs,
        }
        handle = sbx.commands.run(
            cmd,
            background=True,
            cwd=cwd,
            envs=full_envs,
            timeout=0,
            user="user",
        )
        return AgsProcessHandle(sbx, handle)

    def run_command(
        self,
        sandbox_id: str,
        argv: list[str],
        *,
        cwd: str = REMOTE_WORKSPACE,
        envs: dict[str, str] | None = None,
        timeout: int = 120,
        on_stdout_line: Callable[[str], None] | None = None,
        cancel_event: Any = None,
    ) -> tuple[int, str, str, bool]:
        """在 AGS 沙箱内执行一次性命令（供宿主侧 run_skill_script 使用）。

        返回 (exit_code, stdout_text, stderr_text, timed_out)。
        """
        sbx = self._connect(sandbox_id)
        cmd = " ".join(shlex.quote(p) for p in argv)
        full_envs = {
            "HOME": REMOTE_HOME,
            "USER": "user",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            **self._sbx_env.get(sandbox_id, {}),
            **(envs or {}),
        }
        handle = sbx.commands.run(
            cmd,
            background=True,
            cwd=cwd,
            envs=full_envs,
            timeout=0,
            user="user",
        )
        proc = AgsProcessHandle(sbx, handle)
        timed_out = False
        stdout_lines: list[str] = []
        stderr_lines: list[str] = []

        def _drain_err() -> None:
            for line in proc.stderr:
                stderr_lines.append(line)

        err_t = threading.Thread(target=_drain_err, daemon=True)
        err_t.start()

        deadline = time.monotonic() + max(1, timeout)

        def _watch() -> None:
            nonlocal timed_out
            while proc.poll() is None:
                if cancel_event is not None and cancel_event.is_set():
                    proc.kill()
                    return
                if time.monotonic() >= deadline:
                    timed_out = True
                    proc.kill()
                    return
                time.sleep(0.25)

        threading.Thread(target=_watch, daemon=True).start()

        for line in proc.stdout:
            stdout_lines.append(line)
            if on_stdout_line is not None:
                try:
                    on_stdout_line(line)
                except Exception:
                    pass

        proc.wait(timeout=15)
        err_t.join(timeout=5)
        rc = int(proc.returncode or 0)
        return rc, "".join(stdout_lines), "".join(stderr_lines), timed_out

    def read_file(self, sandbox_id: str, sandbox_path: str) -> bytes:
        remote = normalize_sandbox_path(sandbox_path)
        sbx = self._connect(sandbox_id)
        data = sbx.files.read(remote, format="bytes", user="user")
        return bytes(data)

    def write_file(self, sandbox_id: str, sandbox_path: str, data: bytes) -> str:
        remote = normalize_sandbox_path(sandbox_path)
        sbx = self._connect(sandbox_id)
        parent = os.path.dirname(remote)
        if parent:
            sbx.commands.run(f"mkdir -p {shlex.quote(parent)}", timeout=15, user="user")
        sbx.files.write(remote, data, user="user", request_timeout=120)
        return remote

    def sync_file_to_host(self, sandbox_id: str, sandbox_path: str, host_path: Path) -> Path:
        data = self.read_file(sandbox_id, sandbox_path)
        host_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = host_path.with_name(f".{host_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_bytes(data)
        os.replace(tmp, host_path)
        return host_path

    def sync_file_to_sandbox(self, sandbox_id: str, host_path: Path, sandbox_path: str) -> str:
        return self.write_file(sandbox_id, sandbox_path, host_path.read_bytes())

    def _find_remote_transcript(self, sbx: Any, session_id: str) -> str:
        probe = sbx.commands.run(
            "find /home/user/.codebuddy/projects -name "
            f"{shlex.quote(session_id + '.jsonl')} 2>/dev/null | head -1",
            timeout=15,
            user="user",
        )
        return (probe.stdout or "").strip()

    def _edit_remote_transcript(self, sandbox_id: str, session_id: str,
                                editor: Callable[[Path], bool]) -> bool:
        """把沙箱 transcript 读回本地临时文件，执行 editor，改动后写回沙箱。"""
        if not sandbox_id or not session_id:
            return False
        tmp_name = ""
        try:
            sbx = self._connect(sandbox_id)
            remote = self._find_remote_transcript(sbx, session_id)
            if not remote:
                return False
            data = bytes(sbx.files.read(remote, format="bytes", user="user"))
            if not data:
                return False
            fd, tmp_name = tempfile.mkstemp(prefix="wbt_transcript_", suffix=".jsonl")
            os.close(fd)
            local = Path(tmp_name)
            local.write_bytes(data)
            changed = bool(editor(local))
            if changed:
                sbx.files.write(remote, local.read_bytes(), user="user", request_timeout=120)
                logger.info("ags.transcript_edited · sid=%s sbx=%s remote=%s",
                            session_id, sandbox_id, remote)
            return changed
        except Exception as exc:
            logger.warning("ags.transcript_edit_fail · sid=%s sbx=%s · %s",
                           session_id, sandbox_id, _redact(exc))
            return False
        finally:
            if tmp_name:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass

    def sanitize_transcript(self, sandbox_id: str, session_id: str) -> bool:
        from server.agent.transcript_clean import sanitize_transcript
        return self._edit_remote_transcript(sandbox_id, session_id, sanitize_transcript)

    def trim_transcript(self, sandbox_id: str, session_id: str) -> bool:
        from server.agent.transcript_clean import trim_transcript
        return self._edit_remote_transcript(sandbox_id, session_id, trim_transcript)

    def drop_trailing_user_message(self, sandbox_id: str, session_id: str,
                                   user_text: str) -> bool:
        from server.agent.transcript_clean import drop_trailing_user_message
        return self._edit_remote_transcript(
            sandbox_id, session_id,
            lambda path: drop_trailing_user_message(path, user_text))

    def pull_transcript(self, sandbox_id: str, session_id: str) -> Path | None:
        """把沙箱里 CLI 生成的 transcript .jsonl 拉回宿主机持久化。"""
        if not sandbox_id or not session_id:
            return None
        try:
            sbx = self._connect(sandbox_id)
            remote = self._find_remote_transcript(sbx, session_id)
            if not remote:
                return None
            data = bytes(sbx.files.read(remote, format="bytes", user="user"))
            if not data:
                return None
            dst = ags_transcript_dir() / f"{session_id}.jsonl"
            tmp = dst.with_suffix(".jsonl.tmp")
            tmp.write_bytes(data)
            os.replace(tmp, dst)
            return dst
        except Exception as exc:
            logger.warning("ags.pull_transcript_fail · sid=%s sbx=%s · %s",
                           session_id, sandbox_id, _redact(exc))
            return None

    def pull_outputs(self, sandbox_id: str, host_ws: Path) -> int:
        """每轮结束将沙箱 /workspace/outputs 打包回传宿主 session workspace（支撑画布/分享预览）。"""
        if not sandbox_id:
            return 0
        try:
            sbx = self._connect(sandbox_id)
            tmp_tar = "/tmp/.adcreativebuddy_pull_outputs.tar.gz"
            pack_cmd = (
                "if [ -d /workspace/outputs ] && [ -n \"$(find /workspace/outputs -type f -size -100M 2>/dev/null | head -1)\" ]; then "
                f"tar -czf {shlex.quote(tmp_tar)} -C /workspace outputs && echo HAS_TAR; "
                "else echo EMPTY; fi"
            )
            res = sbx.commands.run(pack_cmd, timeout=60, user="user")
            if "HAS_TAR" not in (res.stdout or ""):
                return 0
            raw = bytes(sbx.files.read(tmp_tar, format="bytes", user="user"))
            sbx.commands.run(f"rm -f {shlex.quote(tmp_tar)}", timeout=15, user="user")
            host_ws.mkdir(parents=True, exist_ok=True)
            count = 0
            root_resolved = host_ws.resolve()
            with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tf:
                for member in tf.getmembers():
                    if not member.isfile():
                        continue
                    if member.size > _MAX_OUTPUT_FILE_BYTES:
                        continue
                    target = (host_ws / member.name).resolve()
                    try:
                        target.relative_to(root_resolved)
                    except ValueError:
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    fobj = tf.extractfile(member)
                    if fobj is not None:
                        target.write_bytes(fobj.read())
                        count += 1
            if count:
                logger.info("ags.pull_outputs · sbx=%s files=%d dst=%s",
                            sandbox_id, count, host_ws)
            return count
        except Exception as exc:
            logger.warning("ags.pull_outputs_fail · sbx=%s · %s", sandbox_id, _redact(exc))
            return 0

    def destroy_for_session(self, session_id: str, existing_sandbox_id: str = "") -> dict[str, Any]:
        """按会话销毁沙箱：优先会话 JSON 里的 id，其次 prewarm 内存映射。"""
        sbx_id = (existing_sandbox_id or "").strip() or self._session_sbx.get(session_id, "")
        return self.destroy(sbx_id)

    def destroy(self, sandbox_id: str) -> dict[str, Any]:
        if not sandbox_id:
            return {"ok": True, "skipped": True}
        self._cli_ready_sbx.discard(sandbox_id)
        self._assets_hash_sbx.pop(sandbox_id, None)
        self._sbx_env.pop(sandbox_id, None)
        self._prewarmed_unclaimed.discard(sandbox_id)
        for sid, mapped in list(self._session_sbx.items()):
            if mapped == sandbox_id:
                self._session_sbx.pop(sid, None)
        try:
            sbx = self._connect(sandbox_id)
            sbx.kill()
            logger.info("ags.destroyed · sbx=%s", sandbox_id)
            return {"ok": True}
        except Exception as exc:
            text = str(exc).lower()
            if "not found" in text or "404" in text or "does not exist" in text:
                return {"ok": True, "missing": True}
            logger.warning("ags.destroy_fail · sbx=%s · %s", sandbox_id, _redact(exc))
            return {"ok": False, "error": _redact(exc)}

    def usage(self) -> dict[str, Any]:
        cfg = ags_config()
        if not (cfg["api_key"].startswith("e2b_") and cfg["template"]):
            return {"configured": False, "running": 0, "paused": 0, "sandboxes": []}
        Sandbox = _load_e2b_sandbox()
        from e2b import SandboxQuery
        paginator = Sandbox.list(
            query=SandboxQuery(template=cfg["template"]),
            limit=100,
            api_key=cfg["api_key"],
            domain=cfg["domain"],
        )
        running = 0
        paused = 0
        items: list[dict[str, Any]] = []
        while paginator.has_next:
            for info in paginator.next_items():
                state = str(info.state)
                if state == "running":
                    running += 1
                elif state == "paused":
                    paused += 1
                if len(items) < 30:
                    items.append({
                        "id": info.sandbox_id,
                        "state": state,
                        "startedAt": info.started_at.isoformat() if getattr(info, "started_at", None) else "",
                    })
        return {
            "configured": True,
            "template": cfg["template"],
            "domain": cfg["domain"],
            "running": running,
            "paused": paused,
            "sandboxes": items,
        }


ags_manager = AgsSandboxManager()
