"""Kill switches of this repository's agents and tools, in one environment's APIM (run by the kill-switch workflow).

  kill_switch.py status                              every kill switch in this APIM, with its state
  kill_switch.py suspend  <name> <reason>            set <name> (e.g. ks-agent-expense-claim-agent) to suspended
  kill_switch.py activate <name> <reason>            set it back to active

A kill switch is an APIM named value that the gateway policy reads on every request: ks-agent-<agent> (the agent's
operation; callers get 503 AI_ROUTE_SUSPENDED) and ks-tool-<project>-<tool> (the tool's API). The change applies at
once, with no deployment. The name is typed by hand: the run fails if this APIM has no such named value. Model and
gateway switches (ks-model-*, ks-gateway-*) belong to the ai-gateway repository and are refused here.
Needs the job's Azure sign-in and APIM_SUBSCRIPTION_ID, APIM_RESOURCE_GROUP, APIM_NAME."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from agent_pipeline import arm, env, summary  # noqa: E402

OWNED = ("ks-agent-", "ks-tool-")             # this repository's switches
STATES = {"suspend": "suspended", "activate": "active"}


def switches():
    r = arm("GET", "namedValues", params={"$filter": "startswith(name,'ks-')", "$top": "1000"}).json()
    return dict(sorted((nv["name"], nv["properties"].get("value")) for nv in r.get("value", [])))


def status():
    found = switches()
    rows = "\n".join(f"| `{n}` | {'**suspended**' if v == 'suspended' else v} | "
                     f"{'this repository' if n.startswith(OWNED) else 'ai-gateway'} |" for n, v in found.items())
    summary(f"### Kill switches in `{env('APIM_NAME')}`\n\n| Switch | State | Owned by |\n|---|---|---|\n{rows}")


def change(action, name, reason):
    if not name.startswith(OWNED):
        sys.exit(f"{name}: only this repository's switches ({', '.join(p + '*' for p in OWNED)}) can be changed here; "
                 "model and gateway switches belong to the ai-gateway repository")
    if not reason.strip():
        sys.exit("A reason is required (it is recorded in the run summary)")
    r = arm("GET", f"namedValues/{name}", ok=(200, 404))
    if r.status_code == 404:
        sys.exit(f"{name}: no such kill switch in {env('APIM_NAME')} (status lists the switches that exist)")
    before, want = r.json()["properties"].get("value"), STATES[action]
    if before == want:
        summary(f"`{name}` in `{env('APIM_NAME')}` is already **{want}**; nothing changed. Reason given: {reason}")
        return
    arm("PATCH", f"namedValues/{name}", {"properties": {"value": want}})
    after = arm("GET", f"namedValues/{name}").json()["properties"].get("value")
    if after != want:
        sys.exit(f"{name}: still {after} after the change")
    who = os.environ.get("GITHUB_ACTOR", "local")
    summary(f"### Kill switch `{name}`: {before} → **{after}**\n\n| | |\n|---|---|\n| APIM | `{env('APIM_NAME')}` |\n"
            f"| Environment | {os.environ.get('PLATFORM_ENVIRONMENT', '-')} |\n| By | {who} |\n| Reason | {reason} |\n\n"
            + ("Callers now get `503 AI_ROUTE_SUSPENDED`; nothing else changes (the agent, its versions and its "
               "access stay as they are)." if want == "suspended" else "Callers reach it again."))


if __name__ == "__main__":
    args = sys.argv[1:]
    if args[:1] == ["status"]:
        status()
    elif len(args) >= 2 and args[0] in STATES:
        change(args[0], args[1].strip(), " ".join(args[2:]))
    else:
        sys.exit(__doc__)
