"""Custom-code agent: instructions, a model and your own Python tool.

build_server(client) holds all the behaviour and touches no Azure, so the tests and local/run_local.py can give it a fake model.
"""
from pathlib import Path

from agent_framework_foundry_hosting import ResponsesHostServer

from guards import RejectBlankInput, SafeAgent
from settings import client_factory, configure_logging
from tools import request_due_date

INSTRUCTIONS = (Path(__file__).parent / "instructions.md").read_text(encoding="utf-8")


def build_server(client) -> ResponsesHostServer:
    agent = SafeAgent(
        client=client,
        instructions=INSTRUCTIONS,
        tools=[request_due_date],
        middleware=[RejectBlankInput()],
        default_options={"store": False},      # the host keeps the conversation, so the model service does not store it
    )
    return ResponsesHostServer(agent)


if __name__ == "__main__":
    configure_logging()
    build_server(client_factory()()).run()
