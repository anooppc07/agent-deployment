"""One agent, two protocols in one container.

- Responses (POST /responses): conversations. The host keeps the history.
- Invocations (POST /invocations): one-shot jobs with your own JSON. Nothing is remembered between calls. See invocations.py.

build_server(client_for) holds all the behaviour and touches no Azure, so the tests and local/run_local.py can give it a fake model.
"""
from pathlib import Path

from agent_framework_foundry_hosting import ResponsesHostServer
from azure.ai.agentserver.invocations import InvocationAgentServerHost

from guards import RejectBlankInput, SafeAgent
from invocations import make_handler
from run_record import RunRecord, TraceToGateway
from settings import client_factory, configure_logging

INSTRUCTIONS = (Path(__file__).parent / "instructions.md").read_text(encoding="utf-8")


class Host(InvocationAgentServerHost, ResponsesHostServer):
    """Both protocols on one port."""


def build_server(client_for) -> Host:
    def agent() -> SafeAgent:
        return SafeAgent(
            client=client_for("agent"),
            instructions=INSTRUCTIONS,
            middleware=[RunRecord(INSTRUCTIONS), RejectBlankInput(), TraceToGateway()],
            default_options={"store": False},      # the model service does not store the text
        )

    host = Host(agent=agent())
    host.invoke_handler(make_handler(agent()))     # its own agent: the Responses host manages the first one
    return host


if __name__ == "__main__":
    configure_logging()
    build_server(client_factory()).run()
