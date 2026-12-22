"""Every APIM policy this repository writes starts each section with <base />.

  check_apim_policies.py

The client's subscriptions enforce the built-in Azure Policy "API Management policies should inherit parent scope
policies using <base />" (d5448c98-e503-4fdd-bcd2-784960c00d04) with Deny: an API, operation or product policy is
refused unless, with every space, tab and line break removed, it contains <inbound><base/>, <backend><base/>,
<outbound><base/> and <on-error><base/>. So <base /> must be the first element of each of the four sections (a
comment before it fails too), and every section must be there. This check applies the same rule to every policy
template (ci, no Azure), so a template that would be refused is found on the pull request, not at deployment.

Checked: templates/*.xml (agent operation and project API policies), the Terraform policy templates
(**/policies/*.xml.tftpl: tool and model APIs) and, when present, the agent registry's gateway API policies
(portal/managed-widget/registry_api.py). Policy fragments (<fragment>) aren't policies and aren't checked."""
import glob
import importlib.util
import os
import re
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SECTIONS = ("inbound", "backend", "outbound", "on-error")


def problems(xml):
    flat = re.sub(r"[\r\n\t ]", "", xml)
    return [s for s in SECTIONS if f"<{s}><base/>" not in flat]


def documents():
    for path in sorted(glob.glob(os.path.join(ROOT, "templates", "*.xml"))):
        yield os.path.relpath(path, ROOT), open(path, encoding="utf-8").read()
    for path in sorted(glob.glob(os.path.join(ROOT, "**", "policies", "*.xml.tftpl"), recursive=True)):
        if "/.terraform/" in path:
            continue
        # Terraform template directives (%{ if } ... %{ endif }) are whole lines; ${...} values don't affect the rule.
        text = "\n".join(line for line in open(path, encoding="utf-8").read().splitlines()
                         if not line.strip().startswith("%{"))
        yield os.path.relpath(path, ROOT), text
    registry = os.path.join(ROOT, "portal", "managed-widget", "registry_api.py")
    if os.path.exists(registry):
        sys.modules.setdefault("agent_pipeline", types.SimpleNamespace(arm=None, env=lambda k: "x", wait_for=None))
        spec = importlib.util.spec_from_file_location("registry_api", registry)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        yield "portal/managed-widget/registry_api.py (API policy)", module.api_policy("https://portal.example")
        for op, (_, blob, param, pattern) in module.OPERATIONS.items():
            yield f"portal/managed-widget/registry_api.py (operation {op})", module.operation_policy(blob, param, pattern)


def main():
    failed, checked = [], 0
    for name, xml in documents():
        if xml.lstrip().startswith("<fragment") or "<policies>" not in xml:
            continue
        checked += 1
        missing = problems(xml)
        if missing:
            failed.append(f"{name}: <base /> is not the first element of: {', '.join(missing)}")
    print(f"APIM policies: {checked} checked, {len(failed)} would be refused")
    for line in failed:
        print(f"  {line}")
    if failed:
        sys.exit("Every section (inbound, backend, outbound, on-error) must start with <base /> (Azure Policy: API "
                 "Management policies should inherit parent scope policies using <base />)")


if __name__ == "__main__":
    main()
