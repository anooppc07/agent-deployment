"""Multi-agent workflow: a drafter answers, a reviewer checks the draft against the approved facts and gives the final answer.

ORCHESTRATION_PATTERN picks how they work together:
- sequential (default): drafter, then reviewer. The caller sees only the reviewer's final text.
- group-chat: they take turns for a fixed number of rounds. The caller sees every turn.
build_server(client_for, pattern) holds all the behaviour and touches no Azure, so the tests and local/run_local.py can give it a
fake model. Do NOT set store:false here: the host keeps the conversation.
"""
import os
from pathlib import Path

from agent_framework_foundry_hosting import ResponsesHostServer, WorkflowTurn

from orchestration_flow import StreamAgent, build_group_chat, build_sequential
from run_record import RunRecord, TraceToGateway
from settings import client_factory, configure_logging

INSTRUCTIONS = (Path(__file__).parent / "instructions.md").read_text(encoding="utf-8")

PATTERNS = ("sequential", "group-chat")
MAX_ROUNDS = 4  # drafter, reviewer, drafter, reviewer


def pattern_from_env(value: str | None) -> str:
    """ORCHESTRATION_PATTERN: unset or blank means sequential; anything else must be exactly one of PATTERNS."""
    if value is None or not value.strip():
        return "sequential"
    if value not in PATTERNS:
        raise RuntimeError(f"ORCHESTRATION_PATTERN is {value!r}, which is not one of: {', '.join(PATTERNS)}.")
    return value


async def parse_response(request) -> WorkflowTurn:
    """Start a turn from the user's text. A blank request is answered by the workflow, not here.

    Raising here would reach the caller as a generic server_error, indistinguishable from an outage.
    """
    return WorkflowTurn(input=await request.get_input_text() or " ")


def make_workflow(client_for, pattern: str):
    """The factory the host calls for every request: a FRESH workflow each time (workflows are not shared across requests),
    with the same executor ids each time, so a checkpoint can be restored into it."""
    def build(request):
        def agent(name: str, role: str) -> StreamAgent:
            # Both agents get the same rules and facts, so the reviewer can check the draft and refuse on its own.
            instructions = f"{INSTRUCTIONS}\nYour role\n{role}"
            return StreamAgent(client=client_for(name), name=name, instructions=instructions,
                               middleware=[RunRecord(instructions), TraceToGateway()])

        if pattern == "group-chat":
            # In a group chat every agent sees the whole conversation. Give each a different job, or they repeat each other.
            drafter = agent("drafter", "- You write the draft. On your first turn, write one short draft that answers the user. "
                            "On later turns, apply the reviewer's feedback and reply with the revised draft only.")
            reviewer = agent("reviewer", "- You give feedback and never rewrite the draft. Reply with one sentence that names "
                             "one concrete change. Do not repeat earlier feedback.")
            order = ["drafter", "reviewer"]
            return build_group_chat([drafter, reviewer], max_rounds=MAX_ROUNDS,
                                    selection_func=lambda s: order[s.current_round % len(order)])
        drafter = agent("drafter", "- You write the draft answer to the user's message. A reviewer checks it next.")
        reviewer = agent("reviewer", "- You check the draft above against the approved facts and the rules, and correct it. "
                         "Reply with the final answer to the user only. Do not mention the draft or the review.")
        return build_sequential([drafter, reviewer])
    return build


def build_server(client_for, pattern: str = "sequential") -> ResponsesHostServer:
    """client_for(name) returns the chat client of the agent of that name. It must be a new one on every call: the host refuses a
    client it has seen in an earlier request."""
    return ResponsesHostServer(workflow=make_workflow(client_for, pattern), parse_response=parse_response)


if __name__ == "__main__":
    configure_logging()
    build_server(client_factory(), pattern_from_env(os.environ.get("ORCHESTRATION_PATTERN"))).run()
