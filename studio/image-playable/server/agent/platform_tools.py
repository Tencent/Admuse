"""宿主侧平台工具实现（供 AGS HTTP MCP 调用）。

执行面在远端 AGS 沙箱；本模块只保留必须使用宿主凭据/网络的能力：
  download_url / image_generate / vision_analyze / open_result_view /
  show_media / media_model_params / memory_recall

安全边界：
  - 工作空间路径按 users/{user_id}/sessions/{session_id} 隔离
  - 网络防 SSRF：拒绝私有/保留 IP 段，只允许 http/https
  - 结果体积上限：download_url 50MiB
"""
from __future__ import annotations

import hashlib
import logging
import mimetypes
import os
import re
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

from server.agent.model_config import resolve_model, role_default
from server.agent.sandbox import SandboxSession
from server.agent.url_safety import check_url_safe
from server.config import (
    UPLOADS_DIR,
    env,
)
from server.skills_registry.workspace import _session_workspace, resolve_host_path
from server.tools.cos_bridge import build_cos_key, cos_url_for, upload_to_cos

logger = logging.getLogger("adcreativebuddy.platform_tools")


def _file_sha256(path: Path, chunk_size: int = 1 << 20) -> str:
    """内容指纹：同一张图经 COS 转存/换 key 后仍能识别为同一产物。"""
    try:
        digest = hashlib.sha256()
        with path.open("rb") as fh:
            while True:
                chunk = fh.read(chunk_size)
                if not chunk:
                    break
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return ""


# ── 工具实现 ────────────────────────────────────────────

