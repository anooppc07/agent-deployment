"""Let a real model's streamed answer through the host.

A real model's stream opens with empty updates that the framework tags with a continuation_token ("still running in the
background"), and the host refuses any tagged update: every question failed with "Native workflow execution failed". This agent
never asks for a background answer, so the tag is dropped. A stream whose last update with content is STILL tagged was cut off:
it fails like a model error instead of passing as a complete answer.

This is a middleware, not an Agent subclass, because HandoffBuilder copies every participant into a plain Agent and keeps only its
middleware.
"""
from __future__ import annotations

import logging
from typing import Awaitable, Callable

from agent_framework import AgentContext, AgentMiddleware

log = logging.getLogger("agents.failures")


class ModelStreamMiddleware(AgentMiddleware):
    async def process(self, context: AgentContext, call_next: Callable[[], Awaitable[None]]) -> None:
        await call_next()
        if not context.stream or context.result is None:
            return
        cut_off = False

        def drop_tag(update):
            nonlocal cut_off
            if update.contents:
                cut_off = update.continuation_token is not None
            update.continuation_token = None
            return update

        def refuse_cut_off(response):
            if cut_off:   # the host logs only the type of an error, so say here what happened
                log.error("the model's response was cut off agent=%s", getattr(context.agent, "name", None))
                raise RuntimeError("The model's response did not finish.")
            return response

        context.result.with_transform_hook(drop_tag).with_result_hook(refuse_cut_off)
