# Adapted from microsoft-foundry/foundry-samples (Copyright (c) Microsoft, MIT licence).
"""The review workflow: draft -> pause for review -> approve | revise | reject.

The workflow pauses with `ctx.request_info(...)` and resumes in a `@response_handler`. The model comes in through
`make_workflow(client)`, so the code that runs in the container and the code the tests run are the same; only the client differs.

Wire format (Responses protocol, Agent Framework host): the pause is a `function_call` output item. Reply with a
`function_call_output` whose `output` is JSON for `Decision`. See the README.

What the caller receives, and why:
- A new task returns TWO items: a `message` ("PREVIEW: ...") and then the `function_call` that holds the draft. The platform's
  smoke test and evaluation gate read only `message` items. The preview does not repeat the draft.
- A blank task is answered with REJECTED and no model call: the host forwards blank input to the model.
- A rejection is a normal, completed response starting REJECTED, because the host turns an exception into a generic failure
  the caller cannot tell from an outage.
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from agent_framework import (Agent, Executor, Message, WorkflowBuilder, WorkflowContext, handler,
                             response_handler)
from opentelemetry import baggage, trace

from run_record import RunRecord, TraceToGateway

MAX_REVISIONS = 5  # a reviewer cannot loop the model forever; the 6th "revise" is turned into a rejection
WORKFLOW_NAME = "human-in-the-loop-v1"
REJECTED = "REJECTED: no draft was published."
REJECTED_BLANK = "REJECTED: the task is empty."

audit_log = logging.getLogger("agent.decisions")
audit_log.setLevel(logging.INFO)  # decisions are always logged, also when LOG_LEVEL is WARNING or ERROR

DRAFT_INSTRUCTIONS = (Path(__file__).parent / "instructions.md").read_text(encoding="utf-8")


@dataclass
class ReviewRequest:
    """What the reviewer sees. Sent to the client as the pending function call's arguments."""

    draft: str
    round: int


@dataclass
class Decision:
    """What the reviewer sends back. `feedback` is used only for `revise`."""

    action: Literal["approve", "revise", "reject"]
    feedback: str = ""
    call_id: str = ""  # for the decision log; main.py sets it, whatever the caller sent


@dataclass
class Job:
    task: str
    history: list[dict] = field(default_factory=list)  # [{"draft": ..., "feedback": ...}] for each rejected draft
    draft: str = ""


def log_decision(call_id: str, action: str, outcome: str, round_: int) -> None:
    """One record per decision: a log line, and the custom event agent.decision in Application Insights.

    Never the task, the draft or the feedback. It cannot say who decided: see the README.
    """
    trace_id = trace.format_trace_id(trace.get_current_span().get_span_context().trace_id)
    record = {"schema_version": "1", "call_id": call_id, "action": action, "outcome": outcome, "round": round_, "trace_id": trace_id,
              "run_id": str(baggage.get_baggage("azure.ai.agentserver.response_id") or ""),
              "conversation_id": str(baggage.get_baggage("azure.ai.agentserver.conversation_id") or "")}
    audit_log.info("review decision at=%s call_id=%s action=%s outcome=%s round=%d trace_id=%s",
                   datetime.now(timezone.utc).isoformat(timespec="seconds"), call_id, action, outcome, round_, trace_id,
                   extra={"microsoft.custom_event.name": "agent.decision", **record})


class Drafter(Executor):
    def __init__(self, agent: Agent):
        super().__init__(id="drafter")
        self._agent = agent

    @handler
    async def draft(self, job: Job, ctx: WorkflowContext[Job, str]) -> None:
        if not job.task.strip():       # the host forwards blank input to the model: stop here, before any model call
            await ctx.yield_output(REJECTED_BLANK)
            return
        messages = [Message("user", [f"Task: {job.task}"])]
        for past in job.history:
            messages.append(Message("assistant", [past["draft"]]))
            messages.append(Message("user", [f"Revision feedback: {past['feedback']}"]))
        job.draft = (await self._agent.run(messages)).text
        await ctx.send_message(job)


class Reviewer(Executor):
    def __init__(self):
        super().__init__(id="reviewer")
        self._job: Job | None = None

    @handler
    async def ask(self, job: Job, ctx: WorkflowContext[Job, str]) -> None:
        self._job = job
        round_ = len(job.history) + 1
        await ctx.yield_output(f"PREVIEW: a draft is ready for your review (round {round_}). Answer the pending request_info.")
        await ctx.request_info(ReviewRequest(job.draft, round_), Decision)

    @response_handler
    async def decided(self, request: ReviewRequest, decision: Decision, ctx: WorkflowContext[Job, str]) -> None:
        job = self._job
        if job is None:
            raise RuntimeError("review answered but no job is pending; checkpoint was not restored")
        round_ = len(job.history) + 1
        if decision.action == "approve":
            log_decision(decision.call_id, decision.action, "approved", round_)
            await ctx.yield_output(job.draft)
        elif decision.action == "revise" and decision.feedback.strip() and len(job.history) < MAX_REVISIONS:
            log_decision(decision.call_id, decision.action, "revision_requested", round_)
            job.history.append({"draft": job.draft, "feedback": decision.feedback})
            await ctx.send_message(job)
        else:
            # reject, an empty revise, or too many revisions: stop without publishing anything
            log_decision(decision.call_id, decision.action, "rejected", round_)
            await ctx.yield_output(REJECTED)

    # The host checkpoints at every pause, so state must survive a process restart.
    async def on_checkpoint_save(self) -> dict:
        j = self._job
        return {"job": None if j is None else {"task": j.task, "history": j.history, "draft": j.draft}}

    async def on_checkpoint_restore(self, state: dict) -> None:
        j = state.get("job")
        self._job = Job(j["task"], j["history"], j["draft"]) if j else None


def make_workflow(client):
    """The factory the host calls for every request: a FRESH workflow each time (workflows are not shared across requests),
    with the same executor ids each time, so a pause can be resumed by a later request."""
    def build(request):
        drafter = Drafter(Agent(client=client, instructions=DRAFT_INSTRUCTIONS, name="drafter",
                                middleware=[RunRecord(DRAFT_INSTRUCTIONS), TraceToGateway()]))
        reviewer = Reviewer()
        return (
            WorkflowBuilder(name=WORKFLOW_NAME, start_executor=drafter, output_from=[drafter, reviewer])
            .add_edge(drafter, reviewer)
            .add_edge(reviewer, drafter)
            .build()
        )
    return build
