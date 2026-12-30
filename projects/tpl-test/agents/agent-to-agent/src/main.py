"""Agent-to-agent: answers its own questions and asks other agents for the rest, through the AI gateway.

build_server(...) holds all the behaviour and touches no Azure, so the tests and local/run_local.py can give it a fake model,
a fake credential and a stand-in gateway.
"""
import os
from collections.abc import Sequence
from pathlib import Path

from agent_framework_foundry_hosting import ResponsesHostServer
from azure.identity import DefaultAzureCredential

from ask_agent import instructions, make_ask_agent, parse_callable_agents
from guards import RejectBlankInput, SafeAgent
from run_record import RunRecord, TraceToGateway
from settings import client_factory, configure_logging

INSTRUCTIONS = (Path(__file__).parent / "instructions.md").read_text(encoding="utf-8")


def build_server(client, credential=None, gateway_url: str = "", agents_scope: str = "",
                 callable_agents: Sequence[str] = (), timeout: float = 60, max_chars: int = 8000) -> ResponsesHostServer:
    callable_agents = tuple(callable_agents)
    agent = SafeAgent(
        client=client,
        instructions=instructions(INSTRUCTIONS, callable_agents),
        tools=[make_ask_agent(credential, gateway_url, agents_scope, callable_agents, timeout, max_chars)],
        middleware=[RunRecord(INSTRUCTIONS), RejectBlankInput(), TraceToGateway()],
        default_options={"store": False},      # the host keeps the conversation, so the model service does not store it
    )
    return ResponsesHostServer(agent)


def main():
    configure_logging()
    callable_agents = parse_callable_agents(os.getenv("CALLABLE_AGENTS", ""))      # a typo stops the agent at start
    credential = DefaultAzureCredential()
    build_server(
        client_factory(credential)(), credential,
        gateway_url=os.getenv("AI_GATEWAY_URL", ""), agents_scope=os.getenv("AI_GATEWAY_AGENTS_SCOPE", ""),
        callable_agents=callable_agents,
        timeout=float(os.getenv("ASK_AGENT_TIMEOUT_SECONDS", "60")),
        max_chars=int(os.getenv("ASK_AGENT_MAX_ANSWER_CHARS", "8000")),
    ).run()


if __name__ == "__main__":
    main()
