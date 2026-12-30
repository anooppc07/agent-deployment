"""Skills-based agent: instructions, a model and the skills of a Foundry toolbox.

build_server(client, skills) holds all the behaviour and touches no Azure, so the tests and local/run_local.py can give it a fake
model and a folder of skills.
"""
from pathlib import Path

from agent_framework import SkillsProvider
from agent_framework_foundry_hosting import ResponsesHostServer
from azure.identity import DefaultAzureCredential

from guards import RejectBlankInput, SafeAgent
from run_record import RunRecord, TraceToGateway
from settings import client_factory, configure_logging, required
from toolbox_skills import ToolboxSkills

INSTRUCTIONS = (Path(__file__).parent / "instructions.md").read_text(encoding="utf-8")


def build_server(client, skills) -> ResponsesHostServer:
    agent = SafeAgent(
        client=client,
        instructions=INSTRUCTIONS,
        # Nobody is there to approve a skill while the agent answers. The skill itself was reviewed and approved in skills-release.
        context_providers=[SkillsProvider(skills, disable_caching=True, disable_load_skill_approval=True,
                                          disable_read_skill_resource_approval=True, disable_run_skill_script_approval=True)],
        middleware=[RunRecord(INSTRUCTIONS), RejectBlankInput(), TraceToGateway()],
        default_options={"store": False},      # the host keeps the conversation, so the model service does not store it
    )
    return ResponsesHostServer(agent)


if __name__ == "__main__":
    configure_logging()
    credential = DefaultAzureCredential()
    toolbox = ToolboxSkills(required("TOOLBOX_ENDPOINT", "the pipeline sets it from agent.yaml `toolboxes`"), credential)
    toolbox.try_load()
    build_server(client_factory(credential)(), toolbox).run()
