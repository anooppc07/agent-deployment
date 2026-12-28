"""Central configuration and the request-scoped identity every call must carry.

Nothing here is read at import time except plain defaults: the pepper is loaded once by main() with
load_pepper() and passed to RequestScope, so tests and local runs never depend on process environment.
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Only these two names get the public dev pepper. Anything else (including "Dev", "DEV " or "") is
# treated as a deployed environment and must supply a real pepper. PLATFORM_ENVIRONMENT is set by the
# platform, so a client cannot weaken it from env/.
LOCAL_ENVIRONMENTS = frozenset({"dev", "local"})
DEV_PEPPER = "dev-only-pepper-not-secret"
MIN_PEPPER_CHARS = 32


class PepperError(RuntimeError):
    """The pepper could not be obtained. The process must not start: never fall back to a public value."""


def load_pepper(environment: str, vault_client=None, *, vault_url: str = "", pepper_name: str = "") -> str:
    """Return the pepper that salts every storage key.

    Local (`dev`, `local`) with no vault: a fixed, public dev value, so nothing needs setting up.
    Anything else: read secret `pepper_name` from the Key Vault at `vault_url` with the agent's own
    identity, and refuse a value under 32 characters. The names are VAULT_URL and PEPPER_NAME in env/
    (the platform rejects env names containing KEY or SECRET).

    Changing the pepper later orphans every stored fact, history and checkpoint (their partitions are
    hashed with it), so set it once.
    """
    if environment in LOCAL_ENVIRONMENTS and vault_client is None:
        return DEV_PEPPER
    if not vault_url:
        raise PepperError("VAULT_URL is not set: a deployed agent must read its pepper from Key Vault")
    if not pepper_name:
        raise PepperError("PEPPER_NAME is not set: it names the Key Vault secret that holds the pepper")
    if vault_client is None:
        raise PepperError(f"no Key Vault client for VAULT_URL={vault_url}")
    try:
        value = vault_client.get_secret(pepper_name).value
    except Exception as exc:  # any failure: refuse to start, say where, never fall back
        raise PepperError(f"could not read secret {pepper_name!r} from VAULT_URL={vault_url}: "
                          f"{type(exc).__name__}") from exc
    if not value or len(value.strip()) < MIN_PEPPER_CHARS:
        raise PepperError(f"the pepper must be at least {MIN_PEPPER_CHARS} characters "
                          "(generate one with: openssl rand -hex 32)")
    return value


@dataclass(frozen=True)
class Settings:
    """Names and TTLs. Defaults match infra/cosmos/main.tf and _shared/setup_cosmos.py."""
    cosmos_db: str = "agent-framework"
    history_container: str = "chat-history"
    facts_container: str = "shared-facts"
    checkpoint_container: str = "workflow-checkpoints"
    fact_ttl_seconds: int = 86400
    history_ttl_seconds: int = 2592000      # 30 days
    checkpoint_ttl_seconds: int = 604800    # 7 days
    policy_path: Path = ROOT / "config" / "policy.yaml"

    @classmethod
    def from_env(cls, env=None) -> "Settings":
        """Build from process environment (what main() does). Tests build Settings(...) directly."""
        e = os.environ if env is None else env
        d = cls()
        return cls(
            cosmos_db=e.get("AZURE_COSMOS_DATABASE_NAME", d.cosmos_db),
            history_container=e.get("COSMOS_HISTORY_CONTAINER", d.history_container),
            facts_container=e.get("COSMOS_FACTS_CONTAINER", d.facts_container),
            checkpoint_container=e.get("COSMOS_CHECKPOINT_CONTAINER", d.checkpoint_container),
            fact_ttl_seconds=int(e.get("FACT_TTL_SECONDS", d.fact_ttl_seconds)),
            history_ttl_seconds=int(e.get("HISTORY_TTL_SECONDS", d.history_ttl_seconds)),
            checkpoint_ttl_seconds=int(e.get("CHECKPOINT_TTL_SECONDS", d.checkpoint_ttl_seconds)),
            policy_path=Path(e["POLICY_PATH"]) if e.get("POLICY_PATH", "").strip() else d.policy_path,
        )


SETTINGS = Settings()


def scope_hash(*parts: str, pepper: str) -> str:
    """Stable, non-reversible key for storage names.

    Framed as JSON so ("a.b", "c") and ("a", "b.c") can never collide, and peppered so a leaked
    partition key can't be brute-forced back to a user id. All services that must see the same
    facts need the same pepper.
    """
    framed = json.dumps([pepper, *parts], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(framed.encode("utf-8")).hexdigest()[:40]


@dataclass(frozen=True)
class RequestScope:
    """Who is asking, and inside which conversation.

    tenant_id and user_id MUST come from a trusted source: the platform's verified user
    (Foundry hosted scope.user_id). Never from the request body. conversation_id may come from the
    caller: it is always combined with the trusted user, so sending someone else's conversation id
    gives you an empty, different partition.

    An empty or blank id is refused. Without that, every caller with no user id would share ONE partition.
    Every storage key is hashed: raw tenant, user and conversation ids are never written.
    """

    tenant_id: str
    user_id: str
    conversation_id: str
    pepper: str

    def __post_init__(self):
        for field in ("tenant_id", "user_id", "conversation_id"):
            value = getattr(self, field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field} must be a non-empty string")

    @property
    def key(self) -> str:
        return scope_hash(self.tenant_id, self.user_id, self.conversation_id, pepper=self.pepper)

    @property
    def facts_partition(self) -> str:
        """Partition for shared facts: one per tenant + user + conversation."""
        return f"f.{self.key}"

    def private_session_id(self, agent_name: str) -> str:
        """Each agent gets its OWN history partition, so transcripts never leak."""
        return "h." + scope_hash(self.tenant_id, self.user_id, self.conversation_id, agent_name,
                                 pepper=self.pepper)

    @property
    def checkpoint_prefix(self) -> str:
        """Prefix for checkpoint workflow names, one per tenant + user + conversation."""
        return f"c.{self.key}."
