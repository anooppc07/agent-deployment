# Handoff with memory: triage hands the user to `requests` or `technical_support` in one conversation. A change waits for a person's
# approval. The conversation, the shared facts and the paused approval live in a Cosmos DB that YOU own.
# build_server(client, cosmos, ...) holds all the behaviour and touches no Azure, so the tests and local/run_local.py can give it a fake
# model and an in-memory store. main() is the only place that builds the real clients.
# Rules to keep:
# - every agent, tool, chat client and context provider is built INSIDE the per-request factory (the host refuses reuse);
# - no builder-level checkpoint_storage: the host owns checkpointing and asks CosmosCheckpointStoreProvider for a store;
# - the workflow graph must be IDENTICAL on every turn, so a blank message is answered by a middleware on each agent
#   (app/blank_input.py), never by a second workflow;
# - a request without a platform user id is refused: there is no shared "anonymous" partition;
# - a failed turn BLOCKS its conversation for good, because the host will not replay a change that may have been applied.
from __future__ import annotations

import logging
import os

from agent_framework import Agent, Message, Workflow
from agent_framework_foundry_hosting import (
    HostedResponseRequest,
    ResponsesHostServer,
    WorkflowTurn,
    response_input_messages,
)

from app.blank_input import BlankInputMiddleware
from app.diagnostics import FailureLoggingMiddleware, configure_logging
from app.memory.checkpoints import CosmosCheckpointStoreProvider
from app.memory.fact_store import SharedFactStore
from app.memory.scoped_context import ScopedFactsProvider
from app.model_stream import ModelStreamMiddleware
from app.settings import SETTINGS, PepperError, RequestScope, Settings, load_pepper
from run_record import RunRecord, TraceToGateway
from handoff_flow import WORKFLOW_NAME, build_handoff_workflow  # noqa: F401  (WORKFLOW_NAME is read by the tests)

log = logging.getLogger("hosted.handoff")

# Input items that answer a paused workflow (tool approval, "waiting for user" request_info).
REPLY_ITEM_TYPES = frozenset({"function_call_output", "mcp_approval_response"})


def scope_from(request: HostedResponseRequest, *, tenant_id: str, pepper: str) -> RequestScope:
    """Tenant: one hosted agent per company, from TENANT_ID. User: the host's TRUSTED platform user id, never a
    caller-supplied field. The conversation id may come from the caller: it is always combined with the trusted user, so
    someone else's conversation id gives an empty, different partition."""
    user = request.scope.user_id
    if not user:
        # Hosted: the platform always supplies one. Local: refuse as well, so there is never a shared "anonymous" partition.
        raise RuntimeError("the request has no platform user id (x-agent-user-id)")
    conversation = request.conversation_id or request.scope.session_id
    return RequestScope(tenant_id=tenant_id, user_id=user, conversation_id=conversation, pepper=pepper)


def _item_type(item) -> str | None:
    return getattr(item, "type", None) or (item.get("type") if isinstance(item, dict) else None)


async def is_resume(request: HostedResponseRequest) -> bool:
    return any(_item_type(i) in REPLY_ITEM_TYPES for i in await request.get_input_items())


async def is_blank(request: HostedResponseRequest) -> bool:
    items = await request.get_input_items()
    if not items:
        return True
    text = await request.get_input_text()
    # Resume turns (approvals, function_call_output) carry items but no text: not blank.
    return text is not None and not text.strip()


async def parse_turn(request: HostedResponseRequest) -> WorkflowTurn:
    """Map one Responses turn to a workflow start or a batch of replies to a pause.

    Replies are validated by the host against this user's scoped checkpoint before any tool runs, so a caller cannot
    answer someone else's pending approval."""
    if await is_resume(request):
        return WorkflowTurn(responses=await request.get_workflow_responses())
    if await is_blank(request):
        # A real (empty) user message into the SAME graph; each agent's BlankInputMiddleware answers it.
        return WorkflowTurn(input=[Message("user", [" "])])
    return WorkflowTurn(input=await response_input_messages(request))


