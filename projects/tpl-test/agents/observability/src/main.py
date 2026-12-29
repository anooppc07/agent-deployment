"""Observability agent: an agent with a tool that leaves one record of each run for monitoring and audit.

build_server(client) holds all the behaviour and touches no Azure, so the tests and local/run_local.py can give it a fake model.
"""
import os
from pathlib import Path

from agent_framework_foundry_hosting import ResponsesHostServer

from guards import RejectBlankInput, SafeAgent
from run_record import RunRecord, TraceToGateway
from settings import client_factory, configure_logging
from tools import request_due_date

INSTRUCTIONS = (Path(__file__).parent / "instructions.md").read_text(encoding="utf-8")


def build_server(client) -> ResponsesHostServer:
    agent = SafeAgent(
        client=client,
        instructions=INSTRUCTIONS,
        tools=[request_due_date],
        # RunRecord comes first: it must also see the runs that a guard stops.
        middleware=[RunRecord(INSTRUCTIONS, os.getenv("AZURE_AI_MODEL_DEPLOYMENT_NAME", "")), RejectBlankInput(), TraceToGateway()],
        default_options={"store": False},      # the host keeps the conversation, so the model service does not store it
    )
    return ResponsesHostServer(agent)


if __name__ == "__main__":
    configure_logging()
    build_server(client_factory()()).run()
