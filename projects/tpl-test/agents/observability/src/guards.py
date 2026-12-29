"""Two guards every agent of this template set has: blank input never reaches the model, and errors never reach the caller."""
import logging

from agent_framework import (Agent, AgentContext, AgentMiddleware, AgentResponse, AgentResponseUpdate, Content, Message,
                             MiddlewareTermination, ResponseStream)

log = logging.getLogger(__name__)

REJECTED = "REJECTED: input must be a non-empty string"
MODEL_FAILED = "The model call failed. See the agent's logs."


class RejectBlankInput(AgentMiddleware):
    """Answer a blank request with REJECTED and no model call. The reply is a normal, completed response: the host turns an
    exception into a generic server_error that a caller cannot tell from an outage."""

    async def process(self, context: AgentContext, call_next):
        last = [m.text for m in context.messages if m.role == "user"][-1:]
        if last and (last[0] or "").strip():
            await call_next()
            return
        if context.stream:      # the host always runs the agent in streaming mode
            async def refusal():
                yield AgentResponseUpdate(role="assistant", contents=[Content.from_text(REJECTED)])
            context.result = ResponseStream(refusal(), finalizer=AgentResponse.from_updates)
        else:
            context.result = AgentResponse(messages=[Message("assistant", [REJECTED])])
        raise MiddlewareTermination()


class SafeAgent(Agent):
    """An Agent whose errors reach the caller as one generic line. The host copies the exception text into the response, and a
    model error can carry the endpoint or a request id. The real exception is logged here."""

    def run(self, *args, stream=False, **kwargs):
        inner = super().run(*args, stream=stream, **kwargs)
        if not stream:
            async def once():
                try:
                    return await inner
                except Exception:
                    log.exception("model call failed")
                    raise RuntimeError(MODEL_FAILED) from None
            return once()

        async def updates():
            try:
                async for update in inner:
                    yield update
                await inner.get_final_response()       # lets the inner stream finish its own result hooks
            except Exception:
                log.exception("model call failed")
                raise RuntimeError(MODEL_FAILED) from None
        return ResponseStream(updates(), finalizer=AgentResponse.from_updates)
