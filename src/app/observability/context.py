"""LLM 调用上下文：谁在调、属于哪场会话、处于哪个场景。

为什么用 ContextVar 而不是函数参数：
- 场景信息（judge / director / briefing / diagnosis）在业务函数内部才知道，
  逐层透传会污染所有签名；
- 用户与会话在服务入口才知道，而 `chat()` 是叶子节点，不该反向依赖业务。

ContextVar 与线程/协程绑定：FastAPI 的同步端点跑在 threadpool，SSE 生成器
也在同一线程内执行，因此服务入口 `with llm_scope(user_id=..., session_id=...)`
包住的范围里，所有下游 `chat()` 都能读到。
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_UNSET = object()

user_id_var: ContextVar[int | None] = ContextVar("llm_user_id", default=None)
session_id_var: ContextVar[int | None] = ContextVar("llm_session_id", default=None)
scene_var: ContextVar[str] = ContextVar("llm_scene", default="unknown")


def current_user_id() -> int | None:
    return user_id_var.get()


def current_session_id() -> int | None:
    return session_id_var.get()


def current_scene() -> str:
    return scene_var.get()


@contextmanager
def llm_scope(
    *,
    user_id: int | None | object = _UNSET,
    session_id: int | None | object = _UNSET,
    scene: str | None = None,
) -> Iterator[None]:
    """在 with 范围内绑定调用上下文；嵌套时逐层恢复。

    只传想覆盖的字段：例如服务入口绑 user/session，判卷函数内层只绑 scene。
    """
    tokens = []
    if user_id is not _UNSET:
        tokens.append((user_id_var, user_id_var.set(user_id)))  # type: ignore[arg-type]
    if session_id is not _UNSET:
        tokens.append((session_id_var, session_id_var.set(session_id)))  # type: ignore[arg-type]
    if scene is not None:
        tokens.append((scene_var, scene_var.set(scene)))
    try:
        yield
    finally:
        for var, token in reversed(tokens):
            var.reset(token)


@contextmanager
def llm_scene(scene: str) -> Iterator[None]:
    """只切换场景的语法糖。"""
    token = scene_var.set(scene)
    try:
        yield
    finally:
        scene_var.reset(token)