def build_server(make_client, cosmos, *, pepper: str, tenant_id: str, settings: Settings = SETTINGS) -> ResponsesHostServer:
    """The whole agent. `make_client` is a function that returns a NEW chat client each time it is called (one per agent,
    per request): the host rejects a request whose agents share a client with an earlier request, and when it does it only
    reports "Native workflow preparation failed", so the first request works and every reply fails. main() passes the real
    ones; tests and local/run_local.py pass a fake model and an emulator client."""
    facts_store = SharedFactStore.from_client(cosmos, settings)

    async def workflow_factory(request: HostedResponseRequest) -> Workflow:
        """ALWAYS the same graph. Built per request: the host refuses agents, tools or providers shared between requests."""
        scope = scope_from(request, tenant_id=tenant_id, pepper=pepper)

        def make_agent(name, instructions, description, tools=None) -> Agent:
            return Agent(
                client=make_client(),
                name=name,
                description=description,
                instructions=instructions,
                tools=tools or [],
                context_providers=[ScopedFactsProvider(name, scope, facts_store)],
                # RunRecord is outermost: it also sees a blank turn. A blank turn never reaches the model or the facts store.
                middleware=[RunRecord(instructions), BlankInputMiddleware(), ModelStreamMiddleware(),
                            FailureLoggingMiddleware(name, scope.key), TraceToGateway()],
                # HandoffBuilder refuses to build without this (keeps local history consistent when a handoff tool call
                # short-circuits the run).
                require_per_service_call_history_persistence=True,
            )

        return build_handoff_workflow(make_agent)

    return ResponsesHostServer(
        workflow=workflow_factory,
        parse_response=parse_turn,
        checkpoint_store_provider=CosmosCheckpointStoreProvider(cosmos, tenant_id=tenant_id, pepper=pepper, settings=settings),
    )


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is not set. See README, 'Every field explained'.")
    return value


def main():
    # Settings come from environment variables: agent.yaml `environment`, env/<environment>.env, and the platform's
    # (PLATFORM_ENVIRONMENT, PLATFORM_PROJECT, AZURE_AI_MODEL_DEPLOYMENT_NAME). Foundry sets FOUNDRY_PROJECT_ENDPOINT.
    configure_logging(os.getenv("LOG_LEVEL", "WARNING"))
    # Lazy imports: only the real start-up needs the Azure clients, so importing this module (tests) needs none of them.
    from agent_framework.foundry import FoundryChatClient
    from azure.cosmos.aio import CosmosClient
    from azure.identity import DefaultAzureCredential
    from azure.identity.aio import DefaultAzureCredential as AsyncCredential
    from azure.keyvault.secrets import SecretClient

    model_name = _required("AZURE_AI_MODEL_DEPLOYMENT_NAME")
    endpoint = _required("FOUNDRY_PROJECT_ENDPOINT")
    cosmos_endpoint = _required("AZURE_COSMOS_ENDPOINT")
    tenant_id = _required("TENANT_ID")
    environment = os.getenv("PLATFORM_ENVIRONMENT", "")

    vault_url, pepper_name = os.getenv("VAULT_URL", "").strip(), os.getenv("PEPPER_NAME", "").strip()
    vault = SecretClient(vault_url, DefaultAzureCredential()) if vault_url else None
    try:
        pepper = load_pepper(environment, vault, vault_url=vault_url, pepper_name=pepper_name)
    except PepperError as exc:
        raise RuntimeError(f"cannot start: {exc}") from exc

    credential = DefaultAzureCredential()  # the credential may be shared; the chat client may not (see build_server)

    def make_client():
        return FoundryChatClient(project_endpoint=endpoint, model=model_name, credential=credential)

    cosmos = CosmosClient(cosmos_endpoint, credential=AsyncCredential())
    log.info("starting in %s (project %s)", environment or "local", os.getenv("PLATFORM_PROJECT", "-"))
    build_server(make_client, cosmos, pepper=pepper, tenant_id=tenant_id, settings=Settings.from_env()).run()


if __name__ == "__main__":
    main()