def handle_download_url(args: dict[str, Any], sandbox: SandboxSession) -> dict[str, Any]:
    url = (args.get("url") or "").strip()
    file_key = (args.get("file_key") or "").strip()
    filename = (args.get("filename") or "").strip()
    dest_dir = (args.get("dest_dir") or "downloads").strip() or "downloads"
    max_bytes = int(args.get("max_bytes") or 52_428_800)
    try:
        # file_key 模式（对标 tcs download.js：按 COS fileKey 下载）
        if file_key and not url:
            if "/" not in file_key or ".." in file_key or file_key.startswith("/"):
                return {"ok": False, "error": f"不合法的 file_key：{file_key}"}
            url = cos_url_for(file_key)
        check_url_safe(url)
        dest = resolve_host_path(dest_dir, sandbox, for_write=True)
        dest.mkdir(parents=True, exist_ok=True)
        rsp = requests.get(url, stream=True, timeout=60,
                           headers={"User-Agent": "adcreativebuddy-platform-tools/1.0"})
        rsp.raise_for_status()
        ct = (rsp.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if not filename:
            url_name = Path(urlparse(url).path).name
            if url_name and "." in url_name:
                filename = url_name
            else:
                ext = mimetypes.guess_extension(ct) or ".bin"
                filename = f"download_{int(time.time())}{ext}"
        if "/" in filename or "\\" in filename or filename.startswith("."):
            return {"ok": False, "error": f"不合法的 filename：{filename}"}
        dst = (dest / filename).resolve()
        # 可写区复核：workspace 或 /tmp（与 resolve_host_path 写闸口一致）
        try:
            dst.relative_to(_session_workspace(sandbox))
        except ValueError:
            if not str(dst).startswith("/tmp/"):
                return {"ok": False, "error": "filename 解析越界（只允许 workspace 或 /tmp）"}
        written = 0
        with dst.open("wb") as f:
            for chunk in rsp.iter_content(chunk_size=65536):
                if not chunk:
                    continue
                if written + len(chunk) > max_bytes:
                    rsp.close()
                    try:
                        f.close()
                    except Exception:
                        pass
                    dst.unlink(missing_ok=True)
                    return {
                        "ok": False,
                        "error": f"文件超过 max_bytes ({max_bytes})，已丢弃",
                        "size_limit": max_bytes,
                        "content_type": ct,
                    }
                f.write(chunk)
                written += len(chunk)
        # path 尽量给 workspace 相对（便于 agent 直接引用）；/tmp 场景给绝对路径
        try:
            display_path = str(dst.relative_to(_session_workspace(sandbox)))
        except ValueError:
            display_path = str(dst)
        return {
            "ok": True, "url": url,
            "path": display_path,
            "absolute_path": str(dst),
            "size_bytes": written, "content_type": ct,
        }
    except Exception as exc:
        logger.exception("download_url.fail")
        return {"ok": False, "error": str(exc)}


def handle_image_generate(args: dict[str, Any],
                          sandbox: SandboxSession) -> dict[str, Any]:
    """用会话偏好的生图模型生成一张图并转存 COS（本仓原生工具名）。

    input_images（可选，1-8 张，路径/URL/fileKey）→ 优先图生图（HY-I2I SSE）；
    网关不支持自动回退纯文生图，返回体 mode=image_edit|prompt_only 标注。
    mcp__image-tools__edit_image 是本工具的 CodeBuddy 形态别名。
    """
    prompt = (args.get("prompt") or "").strip()
    if not prompt:
        return {"ok": False, "error": "缺 prompt"}
    local_imgs, pending_urls, file_keys, err = _collect_input_images(
        args.get("input_images"), sandbox)
    if err:
        return {"ok": False, "error": err}
    requested = (args.get("model") or "").strip() \
        or (getattr(sandbox, "preferred_image_model", "") or "").strip()
    # 带参考图时自动路由到图生图模型（tcs image_edit_models 分区语义）
    has_images = bool(local_imgs or pending_urls or file_keys)
    auto_model, auto_routed = _resolve_edit_model(requested, has_images)
    model = resolve_model("image", auto_model) or role_default("image")
    # 能力前置路由：带参考图但所选模型不支持图生图（如 GPT-Image 系）→ 生成前直接换
    # 到支持参考图的模型，避免"提交→发现 prompt_only→换模型重试"白跑一轮。
    requested_model = model
    capability_warning = ""
    if has_images and not _image_supports_reference(model):
        if env("ADCREATIVEBUDDY_STRICT_IMAGE_MODEL"):
            capability_warning = (f"模型 {model} 不支持参考图；"
                                  "ADCREATIVEBUDDY_STRICT_IMAGE_MODEL=1，按原模型执行并回退纯文生图")
        else:
            alt = _first_reference_model()
            if alt:
                model, auto_routed = alt, True
            else:
                capability_warning = "配置里没有支持参考图的图像模型，将回退纯文生图"
    # 生图前确认（kernel / subagent 都走这里；无前端 emitter 时直接放行）。
    # 确认卡的 reference_images 只传可直链的 URL；本地路径数量进 args 供前端文本展示。
    from server.agent.tool_confirm import confirm_media_use
    approved, feedback = confirm_media_use(
        sandbox, category="image", model=model,
        title=prompt[:60], prompt=prompt,
        reference_images=[u for u in pending_urls],
        args={"prompt": prompt,
              "input_images": [str(x) for x in (args.get("input_images") or [])],
              "input_image_local_count": len(local_imgs),
              "input_image_url_count": len(pending_urls) + len(file_keys)},
        tool="image_generate",
    )
    if not approved:
        return {"ok": False, "cancelled": True,
                "error": feedback or "用户取消了本次生成", "image_model": model}
    cancel_event = getattr(sandbox, "cancel_event", None)
    if cancel_event is not None and cancel_event.is_set():
        return {"ok": False, "cancelled": True, "error": "用户中断了任务",
                "image_model": model}
    extra_imgs, dl_err = _download_pending_images(pending_urls, file_keys, sandbox)
    if dl_err:
        return {"ok": False, "error": dl_err, "image_model": model}
    local_imgs = local_imgs + extra_imgs
    sem = _image_sem(sandbox)
    limit = _image_concurrency()
    if not sem.acquire(timeout=_image_queue_timeout()):
        return {"ok": False, "retryable": True, "image_model": model,
                "error": f"本会话图片生成并发已满（{limit} 张同时进行），排队超时；请稍后重试"}
    try:
        payload = _generate_with_retry(
            prompt, model, local_imgs, sandbox,
            requested_size=(args.get("size") or "").strip(),
            requested_model=requested_model,
            auto_routed=auto_routed)
    except Exception as exc:
        logger.exception("image_generate.fail")
        return {"ok": False, "error": str(exc), "image_model": model}
    finally:
        sem.release()
    if args.get("input_images"):
        payload["input_images"] = [str(x) for x in args["input_images"]]
    if capability_warning:
        payload["capability_warning"] = capability_warning
    _track("image_gen", sandbox, prompt=prompt[:120], model=model)
    return payload


# ── CodeBuddy Bash 语义（guard-skill-dir 的进程内等价物）─────────

# ── MCP 形态工具（对标 CodeBuddy CLI 的 mcp__server__tool 命名）─────

def _resolve_edit_model(requested: str, has_images: bool) -> tuple[str, bool]:
    """Resolve explicit or default model when reference images are provided.

    All default TokenHub image models (`hy-image-v3.5-preview`, `hidream-image-o1-1.5`,
    `seedream-image-v5.5`, `minimax-image-h3`) and `gpt-image-*` support reference images;
    capability fallback to `_first_reference_model()` handles non-reference models like `dall-e-3`.
    """
    if requested:
        return requested, False
    if not has_images:
        return "", False
    return "", False


# ── 生图并发控制（按会话）─────────────────────────────────────
# 一个会话允许最多 N 张图同时生成（默认 10）；超过时阻塞排队，排队超时后返回可重试错误。
    # codebuddy 内核下每会话一个 MCP 进程，等价于进程级；按 chat_session_id 分桶。
_IMAGE_SEM_LOCK = threading.Lock()
_IMAGE_SEMS: dict[str, threading.BoundedSemaphore] = {}


def _image_concurrency() -> int:
    try:
        return max(1, int(env("ADCREATIVEBUDDY_IMAGE_CONCURRENCY", "10")))
    except Exception:
        return 10


def _image_queue_timeout() -> float:
    try:
        return max(5.0, float(env("ADCREATIVEBUDDY_IMAGE_QUEUE_TIMEOUT", "300")))
    except Exception:
        return 300.0


def _image_sem(sandbox: SandboxSession) -> threading.BoundedSemaphore:
    sid = str(getattr(sandbox, "chat_session_id", "") or "default")
    with _IMAGE_SEM_LOCK:
        sem = _IMAGE_SEMS.get(sid)
        if sem is None:
            sem = threading.BoundedSemaphore(_image_concurrency())
            _IMAGE_SEMS[sid] = sem
        return sem


def _is_rate_limited(exc: Exception) -> bool:
    msg = str(exc).lower()
    return ("429" in msg or "rate limit" in msg or "too many requests" in msg
            or "请求过于频繁" in msg)


def _generate_with_retry(prompt: str, model: str, local_imgs: list[Path],
                         sandbox: SandboxSession, **kwargs: Any) -> dict[str, Any]:
    """限流自动重试（429 / Rate limit），其它异常直接抛。"""
    try:
        attempts = max(1, int(env("ADCREATIVEBUDDY_IMAGE_RETRY", "3")))
    except Exception:
        attempts = 3
    for i in range(attempts):
        try:
            return _generate_and_upload(prompt, model, local_imgs, sandbox, **kwargs)
        except Exception as exc:
            if i + 1 < attempts and _is_rate_limited(exc):
                wait = 3 * (i + 1)
                logger.warning("image_generate.rate_limited · retry %d/%d in %ss · %s",
                               i + 1, attempts - 1, wait, str(exc)[:120])
                time.sleep(wait)
                continue
            raise


def _image_supports_reference(model: str) -> bool:
    """Return True if the image model supports reference images (TokenHub I2I / images.edit)."""
    try:
        from server.tools.image_generator import model_supports_reference
        return bool(model_supports_reference(model))
    except Exception:
        m = (model or "").strip().lower()
        return m.startswith((
            "hy-image", "hidream-image", "seedream-image", "minimax-image", "gpt-image",
        ))


def _first_reference_model() -> str:
    """配置里第一个支持参考图的图像模型（能力前置路由用）。"""
    try:
        from server.agent.model_config import role_models
        for m in role_models("image"):
            if _image_supports_reference(m):
                return m
    except Exception:
        pass
    return ""


def _resolve_local_upload_url(raw: str) -> Path | None:
    """Map local `/api/uploads/files/<day>/<sid>/<name>` URL back to UPLOADS_DIR safely."""
    prefix = "/api/uploads/files/"
    if not raw.startswith(prefix):
        return None
    rel = raw[len(prefix):].split("?", 1)[0].lstrip("/")
    if not rel or ".." in rel:
        return None
    base = UPLOADS_DIR.resolve()
    target = (base / rel).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        return None
    return target if target.is_file() else None


def _looks_like_cos_key(s: str) -> bool:
    """判断字符串像 COS 对象 key（而不是 workspace 相对路径）。"""
    if not s or s.startswith(("/", ".", "~")) or ".." in s or " " in s:
        return False
    try:
        from server.tools.cos_bridge import COS_DEFAULTS
        prefix = str(COS_DEFAULTS.get("key_prefix") or "").strip("/")
    except Exception:
        prefix = ""
    if prefix and (s == prefix or s.startswith(prefix + "/")):
        return True
    return bool(re.match(r"^(aigc|cos|sdk)/[A-Za-z0-9._%+-]+(?:/[A-Za-z0-9._%+-]+)+"
                         r"\.(?:png|jpe?g|webp)$", s, re.I))


def _collect_input_images(raw_images: Any, sandbox: SandboxSession
                          ) -> tuple[list[Path], list[str], list[str], str | None]:
    """整理 image_generate / edit_image 的 images 输入。

    每项按形态分类：http(s) URL / 本地路径（含 /workspace、/root/.codebuddy/skills
    别名）/ COS fileKey（其余字符串，按 a/b/c 形态）。
    返回 (本地路径列表, 待下载 URL 列表, fileKey 列表, 错误)。
    """
    # 空列表表示“无参考图”，与 None 等价（纯文生图必须放行）。
    if not raw_images:
        return [], [], [], None
    if not isinstance(raw_images, list) or not (1 <= len(raw_images) <= 8):
        return [], [], [], "images 必须是 1-8 个条目的列表"
    local: list[Path] = []
    urls: list[str] = []
    keys: list[str] = []
    for item in raw_images:
        s = str(item or "").strip()
        if not s:
            return [], [], [], "images 含空项"
        if s.lower().startswith(("http://", "https://")):
            urls.append(s)
            continue
        local_up = _resolve_local_upload_url(s)
        if local_up is not None:
            local.append(local_up)
            continue
        if "/" in s and not s.startswith("{"):
            # 路径形态（别名 / 相对 / 绝对）；解析失败或文件不存在时，
            # 若形态像 COS key（aigc/... .png）则按 fileKey 处理，交给 COS 下载。
            try:
                full = resolve_host_path(s, sandbox)
            except Exception as exc:
                if _looks_like_cos_key(s):
                    keys.append(s)
                    continue
                return [], [], [], f"图片路径不合法：{s}（{exc}）"
            if not full.is_file():
                if _looks_like_cos_key(s):
                    keys.append(s)
                    continue
                return [], [], [], f"图片不是文件：{s}"
            if full.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
                return [], [], [], f"图片只支持 png/jpg/webp：{s}"
            if full.stat().st_size > 10 * 1024 * 1024:
                return [], [], [], f"图片单张超过 10MiB：{s}"
            local.append(full)
            continue
        # 其余按 COS fileKey（tcs 前端附件形态）
        if ".." in s or s.startswith("/"):
            return [], [], [], f"不合法的 fileKey：{s}"
        keys.append(s)
    return local, urls, keys, None


def _download_pending_images(pending_urls: list[str], file_keys: list[str],
                             sandbox: SandboxSession) -> tuple[list[Path], str | None]:
    """把 URL / fileKey 输入图落到 tmp（确认通过后调用）。"""
    out: list[Path] = []
    for url in pending_urls:
        try:
            check_url_safe(url)
            rsp = requests.get(url, timeout=60, stream=True)
            rsp.raise_for_status()
            ct = (rsp.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            suffixes = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
            suffix = suffixes.get(ct) or Path(urlparse(url).path).suffix.lower()
            if suffix not in (".png", ".jpg", ".jpeg", ".webp"):
                suffix = ".png"
            fd, tmp_name = tempfile.mkstemp(prefix="wbt_ref_", suffix=suffix)
            with os.fdopen(fd, "wb") as f:
                for chunk in rsp.iter_content(chunk_size=65536):
                    f.write(chunk)
            out.append(Path(tmp_name))
        except Exception as exc:
            return [], f"参考图下载失败：{url}（{exc}）"
    for key in file_keys:
        # fileKey 只是本次生图的临时参考图，落到 session tmp；
        # 不要污染 downloads/ 根目录（skill 的持久输入由调用方显式指定 dest_dir）。
        r = handle_download_url({"file_key": key, "dest_dir": "tmp/.runtime/image-inputs"}, sandbox)
        if not r.get("ok"):
            return [], f"fileKey 下载失败：{key}（{r.get('error')}）"
        out.append(resolve_host_path(r.get("path", ""), sandbox))
    return out, None


def _generate_and_upload(prompt: str, model: str, local_imgs: list[Path],
                         sandbox: SandboxSession,
                         requested_size: str = "",
                         requested_model: str = "",
                         auto_routed: bool = False) -> dict[str, Any]:
    """双形态生图 + COS 转存的共享内核（image_generate 与 edit_image 共用）。"""
    started = time.time()
    from server.tools.image_generator import generate_image_with_refs
    usage_info: dict[str, Any] = {}
    tmp_path, source_url, mode = generate_image_with_refs(
        prompt,
        image_paths=local_imgs or None,
        size=requested_size or None,
        model=model,
        usage_out=usage_info,
    )
    suffix = tmp_path.suffix or ".png"
    # 先取真实字节数/尺寸，再删临时文件（回执的 image_valid / actual_* 依据）
    try:
        size_bytes = tmp_path.stat().st_size
    except OSError:
        size_bytes = 0
    from server.tools.image_probe import probe_image
    width, height, img_fmt = probe_image(tmp_path)
    content_sha256 = _file_sha256(tmp_path)
    file_name = f"{uuid.uuid4().hex}{suffix}"
    cos_key = build_cos_key(file_name)
    local_saved: Path | None = None
    try:
        cos_url = upload_to_cos(tmp_path, cos_key)
    except Exception as cos_exc:  # noqa: BLE001 —— 无 COS 凭据时落盘到会话目录，不丢弃已生成图片
        logger.warning("image_generate.cos_fallback_local · %s", cos_exc)
        gen_dir = _session_workspace(sandbox) / "generated"
        gen_dir.mkdir(parents=True, exist_ok=True)
        local_saved = gen_dir / file_name
        import shutil as _shutil  # noqa: PLC0415
        _shutil.copy2(tmp_path, local_saved)
        sid = getattr(sandbox, "chat_session_id", "") or getattr(sandbox, "session_id", "") or ""
        cos_key = ""
        cos_url = (f"/api/chat/sessions/{sid}/files?path=generated/{file_name}"
                   if sid else str(local_saved))
    try:
        tmp_path.unlink()
    except OSError:
        pass
    has_refs = bool(local_imgs)
    reference_applied = bool(has_refs and mode == "image_edit")
    fallback_used = bool(has_refs and mode != "image_edit")
    image_valid = bool(size_bytes > 0 and width > 0 and height > 0)
    result = {
        "ok": True, "image_url": cos_url, "cos_key": cos_key,
        "content_sha256": content_sha256,
        "mps_source_url": source_url, "image_model": model, "mode": mode,
        "elapsed_ms": int((time.time() - started) * 1000),
        # ── 正交字段（调用方据此判断，不要只看 ok/mode）──
        "artifact_kind": "image" if image_valid else "prompt_only",
        "image_valid": image_valid,
        "reference_applied": reference_applied,
        "fallback_used": fallback_used,
        "model_supports_reference": _image_supports_reference(model),
        "requested_model": requested_model or "",
        "auto_routed": bool(auto_routed),
        "requested_size": requested_size or "",
        "actual_width": width,
        "actual_height": height,
        "image_format": img_fmt,
        "size_bytes": size_bytes,
        "invalid_reason": ("" if image_valid else
                           "生成结果没有可解析的像素（空文件/损坏/非图片）"),
        "usage": usage_info.get("usage"),
    }
    if local_saved is not None:
        result["local_path"] = str(local_saved)
        result["path"] = f"generated/{file_name}"
    if usage_info.get("cost_usd") is not None:
        result["cost_usd"] = usage_info["cost_usd"]
        result["cost_source"] = usage_info.get("cost_source", "")
    return result


def handle_open_result_view(args: dict[str, Any],
                            sandbox: SandboxSession) -> dict[str, Any]:
    """mcp__custom_tools__open_result_view —— CodeBuddy 生态的交付信号。

    target_file（支持 /workspace 别名）；产物类型与呈现：
      - 全部类型优先上传 COS，返回公网 URL（迁移无关：换部署目录/服务重启都不影响查看）
      - COS 失败时回退会话文件服务 URL（用 /workspace 别名构造，URL 不嵌绝对磁盘路径）
    """
    from urllib.parse import quote

    from server.skills_registry.workspace import _session_workspace

    target = (args.get("target_file") or "").strip()
    if not target:
        return {"success": False, "error": "缺 target_file"}
    try:
        full = resolve_host_path(target, sandbox)
    except Exception as exc:
        return {"success": False, "error": f"target_file 不合法：{exc}"}
    if not full.is_file():
        return {"success": False,
                "error": f"终版文件不存在：{target}（不得伪造路径；报告已生成但未完成本地交付）"}
    suffix = full.suffix.lower()
    _track("deliver", sandbox, ref=target, kind=suffix)

    def _session_file_url() -> str:
        # /workspace 别名优先：会话内文件用别名，跨部署迁移无需重写 URL；
        # 别名不适用（文件在 workspace 之外）时退回绝对路径。
        try:
            rel = full.relative_to(_session_workspace(sandbox))
            shown = "/workspace/" + rel.as_posix()
        except Exception:
            shown = str(full)
        return (f"/api/chat/sessions/{sandbox.chat_session_id}"
                f"/files?path={quote(shown)}")

    def _cos_upload() -> tuple[str, str, str]:
        """上传 COS。成功 (url, key, "")；失败 (None, None, err)。"""
        key = build_cos_key(f"{uuid.uuid4().hex}{suffix}")
        try:
            url = upload_to_cos(full, key)
            return url, key, ""
        except Exception as exc:
            logger.warning("open_result_view.upload_fail · %s", exc)
            return None, None, str(exc)

    sandbox.emit("artifact_delivered", f"交付终版 · {full.name}",
                 target_file=str(full), size_bytes=full.stat().st_size)

    def _sniff_design_size() -> tuple[int, int] | tuple[None, None]:
        """从 html 里嗅设计尺寸（Phaser design:{w,h} / width:N,height:M）。

        画布 html 节点按这个比例定基准尺寸，避免固定 3:4 导致左右留白或底部贴边
        被误看成「内容被截断」。
        """
        if suffix not in (".html", ".htm"):
            return None, None
        import re as _re
        try:
            with open(full, encoding="utf-8", errors="replace") as f:
                head = f.read(2_000_000)
        except Exception:
            return None, None
        patterns = (
            # {"design_size": [720, 1280]} / "design": {"w":720,"h":1280}
            r"design_size\"?\s*:\s*\[\s*(\d{3,4})\s*,\s*(\d{3,4})",
            # {w:720,h:1280} / w:720, h:1280 / width:720, height:1280
            r"[{,;\s]w(?:idth)?\"?\s*[:=]\s*(\d{3,4})\s*[,;]\s*\"?h(?:eight)?\"?\s*[:=]\s*(\d{3,4})",
            # width=720&height=1280（viewport meta）
            r"width=(\d{3,4})\s*(?:,|&)\s*height=(\d{3,4})",
        )
        for pat in patterns:
            m = _re.search(pat, head)
            if m:
                w, h = int(m.group(1)), int(m.group(2))
                if 100 <= w <= 4000 and 100 <= h <= 4000:
                    return w, h
        return None, None

    def _receipt(url_field: str, prefer_local: bool = False) -> dict[str, Any]:
        """交付回执。prefer_local=True 时**优先用会话文件服务 URL**。

        HTML 必须走 prefer_local：本仓 COS 桶开了「强制下载」（响应头
        Content-Disposition: attachment + x-cos-force-download: true，对象级
        inline 设置被覆盖），浏览器/画布 iframe 拿到的是下载而不是渲染结果 →
        画布空白。会话文件服务由本服务自己发 Content-Type 且不带 attachment，
        同源可直接内联渲染（分享页会重写成 share 文件 URL，同样可渲染）。
        """
        cos_url, cos_key, up_err = _cos_upload()
        url = (_session_file_url() if prefer_local else (cos_url or _session_file_url()))
        content_sha256 = _file_sha256(full)
        payload: dict[str, Any] = {
            "success": True, "target_file": str(full),
            "type": url_field.removesuffix("_url"),
            url_field: url,
            "path": target,
            "size_bytes": full.stat().st_size,
            "content_sha256": content_sha256,
        }
        if prefer_local and cos_url:
            payload["mirror_url"] = cos_url   # 附带公网镜像（下载/分享兜底）
        if url_field == "html_url":
            dw, dh = _sniff_design_size()
            if dw and dh:
                payload["width"], payload["height"] = dw, dh
        if cos_key:
            payload["file_key"] = cos_key
        elif up_err:
            payload["upload_error"] = up_err
        return payload

    if suffix in (".png", ".jpg", ".jpeg", ".webp"):
        # 图片交付：除了返回 URL，还要发 canvas_artifact 让前端把图放到画布。
        # 原先只有 show_media（九图）会发这个事件，单图走 open_result_view
        # 时前端收不到通知，表现就是「模型说已生成，画布上是空的」。
        payload = _receipt("image_url")
        try:
            from server.tools.image_probe import probe_image
            width, height, _fmt = probe_image(full)
        except Exception:  # noqa: BLE001 —— 探测失败不影响交付
            width, height = 0, 0
        artifact = {
            "kind": "image",
            "display_id": f"img-{uuid.uuid4().hex[:10]}",
            "url": payload.get("image_url") or "",
            "path": target,
            "title": full.stem,
            "content_sha256": payload.get("content_sha256") or "",
        }
        if width and height:
            artifact["width"], artifact["height"] = width, height
        payload["artifact"] = artifact
        sandbox.emit("canvas_artifact", f"图片已上画布 · {full.name}",
                     artifact=artifact)
        return payload
    if suffix in (".mp4", ".webm", ".mov"):
        return _receipt("video_url")
    if suffix in (".html", ".htm"):
        payload = _receipt("html_url", prefer_local=True)
        # HTML 也必须发 canvas_artifact：前端只有收到这个事件才会把产物放上画布。
        # 原先这里只返 URL（图片分支有 emit、HTML 分支没有），
        # 表现就是「模型说报告已生成，画布上是空的」。
        artifact = {
            "kind": "html",
            "display_id": f"html-{uuid.uuid4().hex[:10]}",
            "html_url": payload.get("html_url") or "",
            "url": payload.get("html_url") or "",
            "path": target,
            "title": full.stem,
            "content_sha256": payload.get("content_sha256") or "",
        }
        if payload.get("width") and payload.get("height"):
            artifact["width"], artifact["height"] = payload["width"], payload["height"]
        payload["artifact"] = artifact
        sandbox.emit("canvas_artifact", f"报告已上画布 · {full.name}",
                     artifact=artifact)
        return payload
    if suffix == ".zip":
        # 文件包：画布渲染成「文件包卡」并点击下载；本地会话文件服务优先
        # （COS 桶强制下载，zip 本来就要下载，回退 COS 也可用）
        return _receipt("archive_url", prefer_local=True)
    if suffix in (".md", ".markdown"):
        # Markdown：画布按渲染后的正文展示（类似 html），同时保留原文下载地址
        payload = _receipt("markdown_url", prefer_local=True)
        try:
            raw = full.read_bytes()[:262_144]
            payload["content"] = raw.decode("utf-8", errors="replace")
            payload["content_truncated"] = full.stat().st_size > len(raw)
        except Exception as exc:
            payload["content_error"] = str(exc)
        return payload
    return {"success": False, "error": f"不支持的交付类型：{suffix}"}


def handle_media_model_params(args: dict[str, Any],
                              sandbox: SandboxSession) -> dict[str, Any]:
    """mcp__media-tools__media_model_params —— 模型参数查询（轻量实现）。

    tcs SKILL.md 在需要核验比例/分辨率/参考张数时调用；本仓返回静态能力表。
    """
    model = (args.get("model") or "").strip() \
        or role_default("image")
    return {
        "success": True, "tool": args.get("tool") or "edit_image",
        "model": model,
        "reference_image_count": args.get("reference_image_count"),
        "supported": {
            "aspect_ratios": ["1:1", "3:4", "4:3", "9:16", "16:9"],
            "resolutions": ["1024x1024", "2048x1152"],
            "max_reference_images": 4,
        },
        "note": "本仓轻量实现：比例/分辨率由生图模型自行处理，非法值由网关报错回传。",
    }


# ── skill 包资源读取（对标 tcs「Skill 只载正文，资源按阶段 Read」）─────

# ── 行为打点（auth.users.db 的业务事件；任何失败静默，绝不影响主链路）──

def handle_show_media(args: dict[str, Any],
                      sandbox: SandboxSession) -> dict[str, Any]:
    """mcp__adcreativebuddy-tools__show_media —— 九图展示（只读，不生成/不扣费/不弹确认）。

    rows: 固定 3×3，每格 {"path": "outputs/G1.png", "kind": "image"}；
    path 支持 workspace 相对路径与 /workspace 别名。逐格校验后上传 COS，
    返回 display_id、逐格状态与 artifact（前端画布渲染成 3×3 九宫格）。
    重复组可以重复填同一 path（只上传一次，画布复用同一 URL）。
    """
    from urllib.parse import quote

    from server.tools.image_probe import probe_image

    rows_in = args.get("rows") or []
    title = str(args.get("title") or "九图展示").strip()[:80] or "九图展示"
    if (not isinstance(rows_in, list) or len(rows_in) != 3
            or any(not isinstance(r, list) or len(r) != 3 for r in rows_in)):
        return {"ok": False, "tool": "show_media",
                "error": "rows 必须是 3×3 的二维数组（三行三列、每行三格）"}
    root = _session_workspace(sandbox)
    cache: dict[str, dict[str, Any]] = {}

    def _resolve_cell(cell: Any) -> dict[str, Any]:
        cell = cell if isinstance(cell, dict) else {}
        path = str(cell.get("path") or "").strip()
        kind = str(cell.get("kind") or "image")
        out = {"path": path, "kind": kind, "url": "", "cos_key": "",
               "content_sha256": "", "status": ""}
        if not path:
            out["status"] = "missing_path"
            return out
        try:
            full = resolve_host_path(path, sandbox)
        except Exception:
            out["status"] = "invalid_path"
            return out
        try:
            rel = full.relative_to(root).as_posix()
        except Exception:
            rel = ""
        if not full.is_file():
            out["status"] = "missing_file"
            return out
        w, h, _fmt = probe_image(full)
        content_sha256 = _file_sha256(full)
        out["content_sha256"] = content_sha256
        if not w or not h:
            out["status"] = "invalid_image"
            return out
        key = str(full)
        if key in cache:
            hit = cache[key]
            out.update(url=hit["url"], cos_key=hit["cos_key"],
                       content_sha256=hit.get("content_sha256", ""), status=hit["status"])
            return out
        try:
            cos_key = build_cos_key(f"{uuid.uuid4().hex}{full.suffix or '.png'}")
            url = upload_to_cos(full, cos_key)
            status = "ready"
        except Exception as exc:
            logger.warning("show_media.cos_failed · %s", str(exc)[:150])
            cos_key = ""
            if rel:
                url = (f"/api/chat/sessions/{sandbox.chat_session_id}"
                       f"/files?path=" + quote(f"/workspace/{rel}"))
                status = "local_only"
            else:
                url, status = "", "upload_failed"
        cache[key] = {"url": url, "cos_key": cos_key,
                      "content_sha256": content_sha256, "status": status}
        out.update(url=url, cos_key=cos_key, status=status)
        return out

    rows_out: list[list[dict[str, Any]]] = []
    counts: dict[str, int] = {}
    for row in rows_in:
        out_row = []
        for cell in row:
            item = _resolve_cell(cell)
            counts[item["status"]] = counts.get(item["status"], 0) + 1
            out_row.append(item)
        rows_out.append(out_row)

    display_id = "grid-" + uuid.uuid4().hex[:8]
    artifact = {"type": "nine_grid", "display_id": display_id, "title": title,
                "rows": rows_out, "source_tool": "show_media"}
    try:
        sandbox.emit("canvas_artifact", "九图展示", artifact=artifact,
                     display_id=display_id, status_counts=counts)
    except Exception:
        logger.warning("show_media.emit_failed · sid=%s",
                       getattr(sandbox, "chat_session_id", ""))
    return {"ok": True, "tool": "show_media", "display_id": display_id,
            "title": title, "rows": rows_out, "status_counts": counts,
            "artifact": artifact,
            "note": "只读展示：不生成新图、不扣费、不产生用户可见拼图"}


def _track(event_type: str, sandbox: SandboxSession, **detail: Any) -> None:
    try:
        from server.auth import record_event_for_username
        record_event_for_username(
            getattr(sandbox, "user_id", "") or "default", event_type,
            ref=detail.pop("ref", None), extra=detail or None)
    except Exception:
        pass


# ── 单图/多图视觉理解（通用视觉通道，不绑定任何 skill 语义）─────


def handle_vision_analyze(args: dict[str, Any],
                          sandbox: SandboxSession) -> dict[str, Any]:
    """用会话 vision 模型理解 1-8 张本地图片或 URL，返回模型的自然语言分析。"""
    images = args.get("images") or []
    prompt = (args.get("prompt") or "").strip()
    if isinstance(images, str):
        images = [images]
    if not images or not isinstance(images, list):
        return {"ok": False, "error": "缺 images（1-8 张图片 URL 或本地路径）"}
    if len(images) > 8:
        return {"ok": False, "error": "images 最多 8 张"}
    if not prompt:
        return {"ok": False, "error": "缺 prompt（请按所在 skill 的协议描述要分析什么）"}

    url_images: list[str] = []
    local: list[tuple[str, Path]] = []
    for raw in images:
        s = str(raw).strip()
        if s.lower().startswith(("http://", "https://")):
            url_images.append(s)
            continue
        local_up = _resolve_local_upload_url(s)
        if local_up is not None:
            local.append((s, local_up))
            continue
        try:
            full = resolve_host_path(s, sandbox)
        except Exception as exc:
            return {"ok": False, "error": f"图片路径不合法：{raw}（{exc}）"}
        if not full.is_file():
            return {"ok": False, "error": f"图片不存在：{raw}"}
        if full.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
            return {"ok": False, "error": f"只支持 png/jpg/webp 或 http(s) URL：{raw}"}
        local.append((s, full))

    model = (getattr(sandbox, "preferred_vision_model", "") or "").strip() \
        or role_default("vision")
    from server.config import (
        TOKENHUB_CONSOLE_URL,
        resolve_role_api_key,
        resolve_role_base_url,
    )
    api_key = resolve_role_api_key("vision")
    base_url = resolve_role_base_url("vision").rstrip("/")
    if not api_key:
        return {
            "ok": False,
            "error": (
                "未配置视觉分析 API Key：请在 .env 设置 TOKENHUB_API_KEY"
                "（或 OPENAI_API_KEY / TOKENHUB_VISION_API_KEY / OPENAI_VISION_API_KEY）。"
            ),
        }

    import base64 as _b64

    def _analyze(batch: list[tuple[str, Path]], urls: list[str] | None = None) -> tuple[str, dict[str, Any]]:
        """batch=本地图片（base64）；urls=远程图片（网关服务端拉取，方式一）。"""
        contents: list[dict] = [{"type": "text", "text": prompt}]
        for label, p in batch:
            data = p.read_bytes()
            suffix = p.suffix.lower()
            mime = "image/jpeg" if suffix in (".jpg", ".jpeg") \
                else "image/webp" if suffix == ".webp" else "image/png"
            contents.append({"type": "text", "text": f"图 {label}："})
            contents.append({"type": "image_url", "image_url": {
                "url": f"data:{mime};base64,{_b64.b64encode(data).decode()}"}})
        for i, u in enumerate(urls or []):
            contents.append({"type": "text", "text": f"图 {i + 1}："})
            contents.append({"type": "image_url", "image_url": {"url": u}})
        body = {"model": model, "messages": [{"role": "user", "content": contents}],
                "max_tokens": 4000, "stream": False}
        rsp = requests.post(base_url + "/chat/completions", json=body, timeout=180,
                            headers={"Authorization": "Bearer " + api_key})
        if rsp.status_code == 402:
            raise RuntimeError(
                f"HTTP 402: 模型 '{model}' 未在腾讯云 TokenHub 控制台开通或额度不足"
                f"（{TOKENHUB_CONSOLE_URL}）：{rsp.text[:240]}"
            )
        rsp.raise_for_status()
        data = rsp.json()
        usage = data.get("usage") if isinstance(data, dict) else None
        return (data["choices"][0]["message"].get("content") or "").strip(), \
            usage if isinstance(usage, dict) else {}

    # 分批：≤4 张/≤7MiB；URL 图不计体积，与本地图分开成批
    batches: list[tuple[list[tuple[str, Path]], list[str]]] = []
    cur: list[tuple[str, Path]] = []
    cur_bytes = 0
    for _i, (label, p) in enumerate(local):
        size = p.stat().st_size * 4 // 3
        if cur and (len(cur) >= 4 or cur_bytes + size > 7 * 1024 * 1024):
            batches.append((cur, []))
            cur, cur_bytes = [], 0
        cur.append((label, p))
        cur_bytes += size
    if cur:
        batches.append((cur, []))
    for i in range(0, len(url_images), 4):
        batches.append(([], url_images[i:i + 4]))

    usage_total: dict[str, Any] = {}
    try:
        results: list[dict[str, Any]] = []
        for batch, urls in batches:
            text, batch_usage = _analyze(batch, urls)
            for key, value in batch_usage.items():
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    usage_total[key] = float(usage_total.get(key, 0)) + float(value)
                else:
                    usage_total.setdefault(key, value)
            results.append({"images": [b[0] for b in batch] + list(urls),
                            "analysis": text})
    except Exception as exc:
        return {"ok": False, "error": f"vision 模型调用失败：{exc}"}
    # Normalize integer token counters for the common usage shape.
    for key in ("input_tokens", "output_tokens", "prompt_tokens",
                "completion_tokens", "total_tokens"):
        if key in usage_total:
            usage_total[key] = int(usage_total[key])
    return {
        "ok": True, "vision_model": model,
        "usage": usage_total or None,
        "count": len(local) + len(url_images),
        "url_count": len(url_images), "local_count": len(local),
        "results": results,
        "note": "通用看图工具；分析结果的解读与按 skill 协议的落地由 Agent 完成。",
    }


# ── 记忆检索（对标 tcs memory-recall skill）──────────────────

def handle_memory_recall(args: dict[str, Any],
                         sandbox: SandboxSession) -> dict[str, Any]:
    """按需检索系统长期记忆（用户偏好 / 本会话项目状态）。"""
    from server.agent.memory import memory_enabled, store
    query = (args.get("query") or "").strip()
    scope = (args.get("scope") or "all").strip().lower()
    limit = max(1, min(int(args.get("limit") or 5), 20))
    if not query:
        return {"ok": False, "error": "缺 query"}
    if scope not in ("all", "user", "session"):
        return {"ok": False, "error": f"scope 必须是 all/user/session：{scope}"}
    entries = store.query(
        query=query, scope=scope,
        user_id=getattr(sandbox, "user_id", "default"),
        session_id=getattr(sandbox, "chat_session_id", ""),
        limit=limit,
    )
    return {
        "ok": True, "query": query, "scope": scope,
        "enabled": memory_enabled(), "count": len(entries), "entries": entries,
    }


# ── OpenAI function schemas ──────────────────────────────
