"""One record of each run: which agent version ran, which tools it chose, and how the run ended. Never what was said.

The record is a log line with a custom event name, so Application Insights keeps it in the table customEvents under the run's trace
ID. The hosting package adds the agent's name, version and ID. Add both classes to any agent: see "The run record" in the README.
"""
import json
import logging
import os
import sys
import time
from collections.abc import Awaitable, Callable
from hashlib import sha256

from agent_framework import AgentContext, AgentMiddleware, ChatContext, ChatMiddleware, MiddlewareTermination
from opentelemetry import baggage, trace
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

EVENT = "agent.run"
SCHEMA_VERSION = "1"        # raise it when you add, rename or remove a field
MOST_TOOL_CALLS = 50        # listed by name in one record; tool_call_count has the real number

log = logging.getLogger("agent.records")
log.setLevel(logging.INFO)  # LOG_LEVEL must not turn the record off


class RunRecord(AgentMiddleware):
    """Put it FIRST in `middleware`, so that it also sees a run that another middleware stops."""

    def __init__(self, instructions: str):
        self._fixed = {"instructions_version": sha256(instructions.encode()).hexdigest()[:12],
                       "model": os.getenv("AZURE_AI_MODEL_DEPLOYMENT_NAME", "")}

    async def process(self, context: AgentContext, call_next: Callable[[], Awaitable[None]]) -> None:
        run = _Run({"step": getattr(context.agent, "name", None) or "", **self._fixed})
        try:
            with run.as_current():
                await call_next()
        except MiddlewareTermination:       # a guard answered in the model's place
            run.end("refused")
            raise
        except BaseException as error:
            run.end("failed", error)
            raise
        if not context.stream:
            run.see(context.result.messages, context.result.usage_details)
            run.end("completed")
            return

        def watch(update):
            if update.contents:     # a last update that still says "running" means that the answer was cut off
                run.cut_off = getattr(update, "continuation_token", None) is not None
            run.see([update])
            return update

        def finished(response):
            run.finished = True
            run.usage = response.usage_details
            return response

        # The stream is read later. The cleanup hook also runs when the model fails or the caller hangs up.
        stream = context.result.with_pull_context_manager(run.as_current)
        stream.with_transform_hook(watch).with_result_hook(finished).with_cleanup_hook(run.end_of_stream)


class TraceToGateway(ChatMiddleware):
    """Send the run's trace ID with each model call, so that the call can be joined to the run."""

    async def process(self, context: ChatContext, call_next: Callable[[], Awaitable[None]]) -> None:
        headers = dict(context.kwargs.get("extra_headers") or {})
        TraceContextTextMapPropagator().inject(headers)
        context.kwargs = {**context.kwargs, "extra_headers": headers}
        await call_next()


class _Run:
    def __init__(self, fixed: dict):
        self._fixed, self._started, self._written = fixed, time.monotonic(), False
        self._names: dict[str, str] = {}        # call ID -> tool
        self._outcomes: dict[str, str] = {}     # call ID -> ok or error
        self.finished, self.cut_off, self.usage = False, False, None
        # The hosting package puts the IDs of the request in the context. The run ID is the ID of the response or the invocation.
        self._run_id = str(baggage.get_baggage("azure.ai.agentserver.response_id")
                           or baggage.get_baggage("azure.ai.agentserver.invocation_id") or "")
        self._conversation_id = str(baggage.get_baggage("azure.ai.agentserver.conversation_id") or "")
        # The span that holds all others of this run. It continues the caller's trace if the call brought one.
        self._span = trace.get_tracer("agent.records").start_span(EVENT, attributes={"run_id": self._run_id})

    def as_current(self):
        """Spans and log lines written inside this block belong to the run."""
        return trace.use_span(self._span, end_on_exit=False, record_exception=False, set_status_on_exception=False)

    def see(self, messages, usage=None) -> None:
        self.usage = usage or self.usage
        for content in (c for message in messages for c in message.contents):
            if content.type == "function_call" and content.call_id and content.name:
                self._names[content.call_id] = content.name
            elif content.type == "function_result" and content.call_id:
                self._outcomes[content.call_id] = "error" if content.exception else "ok"

    def end_of_stream(self) -> None:
        completed = self.finished and not self.cut_off
        self.end("completed" if completed else "failed", None if self.finished else sys.exception())

    def end(self, outcome: str, error: BaseException | None = None) -> None:
        if self._written:
            return
        self._written = True
        tools = [{"name": name, "outcome": self._outcomes.get(call, "no result")} for call, name in self._names.items()]
        usage = self.usage or {}
        record = {
            "schema_version": SCHEMA_VERSION,
            "run_id": self._run_id,
            "conversation_id": self._conversation_id,
            "trace_id": trace.format_trace_id(self._span.get_span_context().trace_id),
            **self._fixed,
            "outcome": outcome,
            "error_type": type(error).__name__ if error else "",    # the type only: an error's text can hold data
            "tool_calls": json.dumps(tools[:MOST_TOOL_CALLS]),
            "tool_call_count": len(tools),
            "input_tokens": usage.get("input_token_count") or 0,
            "output_tokens": usage.get("output_token_count") or 0,
            "duration_ms": round((time.monotonic() - self._started) * 1000),
        }
        with self.as_current():
            log.info("agent run %s: %s", self._run_id, outcome, extra={"microsoft.custom_event.name": EVENT, **record})
        self._span.set_attribute("outcome", outcome)
        if outcome == "failed":
            self._span.set_status(trace.StatusCode.ERROR)
        self._span.end()
