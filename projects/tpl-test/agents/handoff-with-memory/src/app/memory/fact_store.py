"""Shared, policy-filtered fact store on Azure Cosmos DB (NoSQL).

This is the ONLY channel through which agents share information with each other.
Transcripts stay private in each agent's own history partition.

Container: shared-facts, partition key /scope, container TTL ON. The CLIENT creates it (Terraform or az);
the app never creates databases or containers: with Entra-only data-plane auth a create call is
refused with 403.

The Cosmos client is a PARAMETER. Production main() builds it with DefaultAzureCredential; local/run_local.py
builds one against the emulator. There is no local branch in this file.

Document (no raw tenant, user or conversation id is stored):
    {
      "id": "<key>",                     # one current value per key per scope
      "scope": "f.<sha256(tenant,user,conversation)>",
      "key": "change_reason",
      "value": "...",                    # redacted, max 4000 chars, never blank
      "classification": "confidential",
      "owner_agent": "requests",
      "updated_at": "2026-11-18T03:00:00Z",
      "ttl": 86400
    }

Concurrency: last writer wins per key. Use the `_etag` with an if-match condition if
two agents may legitimately race on the same key.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Protocol

from azure.cosmos.aio import ContainerProxy, CosmosClient

from app.memory.policy import Policy, load_policy
from app.memory.redaction import redact
from app.settings import SETTINGS, RequestScope, Settings

audit = logging.getLogger("audit.shared_facts")

MAX_VALUE_CHARS = 4000

# `key` and `value` are reserved words in Cosmos SQL: `c.value` fails with SC1001.
# Always use bracket notation for these fields.
READ_QUERY = 'SELECT c["key"], c["value"] FROM c WHERE ARRAY_CONTAINS(@keys, c["key"])'


class AccessDenied(PermissionError):
    pass


class InvalidFact(ValueError):
    pass


class FactStore(Protocol):
    """What ScopedFactsProvider needs. SharedFactStore is the implementation here (direct Cosmos)."""

    async def read_visible(self, scope: RequestScope, agent: str) -> dict[str, str]: ...
    async def publish(self, scope: RequestScope, agent: str, key: str, value: str) -> None: ...
    async def writable_keys(self, agent: str) -> list[str]: ...


class SharedFactStore:
    def __init__(self, container: ContainerProxy, policy: Policy | None = None,
                 *, fact_ttl_seconds: int = SETTINGS.fact_ttl_seconds):
        self._c = container
        self._policy = policy or load_policy()
        self._ttl = fact_ttl_seconds

    # ---------- lifecycle ----------
    @classmethod
    def from_client(cls, client: CosmosClient, settings: Settings = SETTINGS) -> "SharedFactStore":
        """Bind to the pre-provisioned container. No create call: a missing container
        surfaces as a plain 404 on first use instead of a misleading 403."""
        container = client.get_database_client(settings.cosmos_db).get_container_client(
            settings.facts_container)
        return cls(container, fact_ttl_seconds=settings.fact_ttl_seconds)

    async def writable_keys(self, agent: str) -> list[str]:
        return sorted(self._policy.for_agent(agent).write)

    # ---------- write ----------
    async def publish(self, scope: RequestScope, agent: str, key: str, value: str) -> None:
        if not self._policy.can_write(agent, key):
            audit.warning("DENY write agent=%s key=%s scope=%s", agent, key, scope.facts_partition)
            raise AccessDenied(f"Agent '{agent}' may not write '{key}'")

        clean = redact(value or "").strip()
        if not clean:
            raise InvalidFact("fact value must not be empty or whitespace")

        doc = {
            "id": key,
            "scope": scope.facts_partition,
            "key": key,
            "value": clean[:MAX_VALUE_CHARS],  # cap size so no agent can flood the others
            "classification": self._policy.classification_of(key),
            "owner_agent": agent,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "ttl": self._ttl,
        }
        await self._c.upsert_item(doc)
        audit.info("WRITE agent=%s key=%s scope=%s", agent, key, scope.facts_partition)

    # ---------- read ----------
    async def read_visible(self, scope: RequestScope, agent: str) -> dict[str, str]:
        """Return ONLY the facts this agent is allowed to see. Single-partition query."""
        allowed = sorted(self._policy.for_agent(agent).read)
        if not allowed:
            return {}

        items = self._c.query_items(
            query=READ_QUERY,
            parameters=[{"name": "@keys", "value": allowed}],
            partition_key=scope.facts_partition,  # tenant + user + conversation isolation
        )
        visible: dict[str, str] = {}
        async for item in items:
            if self._policy.can_read(agent, item["key"]):  # classification check
                visible[item["key"]] = item["value"]

        audit.info("READ agent=%s keys=%s scope=%s", agent, list(visible), scope.facts_partition)
        return visible

    # ---------- recovery: carry facts into a fresh conversation ----------
    async def carry_over(self, src: RequestScope, dst: RequestScope) -> int:
        """Copy all facts from src to dst if dst has none yet. Returns the number copied.

        Used when the host has BLOCKED a conversation after a failed turn and the front end
        starts a fresh one. Safe only because both scopes are built from the same TRUSTED
        user and tenant; never call it with scopes for different users.
        """
        if (src.tenant_id, src.user_id) != (dst.tenant_id, dst.user_id):
            raise AccessDenied("carry-over is only allowed within one tenant and user")
        if src.facts_partition == dst.facts_partition:
            return 0
        async for _ in self._c.query_items("SELECT TOP 1 c.id FROM c", partition_key=dst.facts_partition):
            return 0  # dst already has facts: this is not its first turn
        n = 0
        async for doc in self._c.query_items("SELECT * FROM c", partition_key=src.facts_partition):
            doc = {k: v for k, v in doc.items() if not k.startswith("_")}  # drop _rid, _etag, ...
            doc["scope"] = dst.facts_partition
            doc["carried_over"] = True
            await self._c.upsert_item(doc)
            n += 1
        audit.info("CARRY_OVER src=%s dst=%s copied=%d", src.facts_partition, dst.facts_partition, n)
        return n

    # ---------- right-to-be-forgotten ----------
    async def purge_conversation(self, scope: RequestScope) -> int:
        n = 0
        async for item in self._c.query_items(
            "SELECT c.id FROM c", partition_key=scope.facts_partition
        ):
            await self._c.delete_item(item["id"], partition_key=scope.facts_partition)
            n += 1
        audit.info("PURGE scope=%s deleted=%d", scope.facts_partition, n)
        return n
