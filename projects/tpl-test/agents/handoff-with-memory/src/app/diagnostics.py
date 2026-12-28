"""Make failed turns diagnosable.

The Foundry host logs a failed native workflow turn as only
"Native Responses workflow failed during <phase> (<ExceptionType>)", with no traceback, and
then blocks that conversation's workflow lineage for good. Without a traceback of our own,
an intermittent failure can't be explained afterwards.

FailureLoggingMiddleware is attached to every agent. It logs the full traceback, the agent,
the hashed scope and the exception chain before re-raising. It never swallows the error,
because the host's blocking is what prevents a change from being replayed.
"""
from __future__ import annotations

import logging
import time
from typing import Awaitable, Callable

from agent_framework import AgentContext, AgentMiddleware

log = logging.getLogger("agents.failures")


class FailureLoggingMiddleware(AgentMiddleware):
    def __init__(self, agent_name: str, scope_key: str):
        self.agent_name = agent_name
        self.scope_key = scope_key  # hashed, never a raw id

    def _log(self, exc: BaseException, started: float, context: AgentContext) -> None:
        chain, cur = [], exc
        while cur is not None and len(chain) < 6:
            chain.append(f"{type(cur).__module__}.{type(cur).__name__}: {str(cur)[:300]}")
            cur = cur.__cause__ or cur.__context__
        log.error(
            "agent run failed agent=%s scope=%s after=%.1fs stream=%s chain=%s",
            self.agent_name, self.scope_key, time.monotonic() - started,
            getattr(context, "stream", None), " <- ".join(chain),
            exc_info=(type(exc), exc, exc.__traceback__),
        )

    async def process(self, context: AgentContext, call_next: Callable[[], Awaitable[None]]) -> None:
        started = time.monotonic()
        try:
            await call_next()
        except Exception as exc:
            self._log(exc, started, context)
            raise
        # A streaming run returns its stream here BEFORE any chunk is pulled, so a model error is raised later, while the
        # host reads the stream, and the try above never sees it (the turn failed and nothing was logged). Watch
        # each pull of the stream as well.
        stream = getattr(context, "result", None) if getattr(context, "stream", False) else None
        if stream is not None and hasattr(stream, "with_pull_context_manager"):
            stream.with_pull_context_manager(lambda: _LogOnError(self, started, context))


class _LogOnError:
    """Wraps one pull of a stream: logs the exception that pull raises, then lets it continue."""

    def __init__(self, owner: FailureLoggingMiddleware, started: float, context: AgentContext):
        self._owner, self._started, self._context = owner, started, context

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        # StopAsyncIteration is how every stream ENDS, and it is an Exception subclass: it is not a failure.
        if exc is not None and isinstance(exc, Exception) and not isinstance(exc, StopAsyncIteration):
            self._owner._log(exc, self._started, self._context)
        return False


def configure_logging(level: str = "INFO") -> None:
    """Tracebacks to stdout (Container Apps / Foundry capture it). Call once at startup."""
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("agent_framework_foundry_hosting").setLevel(logging.INFO)
