"""Session / Message 内存管理 + 可选 JSON 落盘。

落盘策略（`store_dir` 非空时启用）：
  - 每个 session 一个 `<sid>.json`，内容是 Session 的 asdict；
  - manifest 不入盘 —— 重启后由 build_default_manifest() 重新生成，
    这样改了人设 / 增删 skill 之后，老会话也能用上最新的 system_prompt；
  - 写入走 tmp + os.replace 原子替换，避免进程被杀留下半个文件。
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

from server.agent.manifest import AgentManifest

logger = logging.getLogger("adcreativebuddy.session")


@dataclass
class Message:
    idx: int
    role: str          # "user" | "assistant" | "system" | "tool"
    text: str
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    # 用于把 role=tool 的消息喂回下一轮 OpenAI chat.completions：
    # 对 role=assistant 携带 tool_calls 时，openai_assistant_dump 存完整 message
    #   dict（含 reasoning_details 等 vendor extras，供 Gemini 等模型下一轮回放用）。
    # 对 role=tool 消息，tool_call_id + text 承载 tool_result。
    openai_assistant_dump: dict[str, Any] = field(default_factory=dict)
    tool_call_id: str = ""
    events: list[dict[str, Any]] = field(default_factory=list)   # ← 外显活动时间线
    model: str = ""                                               # ← 本条消息用的模型
    sandbox_session_id: str = ""                                  # ← 关联的沙箱会话
    created_at: float = field(default_factory=time.time)


_MESSAGE_FIELDS = {f.name for f in fields(Message)}


@dataclass
class Session:
    id: str
    manifest: AgentManifest
    user_id: str = "default"
    messages: list[Message] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    last_activity: float = field(default_factory=time.time)
    title: str = ""
    # 模型偏好（对标 tcs model-preference-store），per-session 默认，可被 per-message 覆盖
    preferred_llm_model: str = ""
    preferred_image_model: str = ""
    preferred_video_model: str = ""
    preferred_vision_model: str = ""
    # 路由到特定 skill 的白名单；空列表 = 不过滤（所有 skill 都可用）
    allowed_skills: list[str] = field(default_factory=list)
    # 自动模式：媒体工具不弹确认卡 + 工具循环上限放宽（对标 tcs 无人值守）
    auto_mode: bool = False
    # 分享令牌：非空时 /share/<token> 只读视图可访问本会话（POST share 生成/轮换）
    share_token: str = ""
    # 公共会话：管理员在后台标记后，所有用户的会话列表都能看到本会话
    is_public: bool = False
    # 腾讯云 AGS 沙箱 ID（每会话复用一个云沙箱；删除会话时销毁）
    ags_sandbox_id: str = ""
    # 落盘回调，由 SessionManager 注入；append() 后触发一次写盘
    _on_change: Callable[[], None] | None = field(
        default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        # 保护 messages 追加 + save 的互斥，防止并发消息 idx 错乱或 save 覆盖。
        # 不放在 dataclass field 里，否则 asdict() 会去 deepcopy Lock 直接报错。
        self._lock = threading.Lock()

    def append(self, role: str, text: str, artifacts: list[dict] | None = None,
               tool_calls: list[dict] | None = None,
               openai_assistant_dump: dict[str, Any] | None = None,
               tool_call_id: str = "",
               events: list[dict] | None = None,
               model: str = "",
               sandbox_session_id: str = "",
               created_at: float | None = None) -> Message:
        with self._lock:
            msg = Message(
                idx=len(self.messages),
                role=role,
                text=text,
                artifacts=artifacts or [],
                tool_calls=tool_calls or [],
                openai_assistant_dump=openai_assistant_dump or {},
                tool_call_id=tool_call_id,
                events=events or [],
                model=model,
                sandbox_session_id=sandbox_session_id,
                created_at=created_at if created_at else time.time(),
            )
            self.messages.append(msg)
            self.last_activity = msg.created_at
            # 用第一条 user 消息自动生成 title（如果没手动设置）
            if not self.title and role == "user" and text:
                self.title = text[:40].strip()
            on_change = self._on_change
        # 能力市场使用计数：把本条消息里的 skill 调用增量累加到索引库（O(本轮工具数)）
        try:
            counter: dict[str, int] = {}
            for call in (tool_calls or []):
                name = str((call or {}).get("tool") or "")
                args = (call or {}).get("args") or {}
                skill = str(args.get("skill") or "").strip() if isinstance(args, dict) else ""
                if not skill:
                    continue
                if name == "Skill" or "run_skill_script" in name:
                    counter[skill] = counter.get(skill, 0) + 1
            if counter:
                from server.agent.session_index import get_index
                get_index().bump_skills(counter)
        except Exception:
            logger.exception("session.skill_usage_bump_fail · sid=%s", self.id)
        if on_change is not None:
            # 在锁外调回调；save 本身是整体覆盖写（tmp + os.replace），
            # 多次 flush 的顺序由各自线程调度决定——至少单条消息的追加是原子的。
            try:
                on_change()
            except Exception:
                logger.exception("session.flush_fail · sid=%s", self.id)
        return msg


class SessionManager:
    """内存 dict + 可选 JSON 落盘。store_dir=None 时等同于原来的纯内存行为。"""

    def __init__(self, store_dir: Path | str | None = None) -> None:
        self._store: dict[str, Session] = {}
        self._lock = threading.Lock()
        self.store_dir = Path(store_dir) if store_dir else None
        # 每会话最后一次「我们自己写盘」的 mtime：磁盘 mtime 比它新 = 外部改动
        # （脚本复制/迁移会话、手工改归属），按需热加载，避免必须重启服务。
        self._mtimes: dict[str, float] = {}
        self._manifest_factory: Callable[[], AgentManifest] | None = None
        if self.store_dir is not None:
            self.store_dir.mkdir(parents=True, exist_ok=True)

    # ── 持久化 ──

    def _path(self, sid: str) -> Path:
        assert self.store_dir is not None
        return self.store_dir / f"{sid}.json"

    def save(self, session: Session) -> None:
        """整会话覆盖写盘（tmp + os.replace，避免半截文件）。"""
        if self.store_dir is None:
            return
        data = asdict(session)
        data.pop("manifest", None)      # 人设不入盘，重启后重建
        data.pop("_on_change", None)
        path = self._path(session.id)
        # tmp 名带上线程 id：kernel 线程和事件循环都可能触发 save，同一 session
        # 并发写时共用固定 tmp 名会互相截断；各自写各自的 tmp，os.replace 仍原子。
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
            try:
                self._mtimes[session.id] = path.stat().st_mtime
            except OSError:
                pass
            # 同步「会话索引表」：首页列表只查这张小表，不再逐个读会话 JSON
            try:
                from server.agent.session_index import get_index, row_of
                get_index().upsert(row_of(session))
            except Exception:
                logger.exception("session.index_sync_fail · sid=%s", session.id)
        except Exception:
            logger.exception("session.save_fail · sid=%s", session.id)
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass

    def _load_one(self, path: Path,
                  manifest_factory: Callable[[], AgentManifest]) -> Session | None:
        """读单个 session 文件进内存（覆盖同 id 旧对象），返回 Session 或 None。"""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            logger.warning("session.load_skip · 坏文件 %s", path.name)
            return None
        sid = data.get("id") or path.stem
        messages = [
            Message(**{k: v for k, v in m.items() if k in _MESSAGE_FIELDS})
            for m in data.get("messages", [])
        ]
        session = Session(
            id=sid,
            manifest=manifest_factory(),
            user_id=data.get("user_id", "default"),
            messages=messages,
            created_at=data.get("created_at", time.time()),
            last_activity=data.get("last_activity", time.time()),
            title=data.get("title", ""),
            preferred_llm_model=data.get("preferred_llm_model", ""),
            preferred_image_model=data.get("preferred_image_model", ""),
            preferred_video_model=data.get("preferred_video_model", ""),
            preferred_vision_model=data.get("preferred_vision_model", ""),
            allowed_skills=list(data.get("allowed_skills") or []),
            auto_mode=bool(data.get("auto_mode", False)),
            share_token=str(data.get("share_token") or ""),
            is_public=bool(data.get("is_public", False)),
            ags_sandbox_id=str(data.get("ags_sandbox_id") or ""),
        )
        session._on_change = lambda s=session: self.save(s)
        with self._lock:
            self._store[sid] = session
            try:
                self._mtimes[sid] = path.stat().st_mtime
            except OSError:
                pass
        try:
            from server.agent.session_index import get_index, row_of
            get_index().upsert(row_of(session))
        except Exception:
            logger.exception("session.index_sync_fail · sid=%s", sid)
        return session

    def load_from_disk(self, manifest_factory: Callable[[], AgentManifest]) -> int:
        """启动时把磁盘上的 session 读回内存，返回加载条数。"""
        self._manifest_factory = manifest_factory
        if self.store_dir is None or not self.store_dir.exists():
            return 0
        loaded = 0
        for path in sorted(self.store_dir.glob("*.json")):
            if self._load_one(path, manifest_factory) is not None:
                loaded += 1
        logger.info("session.load_from_disk · dir=%s loaded=%d",
                    self.store_dir, loaded)
        # 重建会话索引表：首页列表后续只查 DB
        try:
            from server.agent.session_index import get_index, row_of
            with self._lock:
                rows = [row_of(s) for s in self._store.values()]
            get_index().rebuild(rows)
            # 顺带重建「skill 使用次数」（从内存里的 tool_calls 统计，不再扫盘）
            counter: dict[str, int] = {}
            for sess in list(self._store.values()):
                for msg in getattr(sess, "messages", []):
                    for call in (getattr(msg, "tool_calls", None) or []):
                        name = str((call or {}).get("tool") or "")
                        args = (call or {}).get("args") or {}
                        skill = str(args.get("skill") or "").strip() if isinstance(args, dict) else ""
                        if skill and (name == "Skill" or "run_skill_script" in name):
                            counter[skill] = counter.get(skill, 0) + 1
            get_index().rebuild_skill_usage(counter)
        except Exception:
            logger.exception("session.index_rebuild_fail")
        return loaded

    def refresh_from_disk(self, manifest_factory: Callable[[], AgentManifest] | None = None,
                          skip: Callable[[str], bool] | None = None) -> int:
        """热加载磁盘上的新增/被外部改动的会话（不必重启服务）。

        - 新增文件（脚本复制出来的会话）→ 直接加载
        - mtime 比「我们自己最后写盘时间」新 → 视为外部改动（如改归属）→ 重载
        - skip(sid) 返回 True 的会话跳过（例如正在跑的 turn，避免内存/磁盘错乱）
        """
        mf = manifest_factory or self._manifest_factory
        if mf is None or self.store_dir is None or not self.store_dir.exists():
            return 0
        self._manifest_factory = mf
        n = 0
        try:
            paths = list(self.store_dir.glob("*.json"))
        except OSError:
            return 0
        for path in paths:
            sid = path.stem
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            if sid in self._store:
                known_mtime = self._mtimes.get(sid, 0.0)
                if mtime <= known_mtime + 1e-3:      # 就是我们自己写的，跳过
                    continue
                if skip is not None and skip(sid):
                    continue
            if self._load_one(path, mf) is not None:
                n += 1
        if n:
            logger.info("session.hot_reload · dir=%s loaded=%d", self.store_dir, n)
        return n

    def create(self, manifest: AgentManifest,
               user_id: str = "default",
               preferred_llm_model: str = "",
               preferred_image_model: str = "",
               preferred_video_model: str = "",
               preferred_vision_model: str = "",
               allowed_skills: list[str] | None = None,
               auto_mode: bool = False,
               title: str = "") -> Session:
        sid = f"sess-{uuid.uuid4().hex[:16]}"
        session = Session(
            id=sid, manifest=manifest,
            user_id=user_id or "default",
            preferred_llm_model=preferred_llm_model,
            preferred_image_model=preferred_image_model,
            preferred_video_model=preferred_video_model,
            preferred_vision_model=preferred_vision_model,
            allowed_skills=list(allowed_skills or []),
            auto_mode=bool(auto_mode),
            title=title,
        )
        with self._lock:
            self._store[sid] = session
        session._on_change = lambda s=session: self.save(s)
        self.save(session)
        return session

    def get(self, sid: str) -> Session | None:
        with self._lock:
            found = self._store.get(sid)
        if found is not None:
            return found
        # 内存里没有：可能是脚本刚复制/迁移进来的会话 → 按需从磁盘加载
        if self.store_dir is not None and self._manifest_factory is not None:
            path = self._path(sid)
            if path.exists():
                return self._load_one(path, self._manifest_factory)
        return None

    def get_by_share_token(self, token: str) -> Session | None:
        """按分享令牌找会话（只读分享视图用；token 不可枚举）。"""
        if not token:
            return None
        with self._lock:
            for s in self._store.values():
                if s.share_token and s.share_token == token:
                    return s
        return None

    def list_all(self) -> list[Session]:
        """按 last_activity 倒序返回所有 session（最近活跃的在前）。"""
        with self._lock:
            items = list(self._store.values())
        items.sort(key=lambda s: s.last_activity, reverse=True)
        return items

    def list_for_user(self, user_id: str) -> list[Session]:
        return [s for s in self.list_all() if s.user_id == (user_id or "default")]

    def delete(self, sid: str) -> Session | None:
        """删除并返回被删对象（调用方拿到后可清理 workspace）。同时删磁盘文件与索引行。"""
        with self._lock:
            removed = self._store.pop(sid, None)
            self._mtimes.pop(sid, None)
        if removed is not None and self.store_dir is not None:
            try:
                self._path(sid).unlink(missing_ok=True)
            except Exception:
                logger.warning("session.unlink_fail · sid=%s", sid)
        try:
            from server.agent.session_index import get_index
            get_index().delete(sid)
        except Exception:
            logger.exception("session.index_delete_fail · sid=%s", sid)
        return removed
