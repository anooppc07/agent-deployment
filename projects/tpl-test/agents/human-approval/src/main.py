"""Human approval: the agent drafts, pauses, and gives out the result only after a person approves it.

build_server(client) holds all the behaviour and touches no Azure, so the tests and local/run_local.py can give it a fake model.
Do NOT set store:false here: the pause is kept in the host's checkpoint store, and a reply continues it.
"""
from agent_framework_foundry_hosting import CheckpointStoreProvider, ResponsesHostServer, WorkflowTurn

from review_flow import Decision, Job, ReviewRequest, make_workflow
from settings import client_factory, configure_logging

# The host stores the pause in a checkpoint and refuses application types that are not listed here. Checkpoints are
# pickled, so this list is a security control: add a type only if it is yours and you mean to store it.
ALLOWED_CHECKPOINT_TYPES = [f"{t.__module__}:{t.__qualname__}" for t in (Job, ReviewRequest, Decision)]

REPLY_ITEM_TYPES = {"function_call_output", "mcp_approval_response"}


async def parse_response(request):
    """Reply to the pending review, or start a new job. The host needs exactly one of the two.

    `get_workflow_responses()` checks each reply against the stored pause (unknown, duplicate, stale and partial replies are
    rejected before any handler runs), then the workflow resumes.
    """
    items = await request.get_input_items()
    if any(isinstance(i, dict) and i.get("type") in REPLY_ITEM_TYPES for i in items):
        replies = await request.get_workflow_responses()
        # Only one review can be pending, so there is one reply. Always overwrite: the caller could have sent this field too.
        call_id = next(i.get("call_id", "") for i in items if isinstance(i, dict) and i.get("type") in REPLY_ITEM_TYPES)
        for decision in replies.values():
            decision.call_id = call_id
        return WorkflowTurn(responses=replies)
    text = (await request.get_input_text() or "").strip()
    return WorkflowTurn(input=Job(task=text))


def build_server(client) -> ResponsesHostServer:
    """The whole agent on a given chat client. main() passes the real one; tests and local/run_local.py pass a fake."""
    return ResponsesHostServer(
        workflow=make_workflow(client),
        parse_response=parse_response,
        checkpoint_store_provider=CheckpointStoreProvider(allowed_checkpoint_types=ALLOWED_CHECKPOINT_TYPES),
    )


if __name__ == "__main__":
    configure_logging()
    build_server(client_factory()()).run()
