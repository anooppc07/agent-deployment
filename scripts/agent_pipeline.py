"""Agent deployment pipeline: Foundry agents, published per project on the AI gateway (APIM).

Two kinds of agent (agent.yaml `kind`): prompt (default; a model + instructions) and hosted (code: the pipeline zips
`code.source_dir`, Foundry builds and runs it). Both go through the same steps and the same gateway contract.

One Foundry project = one APIM API (path from project.yaml); each agent in the project = one operation
(POST /<agent>/responses). Agent docs become operation descriptions; project docs become the API description.

  agent_pipeline.py validate [project ...]   offline checks of projects/<project>/ (no Azure access)
  agent_pipeline.py deploy   <project>       create a new Foundry version for each agent whose definition changed
  agent_pipeline.py evaluate <project>       Foundry evaluation of each new version (agents without schema 2), compared
                                             with the serving version; schema-2 agents: the evaluation section
  agent_pipeline.py release-plan <project>   what register would switch, with each new version's evaluation scores
                                             (job summary); approval=true|false for the approval step; the approval
                                             evidence on the model-evaluation issue for agents moving onto an
                                             evaluating model
  agent_pipeline.py register <project>       named values (incl. pinned version, pin lock), project API, policies,
                                             product, portal; lists the agent roles callers need
  agent_pipeline.py verdict <project>        release table, issue comment, "make available" proposal; fails if an agent
                                             was kept on its version
  agent_pipeline.py roles [project ...]      create the agent roles on the gateway's agent app (run by an owner of
                                             that app, not by the pipeline: the pipeline has no Entra rights)
  agent_pipeline.py smoke    <project>       run every agent's tests.yaml through the gateway
  agent_pipeline.py evaluate-versions <project> <agent> <version> ...   compare versions (no gateway change)

The gateway calls each agent at a pinned version (named value agent-version-<agent>), which register only moves
to a version that deploy created and evaluate passed in the same run, or to the current version when nothing changed.
Hosted agents are served by their own Foundry endpoint, which takes no version in the request: there the version is
pinned in Foundry (the endpoint's version selector, 100% to the approved version). deploy pins it to the served
version BEFORE uploading, because a new upload would otherwise go live at once (the default selector is @latest).

Who may call an agent: callers present a Microsoft Entra token for the gateway's agent app (AGENTS_APP_ID, set up once
per environment by the ai-gateway repository's scripts/setup_agents_app.py) holding the role agent.<project>.<agent>,
agent.<project>.all or agents.all (fragment agent-caller). An owner of that app creates the roles (`roles`) and
decides who holds them, outside the pipelines (README: Access to agents); the pipeline never changes Entra. No subscription key: limits count
per caller.

Environment (GitHub environment variables, see platform_env.py): AZURE_SUBSCRIPTION_ID, APIM_SUBSCRIPTION_ID,
APIM_RESOURCE_GROUP, APIM_NAME, FOUNDRY_ACCOUNT, AGENTS_APP_ID. The Foundry project is in project.yaml (foundry.project).
Azure sign-in comes from the Azure CLI (az login locally, azure/login in GitHub Actions).
"""
import datetime
import glob
import hashlib
import json
import os
import re
import sys
import time
import uuid

import requests
import yaml
from azure.identity import AzureCliCredential

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJECTS = os.path.join(ROOT, "projects")
STATE = os.path.join(ROOT, ".pipeline")          # versions and evaluation results passed between steps
EVALUATORS = {"intent_resolution", "task_adherence", "relevance", "coherence", "fluency", "groundedness"}
INSTRUCTION_EVALUATORS = {"intent_resolution", "task_adherence", "groundedness"}   # need agent.yaml instructions_file
KINDS = {"prompt", "hosted"}
ACCESS = ("gateway", "foundry")                  # agent.yaml access: the checks a caller must pass (fragment agent-caller)
HOSTED_RUNTIMES = {"python_3_11", "python_3_12", "python_3_13"}
HOSTED_SIZES = {("0.25", "0.5Gi"), ("0.5", "1Gi"), ("1", "2Gi"), ("2", "4Gi")}   # cpu, memory pairs
HOSTED_PROTOCOLS = {"responses", "invocations"}   # what the gateway route (fragment agent-route) passes through
# PII check of what callers send an agent (agent.yaml pii; gateway fragment agent-pii, ai-gateway repository).
PII_MODES = ("off", "detect", "redact", "block")
PII_ON_UNAVAILABLE = ("block", "allow")
PII_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]{1,39}$")
PII_LANGUAGE_RE = re.compile(r"^[a-z]{2,3}(-[A-Za-z]{2,4})?$")
# Azure AI Language text PII categories, GA only (preview ones such as BankAccountNumber, PassportNumber,
# DriversLicenseNumber, DateOfBirth, CVV are left out on purpose). Source: learn.microsoft.com, Language service,
# "PII entity categories", checked 2026-12-08.
PII_LANGUAGE_CATEGORIES = set("""
Person Email PhoneNumber Address Age Date Organization IPAddress URL
ABARoutingNumber CreditCardNumber InternationalBankingAccountNumber SWIFTCode
AzureDocumentDBAuthKey AzureIAASDatabaseConnectionAndSQLString AzureIoTConnectionString AzurePublishSettingPassword
AzureRedisCacheString AzureSAS AzureServiceBusString AzureStorageAccountGeneric AzureStorageAccountKey
SQLServerConnectionString
THPopulationIdentificationCode SGNationalRegistrationIdentityCardNumber MYIdentityCardNumber IDIdentityCardNumber
PHUnifiedMultiPurposeIDNumber HKIdentityCardNumber INPermanentAccount INUniqueIdentificationNumber
CNResidentIdentityCardNumber KRResidentRegistrationNumber TWNationalID TWPassportNumber TWResidentCertificate
JPBankAccountNumber JPDriversLicenseNumber JPMyNumberCorporate JPMyNumberPersonal JPPassportNumber
JPResidenceCardNumber JPResidentRegistrationNumber JPSocialInsuranceNumber
AUBankAccountNumber AUBusinessNumber AUCompanyNumber AUDriversLicenseNumber AUMedicalAccountNumber AUPassportNumber
AUTaxFileNumber NZBankAccountNumber NZDriversLicenseNumber NZInlandRevenueNumber NZMinistryOfHealthNumber
NZSocialWelfareNumber
USBankAccountNumber USDriversLicenseNumber DrugEnforcementAgencyNumber USIndividualTaxpayerIdentification
USSocialSecurityNumber USUKPassportNumber
UKDriversLicenseNumber UKElectoralRollNumber UKNationalHealthNumber UKNationalInsuranceNumber UKUniqueTaxpayerNumber
CABankAccountNumber CADriversLicenseNumber CAHealthServiceNumber CAPassportNumber CAPersonalHealthIdentification
CASocialInsuranceNumber
EUDebitCardNumber EUDriversLicenseNumber EUGPSCoordinates EUNationalIdentificationNumber EUPassportNumber
EUSocialSecurityNumber EUTaxIdentificationNumber
ARNationalIdentityNumber ATIdentityCard ATTaxIdentificationNumber ATValueAddedTaxNumber BENationalNumber
BEValueAddedTaxNumber BRCPFNumber BRLegalEntityNumber BRNationalIDRG BGUniformCivilNumber CLIdentityCardNumber
HRIdentityCardNumber HRNationalIDNumber HRPersonalIdentificationNumber CYIdentityCard CYTaxIdentificationNumber
CZPersonalIdentityNumber DKPersonalIdentificationNumber EEPersonalIdentificationCode FIEuropeanHealthNumber
FINationalID FIPassportNumber FRDriversLicenseNumber FRHealthInsuranceNumber FRNationalID FRPassportNumber
FRSocialSecurityNumber FRTaxIdentificationNumber FRValueAddedTaxNumber DEDriversLicenseNumber DEIdentityCardNumber
DEPassportNumber DETaxIdentificationNumber DEValueAddedNumber GRNationalIDCard GRTaxIdentificationNumber
HUPersonalIdentificationNumber HUTaxIdentificationNumber HUValueAddedNumber IEPersonalPublicServiceNumber
ILBankAccountNumber ILNationalID ITDriversLicenseNumber ITFiscalCode ITValueAddedTaxNumber LVPersonalCode
LTPersonalCode LUNationalIdentificationNumberNatural LUNationalIdentificationNumberNonNatural NLCitizensServiceNumber
NLTaxIdentificationNumber NLValueAddedTaxNumber NOIdentityNumber PLIdentityCard PLNationalID PLPassportNumber
PLREGONNumber PLTaxIdentificationNumber PTCitizenCardNumber PTTaxIdentificationNumber ROPersonalNumericalCode
RUPassportNumberDomestic RUPassportNumberInternational SANationalID SKPersonalNumber SITaxIdentificationNumber
SIUniqueMasterCitizenNumber ZAIdentificationNumber ESDNI ESSocialSecurityNumber ESTaxIdentificationNumber
SENationalID SEPassportNumber SETaxIdentificationNumber CHSocialSecurityNumber TRNationalIdentificationNumber
UAPassportNumberDomestic UAPassportNumberInternational MTIdentityCardNumber MTTaxIDNumber
""".split())
ZIP_EXCLUDE = re.compile(r"(^|/)(\.env|\.venv|__pycache__|\.git|\.pytest_cache|.*\.pyc)(/|$)")
SECRET_NAME = re.compile(r"(KEY|SECRET|PASSWORD|TOKEN|CONNECTION_STRING|CONNSTR)", re.I)
TOOL_IMPACTS = {"read", "write"}                 # tool.yaml tools[].impact; write needs approval in agents
TOOL_APPROVALS = {"never", "always"}             # agent.yaml tools[].require_approval
TOOL_AUTH = {"none", "managed_identity"}         # tool.yaml backend.auth (managed_identity: granted by the tool's team)
TOOL_TEST_EXPECT = {"called", "refused"}         # tool tests.yaml expect
NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
MODEL_STATUSES = ("available", "evaluating")     # project.yaml models.allowed[].status (P1)
EVALUATING_TPM_CAP = 5000                        # keep in step with onboarding/terraform/locals.tf evaluating_tpm_cap
ARM_API = "2022-08-01"
cred = AzureCliCredential(process_timeout=60)


def env(name):
    value = os.environ.get(name)
    if not value:
        sys.exit(f"Missing environment variable {name}")
    return value


def summary(text):
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as fh:
            fh.write(text + "\n\n")
    print(text)


# ----------------------------------------------------------------------------- definitions (Git)
def read(folder, name):
    return open(os.path.join(folder, name), encoding="utf-8").read()


def code_zip(folder, source_dir):
    """The agent's code as a zip, byte-identical for identical files (sorted, fixed timestamps), so its hash only
    changes when the code does. Local-only files (.env, virtual environments, caches) are never uploaded."""
    import io
    import zipfile
    root = os.path.join(folder, source_dir)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames.sort()
            for f in sorted(filenames):
                rel = os.path.relpath(os.path.join(dirpath, f), root).replace(os.sep, "/")
                if ZIP_EXCLUDE.search(rel):
                    continue
                info = zipfile.ZipInfo(rel, date_time=(2020, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o100644 << 16   # regular file, rw-r--r-- (without the type bits extractors skip it)
                with open(os.path.join(dirpath, f), "rb") as fh:
                    z.writestr(info, fh.read())
    return buf.getvalue()


# Environment variables the pipeline sets in every hosted agent; an agent's own settings can't override them.
# (Foundry itself sets FOUNDRY_PROJECT_ENDPOINT and the agent's identity in the container.)
PLATFORM_ENV = {
    "AZURE_AI_MODEL_DEPLOYMENT_NAME": "the agent's model, <connection>/<model> (agent.yaml model)",
    "PLATFORM_ENVIRONMENT": "the environment the version is deployed to (dev, uat, prd)",
    "PLATFORM_PROJECT": "the project (folder name)",
    "AI_GATEWAY_URL": "the AI gateway, https://<apim>.azure-api.net",
    "AI_GATEWAY_PROJECT_URL": "the project's agent API on the gateway, <AI_GATEWAY_URL>/<gateway.path>",
    "AI_GATEWAY_AGENTS_SCOPE": "token scope for calling other agents through the gateway, <agent app client ID>/.default",
    "TOOLBOX_NAMES": "the agent's toolboxes (agent.yaml toolboxes), comma-separated",
    "TOOLBOX_NAME": "with exactly one toolbox: its name (Agent Framework FoundryToolbox reads it)",
    "TOOLBOX_ENDPOINT": "with exactly one toolbox: its MCP endpoint, <project endpoint>/toolboxes/<t>/mcp?api-version=v1 "
                        "(the toolbox's default version, so each skill's default version)",
}
HARNESS = "microsoft_copilot_preview"     # prompt agents use skills only through the Copilot harness (preview)
RESERVED_ENV = set(PLATFORM_ENV) | {"FOUNDRY_PROJECT_ENDPOINT"}
ENV_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")


def read_env_file(path):
    """A dotenv file (KEY=VALUE per line; # comments, blank lines, optional quotes). Raises ValueError on a bad line."""
    values = {}
    with open(path, encoding="utf-8") as fh:
        for n, line in enumerate(fh, 1):
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            m = ENV_LINE.match(line)
            if not m:
                raise ValueError(f"line {n}: expected KEY=VALUE")
            value = m.group(2)
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            values[m.group(1)] = value
    return values


def env_files(folder):
    """A hosted agent's per-environment settings: env/<environment>.env -> {environment: {name: value}}.
    A file that can't be parsed is kept as an error for validation."""
    out = {}
    for f in sorted(glob.glob(os.path.join(folder, "env", "*.env"))):
        name = os.path.basename(f)[:-len(".env")]
        try:
            out[name] = read_env_file(f)
        except ValueError as e:
            out[name] = {"__error__": str(e)}
    return out


def hosted_environment(a, p=None, environment=None):
    """Environment variables of a hosted agent's version in one environment (the job's PLATFORM_ENVIRONMENT), lowest
    precedence first: agent.yaml `environment`, then env/<environment>.env, then the platform's (PLATFORM_ENV)."""
    environment = environment if environment is not None else os.environ.get("PLATFORM_ENVIRONMENT", "")
    values = {k: str(v) for k, v in (a.get("environment") or {}).items()}
    values.update({k: v for k, v in (a.get("env_files") or {}).get(environment, {}).items() if k != "__error__"})
    values["AZURE_AI_MODEL_DEPLOYMENT_NAME"] = a["model"]
    apim = os.environ.get("APIM_NAME", "")
    if environment:
        values["PLATFORM_ENVIRONMENT"] = environment
    if p:
        values["PLATFORM_PROJECT"] = p["folder"]
    if apim:
        values["AI_GATEWAY_URL"] = f"https://{apim}.azure-api.net"
        if p:
            values["AI_GATEWAY_PROJECT_URL"] = f"https://{apim}.azure-api.net/{(p.get('gateway') or {}).get('path', '')}"
    if os.environ.get("AGENTS_APP_ID"):   # calling other agents whose access lists gateway: token for the agent app
        values["AI_GATEWAY_AGENTS_SCOPE"] = f"{os.environ['AGENTS_APP_ID']}/.default"
    toolboxes = a.get("toolboxes") or []
    if toolboxes:   # the agent's skills (and later tools) come from its toolboxes, released by skills-release
        values["TOOLBOX_NAMES"] = ",".join(toolboxes)
        if len(toolboxes) == 1 and p:
            values["TOOLBOX_NAME"] = toolboxes[0]
            values["TOOLBOX_ENDPOINT"] = toolbox_endpoint(p, toolboxes[0])
    return values


def toolbox_endpoint(p, toolbox):
    """A toolbox's MCP endpoint (consumer): serves the toolbox's default version, so each skill's default version."""
    return f"{p['foundry_project_endpoint']}/toolboxes/{toolbox}/mcp?api-version=v1"


def project_toolboxes(project):
    """The project's toolboxes (projects/<p>/toolboxes/<t>.yaml, released by skills-release): name -> definition."""
    out = {}
    for f in sorted(glob.glob(os.path.join(PROJECTS, project, "toolboxes", "*.yaml"))):
        t = yaml.safe_load(open(f, encoding="utf-8")) or {}
        out[os.path.splitext(os.path.basename(f))[0]] = t
    return out


def load_agent(folder, p=None):
    a = yaml.safe_load(read(folder, "agent.yaml"))
    a["folder"] = os.path.basename(folder)
    a["env_files"] = env_files(folder)
    a["kind"] = a.get("kind", "prompt")
    a["access"] = a.get("access", ["gateway"])
    a["toolboxes"] = a.get("toolboxes") or []
    if isinstance(a.get("pii"), dict) and a["pii"].get("mode") is False:
        a["pii"]["mode"] = "off"   # YAML reads an unquoted `off` as false
    # One word for each combination: gateway, foundry, or gateway+foundry (either token is accepted).
    a["access_mode"] = "+".join(x for x in ACCESS if x in (a["access"] if isinstance(a["access"], list) else []))
    a["instructions"] = read(folder, a["instructions_file"]) if a.get("instructions_file") else ""
    a["docs"] = read(folder, a["docs_file"])
    a["tests"] = yaml.safe_load(read(folder, a["tests_file"])) or []
    a["evals"] = yaml.safe_load(read(folder, a["evals_file"])) if a.get("evals_file") else None
    if a["kind"] == "hosted":
        # Two ways to ship the code: container (built from source_dir/Dockerfile into the environment's container
        # registry, the image tagged with the content hash) or code (source_dir zipped and built by Foundry).
        mode = "container" if a.get("container") else "code"
        src = (a.get(mode) or {}).get("source_dir")
        a["hosted_mode"] = mode
        a["code_zip"] = code_zip(folder, src) if src and os.path.isdir(os.path.join(folder, src)) else b""
        a["code_sha256"] = hashlib.sha256(a["code_zip"]).hexdigest()
        a["source_path"] = os.path.join(folder, src) if src else ""
        a["image_tag"] = a["code_sha256"][:16]      # same files, same tag: an unchanged agent is never rebuilt
        identity = {"kind": "hosted", "code_sha256": a["code_sha256"], mode: a.get(mode), "cpu": a.get("cpu"),
                    "memory": a.get("memory"), "protocols": a.get("protocols"),
                    "environment": hosted_environment(a, p) if a.get("model") else {}, "description": a.get("description")}
    else:
        identity = {"model": a.get("model"), "instructions": a["instructions"], "description": a.get("description")}
        if a.get("tools"):   # only when set, so agents without tools keep their existing definition hash
            identity["tools"] = a["tools"]
            if any("model" in x for x in a["tools"]):   # the generated OpenAPI tool (model_tool) is part of the agent
                identity["model_tool_spec"] = MODEL_TOOL_SPEC
        if a["toolboxes"]:   # likewise; deploy adds the skill versions they resolve to (fixed per agent version)
            identity.update(toolboxes=a["toolboxes"], harness=a.get("harness"))
    a["definition_sha256"] = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    return a


STAGES = ("dev", "uat", "prd")


def platform_environments():
    """The stages the platform offers, in promotion order: repository variable PLATFORM_ENVIRONMENTS (comma-separated,
    e.g. "dev" or "dev,uat,prd"; default dev)."""
    return [e.strip() for e in os.environ.get("PLATFORM_ENVIRONMENTS", "dev").split(",") if e.strip()] or ["dev"]


def project_environments(p):
    """The stages a project deploys to: every stage the platform offers, unless project.yaml environments restricts
    them (it can only leave stages out, never add one)."""
    offered = platform_environments()
    return [e for e in offered if e in p["environments"]] if p.get("environments") else offered


def foundry_project(p):
    """The use case's Foundry project (foundry.project, default: the folder name), created by use-case onboarding."""
    return (p.get("foundry") or {}).get("project", p["folder"])


TOOL_USE_RE = re.compile(r"^[a-z0-9][a-z0-9-]*/[a-z0-9][a-z0-9-]*$")   # project.yaml tools.use: <owner>/<tool>


def load_tools():
    """Every tool owned by a project of THIS repository, {"<owner project>/<tool>": definition}, from
    projects/<owner>/tools/<tool>/tool.yaml. Tools of other repositories are known only from the gateway registry."""
    tools = {}
    for f in sorted(glob.glob(os.path.join(PROJECTS, "*", "tools", "*", "tool.yaml"))):
        folder = os.path.dirname(f)
        owner = os.path.basename(os.path.dirname(os.path.dirname(folder)))
        t = yaml.safe_load(read(folder, "tool.yaml")) or {}
        t["folder"], t["owner_project"] = os.path.basename(folder), owner
        t["tests"] = (yaml.safe_load(read(folder, t["tests_file"])) or []) if t.get("tests_file") else []
        t["has_docs"] = bool(t.get("docs_file")) and os.path.isfile(os.path.join(folder, t["docs_file"]))
        tools[f"{owner}/{t['folder']}"] = t
    return tools


def tool_connection(project, key):
    """Foundry connection name of a tool (<owner>/<tool>) in a project, as use-case onboarding names it
    (onboarding/terraform/tools.tf): <project>-<tool> for its own tools, <project>-<owner>-<tool> otherwise."""
    owner, tool = key.split("/", 1)
    return f"{project}-{tool}" if owner == project else f"{project}-{owner}-{tool}"


def tool_key(project, ref):
    """An agent's tool reference as a tools.use key: "<owner>/<tool>", or "<tool>" for one of the project's own."""
    return ref if "/" in str(ref) else f"{project}/{ref}"


def project_tools(p, apim_name):
    """Tools the project's agents may use (project.yaml tools.use), keyed <owner>/<tool>: Foundry connection and
    gateway endpoint (always .../mcp), plus the definition when the owner is in this repository."""
    local = load_tools()
    return {u: {"key": u, "connection": tool_connection(p["folder"], u),
                "server_url": f"https://{apim_name}.azure-api.net/tools/{u}/mcp", "definition": local.get(u)}
            for u in ((p.get("tools") or {}).get("use") or []) if TOOL_USE_RE.match(str(u))}


def tool_registry(key):
    """The tool's registry entry on the gateway (named value tool-meta-<owner>-<tool>, written by tool-deploy)."""
    r = arm("GET", f"namedValues/tool-meta-{key.replace('/', '-')}", ok=(200, 404))
    if r.status_code == 404:
        return None
    return json.loads(r.json()["properties"]["value"])


def score_models(p):
    """Classic ML models the project may use (project.yaml models.allowed entries with calls limits: api score on the
    gateway). Agents call them as an OpenAPI tool, never as their model."""
    return {x["name"] for x in ((p.get("models") or {}).get("allowed") or []) if "calls_per_minute" in x}


# Version of the OpenAPI tool model_tool generates for a classic ML model. Raise it with any change to that tool, so
# agents using one get a new version (the definition hash covers agent.yaml, not the generated spec).
#   2: operationId "score" (Foundry accepts ^[A-Za-z_-]+$ only)
#   3: tool name without digits too (Foundry checks it with the operationId): income-clf-v2 -> income_clf_vtwo
MODEL_TOOL_SPEC = 3
DIGITS = dict(zip("0123456789", ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine")))


def tool_name(model):
    """A model's name as a Foundry OpenAPI tool name: letters, _ and - only (digits spelled out)."""
    return re.sub(r"[^A-Za-z_-]", "_", "".join(DIGITS.get(c, c) for c in model.replace("-", "_").replace(".", "_")))


def model_tool(p, a, x):
    """An agent's classic ML model (agent.yaml tools: - model: <name>) as a Foundry OpenAPI tool: the model's score
    operation on the project's model API (models/<project>/deployments/<model>/score), through the OpenAPI connection
    use-case onboarding creates (<connection>-score: the project's managed identity, the same identity and audience as
    the model connection). The gateway applies the model's kill switch, the project's call limits and routes to the
    team's endpoint with its own identity. columns (optional) describes the model's input for the agent's model."""
    name = x["model"]
    conn = (p.get("models") or {}).get("connection", "platform-models")
    connection_id = (f"/subscriptions/{env('FOUNDRY_SUBSCRIPTION_ID')}/resourceGroups/{env('FOUNDRY_RESOURCE_GROUP')}"
                     f"/providers/Microsoft.CognitiveServices/accounts/{env('FOUNDRY_ACCOUNT')}"
                     f"/projects/{foundry_project(p)}/connections/{conn}-score")
    columns = x.get("columns") or []
    about = x.get("description") or f"Predictions from the classic ML model {name}."
    spec = {
        "openapi": "3.0.1",
        "info": {"title": f"{name} (classic ML model, through the AI gateway)", "version": "1.0"},
        "servers": [{"url": f"https://{env('APIM_NAME')}.azure-api.net/models/{p['folder']}"}],
        "paths": {f"/deployments/{name}/score": {"post": {
            "operationId": "score",   # Foundry accepts ^[A-Za-z_-]+$ only (no digits); one operation per tool
            "summary": about,
            "description": about + " Send one row per case in input_data: columns (the feature names"
                           + (f", in this order: {', '.join(columns)}" if columns else "")
                           + ") and data (one list of values per row, in the same order). The answer is a list with "
                           "one prediction per row (for a classifier: the probability of each class).",
            "requestBody": {"required": True, "content": {"application/json": {"schema": {
                "type": "object", "required": ["input_data"], "properties": {"input_data": {
                    "type": "object", "required": ["columns", "data"], "properties": {
                        "columns": ({"type": "array", "items": {"type": "string", "enum": columns}} if columns
                                    else {"type": "array", "items": {"type": "string"}}),
                        "data": {"type": "array", "items": {"type": "array", "items": {
                            "anyOf": [{"type": "number"}, {"type": "string"}]}}}}}}}}}},
            "responses": {"200": {"description": "One prediction per row"},
                          "429": {"description": "The project's call limit for this model is reached"},
                          "503": {"description": "The model is suspended by the platform kill switch"}}}}},
    }
    return {"type": "openapi", "openapi": {
        "name": tool_name(name), "description": about, "spec": spec,
        "auth": {"type": "project_connection", "security_scheme": {"project_connection_id": connection_id}}}}


def mcp_tools(p, a, registry=None):
    """The agent's tools (agent.yaml tools:) as Foundry MCP tool definitions. Foundry calls the gateway endpoint with
    the agent's own identity through the connection (AgenticIdentityToken); the gateway checks its tool role. Exposed tools and their impact come from the gateway registry
    (registry: {key: entry}), the same for tools of this and other repositories: allowed_tools defaults to every
    exposed tool and must be among them; require_approval defaults to always when any of them is a write tool, and
    never is refused for write tools."""
    out = []
    for x in a.get("tools") or []:
        if "model" in x:   # a classic ML model: an OpenAPI tool on the project's model API
            out.append(model_tool(p, a, x))
            continue
        key = tool_key(p["folder"], x["tool"])
        t = p["tools"][key]
        entry = (registry or {}).get(key) or {}
        impact = {y["name"]: y.get("impact") for y in entry.get("tools") or []}
        allowed = x.get("allowed_tools") or list(impact)
        if registry is not None:
            if not entry:
                sys.exit(f"{a['name']}: tool {key} is not published on the gateway (tool-deploy publishes it)")
            if not set(allowed) <= set(impact):
                sys.exit(f"{a['name']}: allowed_tools {sorted(set(allowed) - set(impact))} are not exposed by {key}; "
                         f"exposed: {sorted(impact)}")
            if x.get("require_approval") == "never" and any(impact.get(n) == "write" for n in allowed):
                sys.exit(f"{a['name']}: require_approval never is for read tools only; "
                         f"{sorted(n for n in allowed if impact.get(n) == 'write')} of {key} change data")
        approval = x.get("require_approval") or ("always" if any(impact.get(n) == "write" for n in allowed) else "never")
        out.append({"type": "mcp", "server_label": re.sub(r"[^A-Za-z0-9_]", "_", key.split("/", 1)[1]),
                    "server_url": t["server_url"], "project_connection_id": t["connection"],
                    "allowed_tools": allowed, "require_approval": approval})
    return out


def load_project(name):
    folder = os.path.join(PROJECTS, name)
    p = yaml.safe_load(read(folder, "project.yaml"))
    p["folder"] = name
    # Endpoint of the Foundry project in the environment's agent account (onboarding's output foundry_project_endpoint).
    # The environment comes from the GitHub environment's variables (FOUNDRY_ACCOUNT, APIM_NAME); offline validation
    # runs without them.
    account = os.environ.get("FOUNDRY_ACCOUNT", "")
    p["foundry_project_endpoint"] = f"https://{account}.services.ai.azure.com/api/projects/{foundry_project(p)}"
    p["docs"] = read(folder, p["docs_file"])
    apim = os.environ.get("APIM_NAME", "")
    p["tools_config"] = p.get("tools") or {}
    p["tools"] = project_tools(p, apim)
    p["agents"] = [load_agent(f, p) for f in sorted(glob.glob(os.path.join(folder, "agents", "*"))) if os.path.isdir(f)]
    # Evaluation judge: the agent's evals.yaml judge_model, else the platform default (variable EVAL_JUDGE_MODEL, a
    # gateway model name) through the project's own connection.
    conn = (p.get("models") or {}).get("connection", "platform-models")
    for a in p["agents"]:
        if a.get("evals") and not a["evals"].get("judge_model") and os.environ.get("EVAL_JUDGE_MODEL"):
            a["evals"]["judge_model"] = f"{conn}/{os.environ['EVAL_JUDGE_MODEL']}"
    return p


# Content safety at the gateway (fragment model-content-safety): platform defaults. A project's
# models.content_safety may only be stricter. Keep in step with onboarding/terraform/locals.tf.
CONTENT_SAFETY_DEFAULTS = {"hate": 4, "sexual": 4, "self_harm": 4, "violence": 4, "prompt_shields": True,
                           "check_answers": False}   # check_answers: opt-in answer checks, off by default


def validate_models(n, p):
    """Connected models (README, use-case onboarding): when project.yaml has a models section, every agent and evaluation judge
    must use "<connection>/<allowed model>". Whether the model is registered and has capacity is checked against the
    gateway by the use-case-onboarding pipeline, which runs before deploy."""
    m = p.get("models")
    if not m:
        return []
    errors = []
    conn = m.get("connection", "platform-models")
    allowed = m.get("allowed") or []
    if not NAME_RE.match(conn):
        errors.append(f"{n}: models.connection must use lowercase letters, digits and hyphens")
    if not allowed:
        errors.append(f"{n}: models.allowed lists no models")
    for x in allowed:
        if "calls_per_minute" in x or "calls_per_day" in x:   # a classic ML model (api score): calls, no tokens
            cpm, cpd = x.get("calls_per_minute"), x.get("calls_per_day")
            if not x.get("name") or not isinstance(cpm, int) or not isinstance(cpd, int) or cpm <= 0 or cpd < cpm:
                errors.append(f"{n}: models.allowed entry {x.get('name')!r} (classic ML) needs name, calls_per_minute > 0 "
                              "and calls_per_day >= calls_per_minute")
            if "tokens_per_minute" in x or "tokens_per_day" in x or x.get("content_safety") is not None:
                errors.append(f"{n}: models.allowed entry {x.get('name')!r}: a classic ML model has calls limits only "
                              "(no tokens, no content_safety)")
            continue
        tpm, tpd = x.get("tokens_per_minute"), x.get("tokens_per_day")
        if not x.get("name") or not isinstance(tpm, int) or not isinstance(tpd, int) or tpm <= 0 or tpd < tpm:
            errors.append(f"{n}: models.allowed entry {x.get('name')!r} needs name, tokens_per_minute > 0 and "
                          "tokens_per_day >= tokens_per_minute")
        st = x.get("status", "available")
        if st not in MODEL_STATUSES:
            errors.append(f"{n}: models.allowed[{x.get('name')}].status must be one of {list(MODEL_STATUSES)}")
        elif st == "evaluating" and isinstance(tpm, int) and tpm > EVALUATING_TPM_CAP:
            errors.append(f"{n}: models.allowed[{x.get('name')}] is evaluating: at most {EVALUATING_TPM_CAP} tokens per "
                          "minute (evaluation only)")
    scopes = [("models.content_safety", m.get("content_safety"))] + [
        (f"models.allowed[{x.get('name')}].content_safety", x.get("content_safety")) for x in allowed]
    for scope, cs in scopes:
        if cs is None:
            continue
        if not isinstance(cs, dict):
            errors.append(f"{n}: {scope} must be a mapping")
            continue
        for k, v in cs.items():
            if k not in CONTENT_SAFETY_DEFAULTS:
                errors.append(f"{n}: {scope}.{k} is unknown; use {', '.join(CONTENT_SAFETY_DEFAULTS)}")
            elif k == "prompt_shields":
                if v is not True:
                    errors.append(f"{n}: {scope}.prompt_shields can only be true (it can't be turned off)")
            elif k == "check_answers":
                if not isinstance(v, bool):
                    errors.append(f"{n}: {scope}.check_answers must be true or false (default false)")
            elif isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= CONTENT_SAFETY_DEFAULTS[k]:
                errors.append(f"{n}: {scope}.{k} must be a whole number from 0 to {CONTENT_SAFETY_DEFAULTS[k]} "
                              "(platform default; lower blocks more, settings can only be stricter)")
    usable = {f"{conn}/{x.get('name')}" for x in allowed if "calls_per_minute" not in x and "calls_per_day" not in x}
    for a in p["agents"]:
        if a.get("model") not in usable:
            errors.append(f"{n}/{a['folder']}: model {a.get('model')!r} must be one of {sorted(usable)} "
                          "(models are reached through the gateway connection)")
        judge = (a.get("evals") or {}).get("judge_model")
        if judge and judge not in usable:
            errors.append(f"{n}/{a['folder']}: evals judge_model {judge!r} must be one of {sorted(usable)}")
    return errors


def validate_foundry_project(n, p):
    """Each project has its own Foundry project (foundry.project, default: the folder name), created by use-case
    onboarding (onboarding/terraform), and its agents reach models only through the gateway,
    so models: is required."""
    errors = []
    raw = yaml.safe_load(read(os.path.join(PROJECTS, n), "project.yaml")) or {}
    if "foundry_project_endpoint" in raw:
        errors.append(f"{n}: foundry_project_endpoint isn't a project.yaml setting; set foundry.project (onboarding creates it)")
    fp = foundry_project(p)
    if not NAME_RE.match(fp):
        errors.append(f"{n}: foundry.project must use lowercase letters, digits and hyphens")
    if not (p.get("models") or {}).get("allowed"):
        errors.append(f"{n}: models.allowed is required (agents reach models only through the gateway)")
    conn = (p.get("models") or {}).get("connection", "platform-models")
    for f in sorted(glob.glob(os.path.join(PROJECTS, "*", "project.yaml"))):
        other = os.path.basename(os.path.dirname(f))
        q = yaml.safe_load(open(f, encoding="utf-8")) or {}
        if other == n:
            continue
        if (q.get("foundry") or {}).get("project", other) == fp:
            errors.append(f"{n}: Foundry project '{fp}' is also named by {other}; each project has its own")
        # Foundry connection names are unique per agent account, not per project.
        shared_envs = set(project_environments(q)) & set(project_environments(p))
        if (shared_envs
                and (q.get("models") or {}).get("connection", "platform-models") == conn):
            errors.append(f"{n}: models.connection '{conn}' is also used by {other} in environment(s) "
                          f"{', '.join(sorted(shared_envs))}; connection names are unique per Foundry account")
    return errors


def validate_hosted(scope, a):
    """Offline checks of a hosted agent: its code (container: a Dockerfile; code: entry point and runtime), size,
    protocols, no secrets."""
    errors, code = [], a.get("code") or {}
    if bool(a.get("container")) == bool(a.get("code")):
        errors.append(f"{scope}: a hosted agent needs exactly one of container (image built from a Dockerfile, the "
                      "default) or code (zip built by Foundry)")
        return errors
    if a.get("container"):
        c = a["container"]
        if not a.get("code_zip"):
            errors.append(f"{scope}: container.source_dir must be a folder with the agent's code and Dockerfile")
        elif not os.path.isfile(os.path.join(a["source_path"], c.get("dockerfile", "Dockerfile"))):
            errors.append(f"{scope}: {c.get('source_dir')}/{c.get('dockerfile', 'Dockerfile')} is missing")
        elif not os.path.isfile(os.path.join(a["source_path"], ".dockerignore")):
            errors.append(f"{scope}: {c.get('source_dir')}/.dockerignore is required (keeps .env and local files out of the image)")
    elif not a.get("code_zip"):
        errors.append(f"{scope}: code.source_dir must be a folder with the agent's code")
    else:
        import io
        import zipfile
        names = zipfile.ZipFile(io.BytesIO(a["code_zip"])).namelist()
        entry = (code.get("entry_point") or [None, None])[-1]
        if not isinstance(code.get("entry_point"), list) or entry not in names:
            errors.append(f"{scope}: code.entry_point must be a command list whose last item is a file in "
                          f"{code.get('source_dir')} (e.g. [python, main.py])")
        if not {"pyproject.toml", "requirements.txt"} & set(names):
            errors.append(f"{scope}: {code.get('source_dir')} needs pyproject.toml or requirements.txt")
        if len(a["code_zip"]) > 250 * 1024 * 1024:
            errors.append(f"{scope}: the code zip is over Foundry's 250 MB limit")
    if a.get("code") and code.get("runtime") not in HOSTED_RUNTIMES:
        errors.append(f"{scope}: code.runtime must be one of {sorted(HOSTED_RUNTIMES)}")
    if a.get("code") and code.get("dependency_resolution", "remote_build") not in ("remote_build", "bundled"):
        errors.append(f"{scope}: code.dependency_resolution must be remote_build or bundled")
    if (str(a.get("cpu")), str(a.get("memory"))) not in HOSTED_SIZES:
        errors.append(f"{scope}: cpu/memory must be one of {sorted(HOSTED_SIZES)}")
    protocols = {p.get("protocol") for p in (a.get("protocols") or [])}
    if not protocols <= HOSTED_PROTOCOLS:
        errors.append(f"{scope}: protocols must be from {sorted(HOSTED_PROTOCOLS)} (what the gateway passes through)")
    if "responses" not in protocols:
        errors.append(f"{scope}: protocols must include responses: the evaluation gate and smoke tests use it")
    sources = [("agent.yaml environment", a.get("environment") or {})] + \
              [(f"env/{e}.env", values) for e, values in (a.get("env_files") or {}).items()]
    for where, values in sources:
        if "__error__" in values:
            errors.append(f"{scope}: {where}: {values['__error__']}")
            continue
        for k in values:
            if SECRET_NAME.search(k):
                errors.append(f"{scope}: {where}: {k} looks like a secret; use Key Vault (one per environment) "
                              "with the agent's identity")
            if k in RESERVED_ENV:
                errors.append(f"{scope}: {where}: {k} is set by the platform and can't be overridden")
            if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", str(k)):
                errors.append(f"{scope}: {where}: {k!r} isn't a valid environment variable name")
    return errors


def validate_tools(n, p):
    """Offline checks of the tools the project owns (tools/<tool>/tool.yaml), of project.yaml tools.use and of its
    agents' tools: lists. A tool of another repository is checked against the gateway registry by use-case onboarding
    (published, shared with this project) and by deploy (allowed_tools, approvals). Whether a managed_identity tool's
    backend accepts APIM is the owning team's grant; tool-deploy's tests prove it through the gateway."""
    errors = []
    fp = foundry_project(p)
    local = load_tools()
    for key, t in local.items():
        if t["owner_project"] != n:
            continue
        ref = t["folder"]
        s = f"{n}/tools/{ref}"
        if t.get("name") != ref or not re.match(r"^[a-z0-9][a-z0-9-]{1,40}$", ref):
            errors.append(f"{s}: name must match the folder (lowercase letters, digits, hyphens; at most 41)")
        for k in ("display_name", "description", "owner"):
            if not t.get(k):
                errors.append(f"{s}: '{k}' is required")
        if t.get("type") != "mcp":
            errors.append(f"{s}: type must be mcp (an MCP server over streamable HTTP)")
        b = t.get("backend") or {}
        if not re.match(r"^https://[^/]+/.*[^/]$", str(b.get("url", ""))):
            errors.append(f"{s}: backend.url must be the https MCP endpoint, e.g. https://host/api/mcp")
        if b.get("auth", "none") not in TOOL_AUTH:
            errors.append(f"{s}: backend.auth must be one of {sorted(TOOL_AUTH)}")
        if b.get("auth") == "managed_identity" and not str(b.get("audience", "")).startswith(("api://", "https://")):
            errors.append(f"{s}: backend.auth managed_identity needs backend.audience (the backend's app ID URI)")
        exposed = [y.get("name") for y in t.get("tools") or []]
        if not exposed or len(set(exposed)) != len(exposed) or not all(exposed):
            errors.append(f"{s}: tools must list the exposed MCP tools, each once, by name")
        for y in t.get("tools") or []:
            if y.get("impact") not in TOOL_IMPACTS:
                errors.append(f"{s}: tools[{y.get('name')}].impact must be one of {sorted(TOOL_IMPACTS)}")
        rate = (t.get("gateway") or {}).get("rate_limit_per_minute")
        if not isinstance(rate, int) or isinstance(rate, bool) or rate <= 0:
            errors.append(f"{s}: gateway.rate_limit_per_minute must be a positive integer")
        for other in t.get("shared_with") or []:
            other = str(other)
            if other == fp:
                errors.append(f"{s}: shared_with lists the owner's own Foundry project {fp}; it always has access")
            elif not (NAME_RE.match(other) or re.match(r"^/subscriptions/[^/]+/resource[gG]roups/[^/]+/providers/"
                                                         r"Microsoft\.CognitiveServices/accounts/[^/]+/projects/[^/]+$", other)):
                errors.append(f"{s}: shared_with {other!r}: a Foundry project name (this environment's agent account) "
                              "or a full Foundry project resource ID")
        if not t["has_docs"]:
            errors.append(f"{s}: docs_file is required (the tool's page for agent builders)")
        tests = t.get("tests") or []
        if not any(x.get("expect") == "called" for x in tests):
            errors.append(f"{s}: tests_file needs at least one test with expect: called")
        for x in tests:
            if x.get("expect") not in TOOL_TEST_EXPECT or not x.get("input") or not x.get("tool"):
                errors.append(f"{s}: each test needs input, tool and expect ({sorted(TOOL_TEST_EXPECT)})")
            elif (x["expect"] == "called") != (x["tool"] in exposed):
                errors.append(f"{s}: test for {x['tool']}: expect called for an exposed tool, refused for any other")
    use = (p.get("tools_config") or {}).get("use") or []
    for u in use:
        if not TOOL_USE_RE.match(str(u)):
            errors.append(f"{n}: tools.use {u!r} must be <owner project>/<tool>")
        elif u in local:   # owner in this repository: check sharing now rather than at onboarding
            t = local[u]
            if t["owner_project"] != n and fp not in [str(x) for x in t.get("shared_with") or []]:
                errors.append(f"{n}: tools.use {u}: not shared with Foundry project {fp} (owner's tool.yaml shared_with)")
    if len(set(map(str, use))) != len(use):
        errors.append(f"{n}: tools.use lists a tool twice")
    for a in p["agents"]:
        for x in a.get("tools") or []:
            s = f"{n}/{a['folder']}: tools[{x.get('tool') or x.get('model')}]"
            if a["kind"] != "prompt":
                errors.append(f"{s}: tools: is for prompt agents; a hosted agent's code calls its tools itself")
                continue
            if "model" in x:   # a classic ML model the project may use (models.allowed with calls limits)
                if "tool" in x:
                    errors.append(f"{s}: an entry is either - tool: or - model:, not both")
                elif x["model"] not in score_models(p):
                    errors.append(f"{s}: add {x['model']} to project.yaml models.allowed with calls_per_minute and "
                                  f"calls_per_day first (a classic ML model); classic ML models allowed: "
                                  f"{sorted(score_models(p)) or 'none'}")
                elif not isinstance(x.get("columns", []), list):
                    errors.append(f"{s}: columns must be a list of the model's input feature names")
                continue
            key = tool_key(n, x.get("tool"))
            if key not in p["tools"]:
                errors.append(f"{s}: add {key} to project.yaml tools.use first; used: {sorted(p['tools']) or 'none'}")
                continue
            if x.get("require_approval", "always") not in TOOL_APPROVALS:
                errors.append(f"{s}: require_approval must be one of {sorted(TOOL_APPROVALS)}")
            t = p["tools"][key]["definition"]
            if t:   # defined in this repository: check now; otherwise deploy checks against the gateway registry
                impact = {y.get("name"): y.get("impact") for y in t.get("tools") or []}
                allowed = x.get("allowed_tools") or list(impact)
                if not set(allowed) <= set(impact):
                    errors.append(f"{s}: allowed_tools {sorted(set(allowed) - set(impact))} not exposed; use from {sorted(impact)}")
                if x.get("require_approval") == "never" and any(impact.get(k) == "write" for k in allowed):
                    errors.append(f"{s}: require_approval never is for read tools only; "
                                  f"{sorted(k for k in allowed if impact.get(k) == 'write')} change data")
    return errors


EVAL_TYPES = {"builtin", "prompt", "rubric", "code", "custom"}


def validate_evals_v2(scope, folder, ev, agent_kind="prompt"):
    """evals.yaml with schema: 2 (evaluators/README.md). Paths under evaluators/ are the shared library at the
    repository root, others are relative to the agent's folder."""
    errors = []

    def path(rel):
        return os.path.join(ROOT, rel) if rel.startswith("evaluators/") else os.path.join(folder, rel)

    if not ev.get("judge_model"):
        errors.append(f"{scope}: evals judge_model is required")
    rows, ids = 0, set()
    for ds in ev.get("datasets") or []:
        f = path(ds.get("path") or "")
        if not ds.get("name") or not os.path.isfile(f):
            errors.append(f"{scope}: dataset {ds.get('name')!r}: name and an existing path are required")
            continue
        for i, line in enumerate(open(f, encoding="utf-8"), 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                errors.append(f"{scope}: {ds['path']}:{i}: not a JSON object")
                continue
            if not all(isinstance(row.get(k), str) and row[k].strip() for k in ("id", "query", "ground_truth")):
                errors.append(f"{scope}: {ds['path']}:{i}: id, query and ground_truth are required")
            elif row["id"] in ids:
                errors.append(f"{scope}: {ds['path']}:{i}: id {row['id']!r} is used twice")
            ids.add(row.get("id"))
            exp = row.get("expected")
            if exp is not None and not isinstance(exp, dict):
                errors.append(f"{scope}: {ds['path']}:{i}: expected must be an object")
            rows += 1
    if not ev.get("datasets") or rows < 3:
        errors.append(f"{scope}: the evaluation datasets need at least 3 rows")
    names = set()
    for e in ev.get("evaluators") or []:
        name, kind = e.get("name"), e.get("type")
        if not name or name in names:
            errors.append(f"{scope}: every evaluator needs a unique name ({name!r})")
        names.add(name)
        if kind not in EVAL_TYPES:
            errors.append(f"{scope}: evaluator {name}: type must be one of {sorted(EVAL_TYPES)}")
            continue
        if kind == "custom":
            mod = (e.get("path") or "").rsplit(".", 1)[0]
            f = os.path.join(ROOT if mod.startswith("evaluators.") else folder, *mod.split(".")) + ".py"
            if "." not in (e.get("path") or "") or not os.path.isfile(f):
                errors.append(f"{scope}: evaluator {name}: path must name a class in an existing module ({f})")
            continue
        if not e.get("ref") or (kind == "builtin") != str(e["ref"]).startswith("builtin."):
            errors.append(f"{scope}: evaluator {name}: ref is required (builtin.<name> for builtin evaluators only)")
        if kind != "builtin" and e.get("ref"):   # the catalog name says who owns it (evaluators/README.md, Names)
            shared, agent = str(e.get("source") or "").startswith("evaluators/"), os.path.basename(folder)
            if shared and not e["ref"].startswith("platform-"):
                errors.append(f"{scope}: evaluator {name}: a shared evaluator's ref starts with platform-")
            if not shared and not e["ref"].startswith(f"{agent}-"):
                errors.append(f"{scope}: evaluator {name}: the agent's own evaluator's ref starts with {agent}-")
        if kind != "builtin" and not os.path.isfile(path(e.get("source") or "")):
            errors.append(f"{scope}: evaluator {name}: source {e.get('source')!r} not found")
        if e.get("exclude_criteria") is not None and (kind != "rubric" or not isinstance(e["exclude_criteria"], list)):
            errors.append(f"{scope}: evaluator {name}: exclude_criteria is a list, for rubric evaluators only")
        if kind == "rubric" and not ev.get("rubric_generation_model"):
            errors.append(f"{scope}: evaluator {name}: rubric_generation_model is required for rubric evaluators")
        if kind == "prompt" and e.get("source") and os.path.isfile(path(e["source"])):
            text = open(path(e["source"]), encoding="utf-8").read()
            if "{{response}}" not in text or '"result"' not in text:
                errors.append(f"{scope}: evaluator {name}: a prompt needs {{{{response}}}} and the JSON output "
                              '{"result": ..., "reason": ...}')
    if not names:
        errors.append(f"{scope}: at least one evaluator is required")
    for key, val in ((ev.get("gate") or {}).get("min_pass_rate") or {}).items():
        if key != "default" and key not in names:
            errors.append(f"{scope}: gate.min_pass_rate.{key}: no evaluator with that name")
        if not isinstance(val, (int, float)) or not 0 < float(val) <= 1:
            errors.append(f"{scope}: gate.min_pass_rate.{key} must be in (0, 1]")
    live = ev.get("live")
    if live is not None:   # live evaluation of production answers (eval_pipeline.py live, after register)
        by_name = {e.get("name"): e for e in ev.get("evaluators") or []}
        if not isinstance(live, dict):
            return errors + [f"{scope}: live must be a mapping (prompt agents: sampling_rate, max_hourly_runs; "
                             "hosted agents: every_hours, max_traces; and evaluators)"]
        if agent_kind == "hosted":   # a scheduled evaluation of the agent's traces (Foundry's rules on responses are prompt-only)
            if not isinstance(live.get("every_hours"), int) or not 1 <= live["every_hours"] <= 24:
                errors.append(f"{scope}: live.every_hours (hosted agent) is how often the traces are scored, 1 to 24")
            if not isinstance(live.get("max_traces"), int) or not 1 <= live["max_traces"] <= 1000:
                errors.append(f"{scope}: live.max_traces (hosted agent) is the sample per run, 1 to 1000")
            for k in ("sampling_rate", "max_hourly_runs"):
                if k in live:
                    errors.append(f"{scope}: live.{k} is for prompt agents; a hosted agent uses every_hours, max_traces")
        else:
            if not isinstance(live.get("sampling_rate"), int) or not 0 < live["sampling_rate"] <= 100:
                errors.append(f"{scope}: live.sampling_rate is a whole percentage, 1 to 100")
            if not isinstance(live.get("max_hourly_runs"), int) or live["max_hourly_runs"] < 1:
                errors.append(f"{scope}: live.max_hourly_runs must be a positive integer")
            for k in ("every_hours", "max_traces"):
                if k in live:
                    errors.append(f"{scope}: live.{k} is for hosted agents; a prompt agent uses sampling_rate, "
                                  "max_hourly_runs")
        if not live.get("evaluators") or not isinstance(live["evaluators"], list):
            errors.append(f"{scope}: live.evaluators lists at least one evaluator name")
        for n in live.get("evaluators") or []:
            e = by_name.get(n)
            if not e:
                errors.append(f"{scope}: live.evaluators: no evaluator named {n!r}")
            elif e.get("type") not in ("builtin", "prompt", "rubric"):
                errors.append(f"{scope}: live evaluator {n}: only builtin, prompt and rubric evaluators score live "
                              "answers (code evaluators need the golden row; custom ones run in the pipeline)")
            elif e["type"] == "prompt" and os.path.isfile(path(e.get("source") or "")) \
                    and "{{ground_truth}}" in open(path(e["source"]), encoding="utf-8").read():
                errors.append(f"{scope}: live evaluator {n}: its prompt uses {{{{ground_truth}}}}, which live answers "
                              "don't have")
    return errors


def validate(names):
    errors = []
    library = pii_library()
    for name, pattern in library.items():   # the shared patterns (templates/pii-patterns.yaml) behave as documented
        errors += check_pii_pattern("templates/pii-patterns.yaml", name, pattern)
    for n in names:
        try:
            p = load_project(n)
        except Exception as e:  # missing file, bad YAML
            errors.append(f"{n}: {e}")
            continue
        if "environment" in p:
            errors.append(f"{n}: use environments: [<env>, ...] (optional: only to restrict the stages), not environment")
        if "environments" in p:
            envs = p["environments"]
            if not isinstance(envs, list) or not envs or len(set(map(str, envs))) != len(envs) \
                    or not all(e in STAGES for e in envs):
                errors.append(f"{n}: environments (optional) restricts the stages: a list of {list(STAGES)}, each once; "
                              "leave it out to deploy to every stage the platform offers")
        if p.get("name") != n or not NAME_RE.match(n):
            errors.append(f"{n}: name must match the folder and use lowercase letters, digits and hyphens")
        for key in ("display_name", "owner", "gateway"):
            if not p.get(key):
                errors.append(f"{n}: '{key}' is required")
        g = p.get("gateway") or {}
        if not str(g.get("path", "")).startswith("ai/"):
            errors.append(f"{n}: gateway.path must start with ai/")
        if not p["agents"] and not p.get("platform_evaluation"):
            # Only the platform's evaluation project (platform_evaluation: true) has no agents: the platform
            # evaluation (ai-gateway model-evaluation) targets the models themselves.
            errors.append(f"{n}: the project has no agents")
        for a in p["agents"]:
            an = a["folder"]
            if a.get("name") != an or not NAME_RE.match(an):
                errors.append(f"{n}/{an}: name must match the folder and use lowercase letters, digits and hyphens")
            for key in ("display_name", "description", "owner", "model"):
                if not a.get(key):
                    errors.append(f"{n}/{an}: '{key}' is required")
            if (not isinstance(a["access"], list) or not a["access"] or len(set(a["access"])) != len(a["access"])
                    or any(x not in ACCESS for x in a["access"])):
                errors.append(f"{n}/{an}: access must be a list of {list(ACCESS)}, each once: [gateway] (the agent app "
                              "role; default), [foundry] (the caller's Foundry role) or [gateway, foundry] (either)")
            if a["kind"] not in KINDS:
                errors.append(f"{n}/{an}: kind must be one of {sorted(KINDS)}")
            elif a["kind"] == "prompt" and len(a.get("instructions", "").strip()) < 20:
                errors.append(f"{n}/{an}: instructions are empty or too short")
            elif a["kind"] == "hosted":
                errors += validate_hosted(f"{n}/{an}", a)
            errors += validate_toolboxes(f"{n}/{an}", n, a)
            errors += validate_pii(f"{n}/{an}", a, library)
            for e in a.get("env_files") or {}:
                if a["kind"] != "hosted":
                    errors.append(f"{n}/{an}: env/{e}.env: environment files are for hosted agents (a prompt agent has "
                                  "no code to read them)")
                elif e not in STAGES:
                    errors.append(f"{n}/{an}: env/{e}.env: {e} isn't a stage ({', '.join(STAGES)})")
                elif p.get("environments") and e not in p["environments"]:
                    errors.append(f"{n}/{an}: env/{e}.env: {n} doesn't deploy to {e} (project.yaml environments)")
            if not a.get("tests"):
                errors.append(f"{n}/{an}: at least one smoke test is required")
            ev = a.get("evals") or {}
            if not ev:
                errors.append(f"{n}/{an}: evals_file with a Foundry evaluation is required")
            elif ev.get("schema") == 2:   # target eval schema: the evaluation section (scripts/eval_pipeline.py)
                errors += validate_evals_v2(f"{n}/{an}", os.path.join(PROJECTS, n, "agents", a["folder"]), ev, a["kind"])
            else:
                if len(ev.get("dataset") or []) < 3:
                    errors.append(f"{n}/{an}: the evaluation dataset needs at least 3 queries")
                if not set(ev.get("evaluators") or []) <= EVALUATORS or not ev.get("evaluators"):
                    errors.append(f"{n}/{an}: evaluators must be from {sorted(EVALUATORS)}")
                if not a.get("instructions") and set(ev.get("evaluators") or []) & INSTRUCTION_EVALUATORS:
                    errors.append(f"{n}/{an}: {sorted(INSTRUCTION_EVALUATORS)} judge against the agent's instructions:"
                                  " add instructions_file (for a hosted agent, the behaviour its code implements)")
                if not 0 < float(ev.get("min_pass_rate", 0)) <= 1 or not ev.get("judge_model"):
                    errors.append(f"{n}/{an}: min_pass_rate (0-1] is required, and a judge: judge_model, or the "
                                  "platform default (variable EVAL_JUDGE_MODEL)")
                if not 0 <= float(ev.get("margin", 0.10)) < 1:
                    errors.append(f"{n}/{an}: margin (optional) is how far below the serving version's pass rate a new "
                                  "version may score, [0-1)")
                if not 0 < float(ev.get("min_coverage", 1.0)) <= 1:
                    errors.append(f"{n}/{an}: min_coverage (optional) is the share of queries that must be scored, (0-1]")
        errors += validate_models(n, p)
        errors += validate_foundry_project(n, p)
        errors += validate_tools(n, p)
        for scope, lim in [(n, g)] + [(f"{n}/{a['folder']}", a.get("gateway") or {}) for a in p["agents"]]:
            for key in ("rate_limit_per_minute", "quota_per_day"):
                if not isinstance(lim.get(key), int) or lim[key] <= 0:
                    errors.append(f"{scope}: gateway.{key} must be a positive integer")
        print(f"{n}: {len(p['agents'])} agent(s) checked")
    if errors:
        sys.exit("Validation failed:\n  " + "\n  ".join(errors))
    print(f"OK: {len(names)} project(s)")


def pii_library():
    """The shared regex patterns agents choose from (templates/pii-patterns.yaml): name -> definition."""
    return (yaml.safe_load(read(os.path.join(ROOT, "templates"), "pii-patterns.yaml")) or {}).get("patterns") or {}


def check_pii_pattern(scope, name, p):
    """One regex pattern (shared or an agent's custom one): it runs in APIM (.NET), checked here with the `regex`
    package (variable-length lookbehind, like .NET), with its examples."""
    import regex   # scripts/requirements.txt
    if not PII_NAME_RE.match(str(name)):
        return [f"{scope}: PII pattern name '{name}': letters and digits, starting with a letter (it becomes the tag [{name}])"]
    if not isinstance(p, dict) or set(p) - {"description", "regex", "must_match", "must_not_match"}:
        return [f"{scope}: PII pattern {name}: a mapping with regex, must_match, must_not_match (and description)"]
    rx, errs = p.get("regex"), []
    if not isinstance(rx, str) or not rx or len(rx) > 300:
        return [f"{scope}: PII pattern {name}: regex is required, at most 300 characters"]
    if "{{" in rx or "}}" in rx:
        errs.append(f"{scope}: PII pattern {name}: no '{{{{' or '}}}}' (APIM reads them as a named value)")
    if re.search(r"\\[1-9]|\\k<|\(\?P=", rx):
        errs.append(f"{scope}: PII pattern {name}: no backreferences")
    if re.search(r"\((?:[^()\\]|\\.)*[+*}]\)[+*{]", rx):
        errs.append(f"{scope}: PII pattern {name}: no nested quantifiers such as (\\d+)+ (they can run for ever)")
    try:
        compiled = regex.compile(rx)
    except regex.error as e:
        return errs + [f"{scope}: PII pattern {name}: regex doesn't compile: {e}"]
    for key, want in (("must_match", True), ("must_not_match", False)):
        examples = p.get(key)
        if not isinstance(examples, list) or not examples or not all(isinstance(x, str) for x in examples):
            errs.append(f"{scope}: PII pattern {name}: {key} needs at least one example (a list of strings)")
            continue
        for x in examples:
            if bool(compiled.search(x, timeout=1)) != want:
                errs.append(f"{scope}: PII pattern {name}: should {'' if want else 'not '}match {x!r}")
    return errs


def validate_pii(scope, a, library):
    """agent.yaml pii (optional; without it the agent isn't checked): what the gateway does with personal data in
    what callers send the agent. mode, on_unavailable, language_service (Azure AI Language), regex (patterns)."""
    pii = a.get("pii")
    if pii is None:
        return []
    if not isinstance(pii, dict):
        return [f"{scope}: pii must be a mapping: mode, on_unavailable, language_service, regex"]
    errs = []
    if set(pii) - {"mode", "on_unavailable", "language_service", "regex"}:
        errs.append(f"{scope}: pii accepts only mode, on_unavailable, language_service, regex "
                    f"(not {', '.join(sorted(set(pii) - {'mode', 'on_unavailable', 'language_service', 'regex'}))})")
    mode = pii.get("mode")
    if mode not in PII_MODES:
        errs.append(f"{scope}: pii.mode must be one of {list(PII_MODES)}")
    if pii.get("on_unavailable", "block") not in PII_ON_UNAVAILABLE:
        errs.append(f"{scope}: pii.on_unavailable must be block (default: refuse the call when the check can't run) or allow")
    ls, rg = pii.get("language_service"), pii.get("regex")
    if mode in ("detect", "redact", "block") and ls is None and rg is None:
        errs.append(f"{scope}: pii.mode {mode} needs language_service, regex or both")
    if ls is not None:
        if not isinstance(ls, dict) or set(ls) - {"language", "min_confidence", "categories", "exclude"}:
            errs.append(f"{scope}: pii.language_service: a mapping of language, min_confidence, categories, exclude "
                        "(use {} for the defaults)")
        else:
            if not PII_LANGUAGE_RE.match(str(ls.get("language", "en"))):
                errs.append(f"{scope}: pii.language_service.language: a language code such as th or en")
            mc = ls.get("min_confidence", 0.8)
            if isinstance(mc, bool) or not isinstance(mc, (int, float)) or not 0 <= mc <= 1:
                errs.append(f"{scope}: pii.language_service.min_confidence: a number from 0 to 1 (default 0.8)")
            for key in ("categories", "exclude"):
                v = ls.get(key, [])
                if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                    errs.append(f"{scope}: pii.language_service.{key}: a list of category names")
                elif set(v) - PII_LANGUAGE_CATEGORIES:
                    errs.append(f"{scope}: pii.language_service.{key}: not a GA Azure AI Language category: "
                                f"{', '.join(sorted(set(v) - PII_LANGUAGE_CATEGORIES))} (names are case-sensitive; "
                                "preview categories aren't accepted; for other formats use a regex pattern)")
            if isinstance(ls.get("categories"), list) and isinstance(ls.get("exclude"), list) \
                    and set(ls["categories"]) & set(ls["exclude"]):
                errs.append(f"{scope}: pii.language_service: a category can't be in both categories and exclude")
    if rg is not None:
        if not isinstance(rg, dict) or set(rg) - {"patterns", "custom"}:
            errs.append(f"{scope}: pii.regex: a mapping of patterns (names from templates/pii-patterns.yaml) and custom")
        else:
            pats, custom = rg.get("patterns") or [], rg.get("custom") or {}
            if not isinstance(pats, list) or not all(isinstance(x, str) for x in pats):
                errs.append(f"{scope}: pii.regex.patterns: a list of names from templates/pii-patterns.yaml")
            elif set(pats) - set(library):
                errs.append(f"{scope}: pii.regex.patterns: not in templates/pii-patterns.yaml: "
                            f"{', '.join(sorted(set(pats) - set(library)))} (shared: {', '.join(sorted(library))})")
            if not isinstance(custom, dict):
                errs.append(f"{scope}: pii.regex.custom: a mapping of name -> regex, must_match, must_not_match")
            else:
                for name, p in custom.items():
                    if name in library:
                        errs.append(f"{scope}: pii.regex.custom.{name}: a shared pattern has this name; list it under patterns")
                    errs += check_pii_pattern(f"{scope}: pii.regex.custom", name, p)
            if not pats and not custom:
                errs.append(f"{scope}: pii.regex needs patterns, custom or both")
    return errs


def pii_settings(a):
    """The agent's PII settings as the agent operation policy's placeholders (variables read by fragment agent-pii).
    An agent without pii gets mode off: the fragment does nothing."""
    pii = a.get("pii") or {}
    ls = pii.get("language_service") if isinstance(pii.get("language_service"), dict) else None
    rg = pii.get("regex") or {}
    library = pii_library()
    patterns = ([{"name": n, "regex": library[n]["regex"]} for n in rg.get("patterns") or []]
                + [{"name": n, "regex": p["regex"]} for n, p in (rg.get("custom") or {}).items()])
    def attr(v):   # an XML attribute value (the template has value="__X__")
        return str(v).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    return {
        "PII_MODE": pii.get("mode", "off"),
        "PII_ON_UNAVAILABLE": pii.get("on_unavailable", "block"),
        "PII_LANGUAGE_SERVICE": "true" if ls is not None else "false",
        "PII_LANGUAGE": attr((ls or {}).get("language", "en")),
        "PII_CATEGORIES": ",".join((ls or {}).get("categories") or []) or "all",
        "PII_EXCLUDE": ",".join((ls or {}).get("exclude") or []) or "none",
        "PII_MIN_CONFIDENCE": str(round(float((ls or {}).get("min_confidence", 0.8)) * 100)),
        "PII_PATTERNS": attr(json.dumps(patterns, ensure_ascii=True)),   # Thai as \\uXXXX: plain ASCII in the policy
    }


def pii_probes(a):
    """Smoke-test messages that the agent's PII check must catch: (text, expected category). One through the Language
    service (an email address) when the agent uses it for Email, one through its first regex pattern."""
    pii = a.get("pii") or {}
    if pii.get("mode", "off") == "off":
        return []
    probes, ls, rg = [], pii.get("language_service"), pii.get("regex") or {}
    if isinstance(ls, dict) and (not ls.get("categories") or "Email" in ls["categories"]) \
            and "Email" not in (ls.get("exclude") or []):
        probes.append(("Please send the receipt to pii.probe@example.com", "Email"))
    library = pii_library()
    named = [(n, library[n]) for n in rg.get("patterns") or []] + list((rg.get("custom") or {}).items())
    if named:
        probes.append((named[0][1]["must_match"][0], named[0][0]))
    return probes


def pii_doc(a):
    """What the agent's Developer Portal page says about the PII check."""
    pii = a.get("pii") or {}
    mode = pii.get("mode", "off")
    if mode == "off":
        return ""
    ls, rg = pii.get("language_service"), pii.get("regex") or {}
    what = []
    if isinstance(ls, dict):
        what.append(", ".join(f"`{c}`" for c in ls.get("categories") or []) or "all personal data categories")
    what += [f"`{n}`" for n in (rg.get("patterns") or []) + list(rg.get("custom") or {})]
    action = {
        "detect": "and passes your request on unchanged; the response header `x-pii-detected` lists what it found "
                  "(categories and counts, never the values)",
        "redact": "and replaces it with tags such as `[Email]` before the agent sees it; the response header "
                  "`x-pii-detected` lists what was replaced (categories and counts, never the values)",
        "block": "and refuses a message that contains any with `400 pii_detected` (the categories found are in the "
                 "error); the agent never receives it",
    }[mode]
    unavailable = (" If the check can't run, the call is refused with `503 pii_check_unavailable` (or `413 "
                   "pii_check_too_large` for a message over about 25,000 characters)."
                   if pii.get("on_unavailable", "block") == "block" and mode != "detect" else "")
    return (f"\n\n**Personal data:** the gateway checks your messages for {', '.join(what)} {action}."
            + unavailable)


def validate_toolboxes(scope, project, a):
    """agent.yaml toolboxes: toolboxes of the agent's project (projects/<p>/toolboxes/<t>.yaml). A hosted agent reads them
    at run time (TOOLBOX_ENDPOINT); a prompt agent uses their skills only through the Copilot harness (harness:
    microsoft_copilot_preview, chosen when the agent is created), with the skill versions fixed per agent version."""
    errors, boxes = [], project_toolboxes(project)
    if not isinstance(a["toolboxes"], list) or any(not isinstance(t, str) for t in a["toolboxes"]):
        return [f"{scope}: toolboxes must be a list of toolbox names"]
    for t in a["toolboxes"]:
        if t not in boxes:
            errors.append(f"{scope}: toolbox {t} is not in projects/{project}/toolboxes/ (released by skills-release)")
    if a.get("harness") not in (None, HARNESS):
        errors.append(f"{scope}: harness must be {HARNESS} (or left out)")
    if a.get("harness") and a["kind"] != "prompt":
        errors.append(f"{scope}: harness is for prompt agents (a hosted agent runs its own code)")
    if a["toolboxes"] and a["kind"] == "prompt" and a.get("harness") != HARNESS:
        errors.append(f"{scope}: a prompt agent uses toolbox skills only through the Copilot harness: set harness: "
                      f"{HARNESS} (preview; Foundry must have it enabled for the subscription, and it can be chosen "
                      "only when the agent is created)")
    return errors


def prompt_skills(p, project, a):
    """A prompt agent's skills: every skill its toolboxes list (Git), at the skill's current default version in Foundry.
    Fixed in the agent version (Foundry stores the resolved version), so a new default reaches the agent through a new
    agent version: evaluated, approved, then served."""
    import requests as rq
    boxes, out = project_toolboxes(p["folder"]), []
    token = cred.get_token("https://ai.azure.com/.default").token
    for t in a["toolboxes"]:
        for s in boxes[t].get("skills") or []:
            r = rq.get(f"{p['foundry_project_endpoint']}/skills/{s}", params={"api-version": "v1"}, timeout=60,
                       headers={"Authorization": f"Bearer {token}", "Foundry-Features": "Skills=V1Preview"})
            if r.status_code != 200:
                sys.exit(f"{a['name']}: skill {s} (toolbox {t}) is not in Foundry yet: run skills-release first "
                         f"({r.status_code})")
            if s not in [x["name"] for x in out]:
                out.append({"name": s, "version": str(r.json()["default_version"])})
    return out


# ----------------------------------------------------------------------------- Foundry
def deploy(name):
    from azure.ai.projects import AIProjectClient
    from azure.ai.projects.models import PromptAgentDefinition
    p = load_project(name)
    refuse_embedding_models(p)
    project = AIProjectClient(endpoint=p["foundry_project_endpoint"], credential=cred)
    # Exposed tools and their impact, from the gateway registry (any repository's tools), for the agents' tools: lists.
    used = {tool_key(name, x["tool"]) for a in p["agents"] for x in a.get("tools") or [] if "tool" in x}
    registry = {k: tool_registry(k) for k in sorted(used)}
    state = {}
    for a in p["agents"]:
        if a["kind"] == "prompt" and a["toolboxes"]:   # the skill versions are part of what is evaluated and approved
            a["skills"] = prompt_skills(p, name, a)
            a["definition_sha256"] = hashlib.sha256((a["definition_sha256"] + json.dumps(a["skills"])).encode()).hexdigest()
        served = served_version(a["name"])
        try:
            versions = list(project.agents.list_versions(a["name"]))
        except Exception:
            versions = []
        latest = max(versions, key=lambda v: int(v.version)) if versions else None
        if latest and (latest.metadata or {}).get("definition_sha256") == a["definition_sha256"]:
            approved = served == str(latest.version)
            summary(f"**{a['name']}**: Foundry definition unchanged, version {latest.version}"
                    + ("" if approved else f" (not yet approved; gateway serves {served or 'none'})"))
            state[a["name"]] = {"version": str(latest.version), "new": not approved}
            continue
        metadata = {"definition_sha256": a["definition_sha256"], "owner": a["owner"],
                    "git_commit": os.environ.get("GITHUB_SHA", "local")[:40], "deployed_by": "agent-deployment pipeline"}
        if a["kind"] == "hosted":
            v = deploy_hosted(p, project, a, latest, served, metadata)
        else:
            v = project.agents.create_version(
                agent_name=a["name"], description=a["description"],
                definition=PromptAgentDefinition(model=a["model"], instructions=a["instructions"],
                                                 tools=mcp_tools(p, a, registry) or None) if not a["toolboxes"] else
                # toolbox skills: the Copilot harness and the resolved skill versions (raw mapping: preview fields)
                PromptAgentDefinition({"kind": "prompt", "model": a["model"], "instructions": a["instructions"],
                                       "tools": mcp_tools(p, a, registry) or [], "harness": {"type": a["harness"]},
                                       "skills": a["skills"]}), metadata=metadata)
        summary(f"**{a['name']}**: deployed Foundry agent version {v.version} (not live until it passes evaluation)")
        state[a["name"]] = {"version": str(v.version), "new": True}
    save_state(name, "versions", state)
    toolbox_access(p, project)


FOUNDRY_USER = "53ca6127-db72-4b80-b1b0-d745d6d5456d"   # built-in role Foundry User (formerly Azure AI User)


def toolbox_access(p, project):
    """An agent that uses toolboxes calls the toolbox endpoint with its own Entra agent identity, which needs Foundry
    User on the Foundry project. Role assignments are made by an owner, not the pipeline: stop here with the command."""
    scope = (f"/subscriptions/{env('FOUNDRY_SUBSCRIPTION_ID')}/resourceGroups/{env('FOUNDRY_RESOURCE_GROUP')}/providers/"
             f"Microsoft.CognitiveServices/accounts/{env('FOUNDRY_ACCOUNT')}/projects/{foundry_project(p)}")
    missing = []
    for a in [x for x in p["agents"] if x["toolboxes"]]:
        principal = ((project.agents.get(agent_name=a["name"]).as_dict().get("instance_identity") or {})
                     .get("principal_id"))
        if not principal:
            missing.append(f"# {a['name']}: no agent identity yet (Foundry creates it with the agent)")
            continue
        token = cred.get_token("https://management.azure.com/.default").token
        r = requests.get(f"https://management.azure.com{scope}/providers/Microsoft.Authorization/roleAssignments",
                         params={"api-version": "2022-04-01", "$filter": f"assignedTo('{principal}')"},
                         headers={"Authorization": f"Bearer {token}"}, timeout=60)
        roles = [x["properties"]["roleDefinitionId"].rsplit("/", 1)[-1] for x in r.json().get("value", [])] if r.ok else []
        if FOUNDRY_USER in roles:
            print(f"{a['name']}: agent identity {principal} holds Foundry User on the project (toolboxes)")
        else:
            missing.append(f"az role assignment create --assignee-object-id {principal} --assignee-principal-type "
                           f"ServicePrincipal --role \"Foundry User\" --scope {scope}   # {a['name']}")
    if missing:
        summary("**Toolbox access missing.** These agents read their toolboxes with their own identity, which needs "
                "Foundry User on the Foundry project. An owner runs (the pipeline makes no role assignments), then "
                "re-runs this job:\n\n```bash\n" + "\n".join(missing) + "\n```")
        sys.exit("Toolbox access missing for: " + ", ".join(m.rsplit("# ", 1)[-1] for m in missing))


def foundry_request(p, method, path, body=None, content_type="application/json"):
    token = cred.get_token("https://ai.azure.com/.default").token
    r = requests.request(method, f"{p['foundry_project_endpoint']}/{path}", params={"api-version": "v1"}, timeout=60,
                         headers={"Authorization": f"Bearer {token}", "Content-Type": content_type},
                         data=json.dumps(body) if body is not None else None)
    if r.status_code >= 300:
        sys.exit(f"Foundry {method} {path}: {r.status_code} {r.text[:400]}")
    return r.json() if r.text else {}


def pin_endpoint(p, agent, version):
    """Hosted agents: the agent's endpoint serves exactly this version (the default selector is @latest)."""
    foundry_request(p, "PATCH", f"agents/{agent}", {"agent_endpoint": {"version_selector": {"version_selection_rules": [
        {"type": "FixedRatio", "agent_version": str(version), "traffic_percentage": 100}]}}},
        content_type="application/merge-patch+json")
    rules = foundry_request(p, "GET", f"agents/{agent}")["agent_endpoint"]["version_selector"]["version_selection_rules"]
    if [(r["agent_version"], r["traffic_percentage"]) for r in rules] != [(str(version), 100)]:
        sys.exit(f"{agent}: endpoint version selector is {rules}, expected 100% to version {version}")


def agent_image(p, a):
    """The hosted agent's image in the environment's container registry (GitHub variable ACR_NAME), built from its
    source_dir and Dockerfile with ACR's cloud build (no Docker on the runner) unless that tag already exists. The tag
    is the content hash of the source, so identical code is never rebuilt and every version names its exact image."""
    import subprocess
    acr = env("ACR_NAME")
    repo = f"{p['folder']}/{a['name']}"
    image = f"{acr}.azurecr.io/{repo}:{a['image_tag']}"
    exists = subprocess.run(["az", "acr", "repository", "show", "-n", acr, "--image", f"{repo}:{a['image_tag']}", "-o", "none"],
                            capture_output=True, text=True).returncode == 0
    if exists:
        print(f"{a['name']}: image {image} already built")
        return image
    c = a["container"]
    print(f"{a['name']}: building {image} in {acr} (ACR cloud build)")
    r = subprocess.run(["az", "acr", "build", "-r", acr, "-t", f"{repo}:{a['image_tag']}",
                        "-f", os.path.join(a["source_path"], c.get("dockerfile", "Dockerfile")), a["source_path"]])
    if r.returncode:
        sys.exit(f"{a['name']}: image build failed in {acr} (see the build log above)")
    return image


def deploy_hosted(p, project, a, latest, served, metadata):
    """Create a hosted agent version without making it live (container: from its image; code: from the zip, built by
    Foundry), and wait until Foundry has it running."""
    import io
    from azure.ai.projects.models import (CodeConfiguration, ContainerConfiguration, HostedAgentDefinition,
                                          ProtocolVersionRecord)
    # Keep serving what is live: the gateway's version, else the newest version that built (never a failed one).
    active = [x for x in project.agents.list_versions(a["name"]) if (x.get("status") or "") == "active"] if latest else []
    keep_live = served or (str(max(active, key=lambda x: int(x.version)).version) if active else None)
    if keep_live:   # the upload would otherwise go live at once (selector @latest)
        pin_endpoint(p, a["name"], keep_live)
    common = dict(cpu=str(a["cpu"]), memory=str(a["memory"]), environment_variables=hosted_environment(a, p),
                  protocol_versions=[ProtocolVersionRecord(protocol=x["protocol"], version=str(x["version"]))
                                     for x in a["protocols"]])
    if a["hosted_mode"] == "container":
        image = agent_image(p, a)
        metadata = {**metadata, "image": image}
        v = project.agents.create_version(
            agent_name=a["name"], description=a["description"], metadata=metadata,
            definition=HostedAgentDefinition(**common, container_configuration=ContainerConfiguration(image=image)))
        what = f"image {image}"
    else:
        code = a["code"]
        stream = io.BytesIO(a["code_zip"])
        stream.name = f"{a['name']}.zip"
        v = project.agents.create_version_from_code(
            agent_name=a["name"], description=a["description"], metadata=metadata, code=stream,
            code_zip_sha256=a["code_sha256"],
            definition=HostedAgentDefinition(**common, code_configuration=CodeConfiguration(
                runtime=code["runtime"], entry_point=[str(x) for x in code["entry_point"]],
                dependency_resolution=code.get("dependency_resolution", "remote_build"))))
        what = f"code uploaded ({len(a['code_zip']):,} bytes)"
    pin_endpoint(p, a["name"], keep_live or v.version)   # first version: nothing else to serve
    print(f"{a['name']} v{v.version}: {what}, waiting for Foundry to start it")
    end = time.time() + 1200
    while time.time() < end:
        status = foundry_request(p, "GET", f"agents/{a['name']}/versions/{v.version}").get("status")
        if status == "active":
            break
        if status in ("failed", "deleted"):
            sys.exit(f"{a['name']} v{v.version}: {status} in Foundry; see the agent's logs in the Foundry portal "
                     "(container: the project's identity needs AcrPull on the registry)")
        time.sleep(20)
    else:
        sys.exit(f"{a['name']} v{v.version}: not active after 20 minutes")
    print(f"{a['name']} v{v.version}: active (endpoint still serves version {keep_live or v.version})")
    return v


def save_state(project, kind, data):
    os.makedirs(STATE, exist_ok=True)
    json.dump(data, open(os.path.join(STATE, f"{project}-{kind}.json"), "w"), indent=2)


def load_state(project, kind):
    path = os.path.join(STATE, f"{project}-{kind}.json")
    return json.load(open(path)) if os.path.exists(path) else None


# ----------------------------------------------------------------------------- Foundry evaluation gate
def gate_criteria(a):
    ev = a["evals"]
    criteria = []
    for e in ev["evaluators"]:
        if e in ("intent_resolution", "task_adherence"):   # judge the whole run against the agent's instructions
            mapping = {"query": "{{item.instructed_query}}", "response": "{{sample.output_items}}"}
        elif e == "groundedness":                          # answer must be supported by the instructions
            mapping = {"query": "{{item.query}}", "response": "{{sample.output_text}}", "context": "{{item.context}}"}
        else:
            mapping = {"query": "{{item.query}}", "response": "{{sample.output_text}}"}
        criteria.append({
            "type": "azure_ai_evaluator", "name": e, "evaluator_name": f"builtin.{e}",
            "initialization_parameters": {"deployment_name": ev["judge_model"]}, "data_mapping": mapping})
    return criteria


ITEM_SCHEMA = {"type": "object", "required": ["query"], "properties": {
    "query": {"type": "string"}, "context": {"type": "string"},
    "instructed_query": {"type": "array", "items": {"type": "object"}}}}


def gate_evaluation(oai, a):
    """One Foundry evaluation per agent and evaluator set, so runs of every version can be compared in the portal."""
    criteria = gate_criteria(a)
    key = hashlib.sha256(json.dumps([criteria, ITEM_SCHEMA], sort_keys=True).encode()).hexdigest()[:12]
    for e in oai.evals.list(limit=100):
        if (e.metadata or {}).get("agent") == a["name"] and (e.metadata or {}).get("gate_key") == key:
            return e
    return oai.evals.create(
        name=f"{a['name']} release gate", metadata={"agent": a["name"], "gate_key": key, "pipeline": "agent-deployment"},
        data_source_config={"type": "custom", "include_sample_schema": True, "item_schema": ITEM_SCHEMA},
        testing_criteria=criteria)


def gate_inputs(a):
    """What a gate run's scores depend on besides the evaluation definition (evaluators and judge, gate_evaluation):
    the golden set and the instructions given to the judge. Stored on every run, so a later run can tell whether an
    earlier result is still comparable."""
    sha = lambda x: hashlib.sha256(json.dumps(x, sort_keys=True).encode()).hexdigest()[:12]
    return {"dataset_sha": sha(a["evals"]["dataset"]), "instructions_sha": sha(a["instructions"])}


def scores_of(r, ev):
    """Pass counts per evaluator of a finished run, and whether each reached min_pass_rate."""
    scores, ok = {}, r.status == "completed"
    for pc in (getattr(r, "per_testing_criteria_results", None) or []):
        total = pc.passed + pc.failed
        rate = pc.passed / total if total else 0.0
        scores[pc.testing_criteria] = {"passed": pc.passed, "total": total, "rate": round(rate, 2)}
        ok = ok and rate >= float(ev["min_pass_rate"])
    return scores, ok


# The serving version's earlier result is reused for the comparison for at most this many days (0: always re-run).
REUSE_DAYS = float(os.environ.get("EVAL_REUSE_MAX_DAYS", "30"))


def reusable_serving_result(oai, a, served):
    """The comparison (P5) without a second run when nothing it depends on changed: the serving version's last
    completed run of this same evaluation (same evaluators and judge), if it used the same golden set and instructions
    and is at most REUSE_DAYS old. Returns (result, "") or (None, why it is re-run)."""
    if REUSE_DAYS <= 0:
        return None, "reuse switched off (EVAL_REUSE_MAX_DAYS=0)"
    definition = gate_evaluation(oai, a)
    want = gate_inputs(a)
    for r in oai.evals.runs.list(eval_id=definition.id, order="desc", limit=50).data:
        md = r.metadata or {}
        if md.get("agent_version") != str(served) or r.status != "completed":
            continue
        if any(md.get(k) != v for k, v in want.items()):
            return None, "its last result used another golden set or other instructions"
        age = (time.time() - (r.created_at or 0)) / 86400
        if age > REUSE_DAYS:
            return None, f"its last result is {age:.0f} days old (limit {REUSE_DAYS:.0f})"
        scores, _ = scores_of(r, a["evals"])
        if set(scores) != set(a["evals"]["evaluators"]):
            return None, "its last result has no score for every evaluator"
        date = datetime.datetime.fromtimestamp(r.created_at, datetime.timezone.utc).strftime("%Y-%m-%d")
        return {"scores": scores, "report": getattr(r, "report_url", None), "date": date}, ""
    return None, "no earlier result of it in this evaluation"


def run_gate(oai, a, version, label=""):
    """Evaluate one agent version; returns (passed, scores, report_url). label marks a comparison run in the summary."""
    ev = a["evals"]
    definition = gate_evaluation(oai, a)
    run = oai.evals.runs.create(
        eval_id=definition.id, name=f"{a['name']} v{version}",
        metadata={"agent_version": str(version), **gate_inputs(a),
                  "git_commit": os.environ.get("GITHUB_SHA", "local")[:40], "pipeline": "agent-deployment"},
        data_source={"type": "azure_ai_target_completions",
                     "source": {"type": "file_content", "content": [{"item": {
                         "query": d["query"], "context": a["instructions"],
                         "instructed_query": [{"role": "system", "content": [{"type": "text", "text": a["instructions"]}]},
                                              {"role": "user", "content": [{"type": "text", "text": d["query"]}]}]}}
                         for d in ev["dataset"]]},
                     "input_messages": {"type": "template", "template": [{
                         "type": "message", "role": "user",
                         "content": {"type": "input_text", "text": "{{item.query}}"}}]},
                     "target": {"type": "azure_ai_agent", "name": a["name"], "version": str(version)}})
    print(f"{a['name']} v{version}: evaluation running ({len(ev['dataset'])} queries) in {definition.id}")
    end = time.time() + 1800
    while time.time() < end:
        r = oai.evals.runs.retrieve(run_id=run.id, eval_id=definition.id)
        if r.status in ("completed", "failed", "canceled"):
            break
        time.sleep(15)
    scores, ok = scores_of(r, ev)
    if set(scores) != set(ev["evaluators"]):
        ok = False   # an evaluator produced no result
    need = -(-len(ev["dataset"]) * float(ev.get("min_coverage", 1.0)) // 1)   # evals.yaml min_coverage, default 1.0
    unscored = {k: len(ev["dataset"]) - s["total"] for k, s in scores.items() if s["total"] < need}
    if unscored:
        ok = False   # an item with an evaluator error is neither passed nor failed: the rate would hide it
        print(f"{a['name']} v{version}: not every query was scored: {unscored}")
    report = getattr(r, "report_url", None)
    line = ", ".join(f"{k} {s['passed']}/{s['total']}" for k, s in scores.items()) or f"status {r.status}"
    summary(f"**{a['name']} v{version}**{label} evaluation {'PASSED' if ok else 'FAILED'} "
            f"(min pass rate {ev['min_pass_rate']:.0%}): {line}" + (f" · [report]({report})" if report else ""))
    return ok, scores, report


def model_of(a):
    """The gateway model name an agent uses (agent.yaml model: <connection>/<model>)."""
    return (a.get("model") or "").split("/", 1)[-1]


def model_status(project, model):
    """The project's status for a model on the gateway (named value model-status-<project>-<model>, written by
    onboarding from project.yaml): available or evaluating. Projects onboarded before statuses existed: available."""
    r = arm("POST", f"namedValues/model-status-{project}-{model.replace('.', '-')}/listValue", ok=(200, 404))
    return r.json()["value"] if r.status_code == 200 else "available"


def model_api(model):
    """The model's gateway API from the registry (named value model-meta-<model>, written by the model platform
    deployment): "openai" for chat models, "embeddings" for embedding models. Unknown models: "openai" (onboarding
    refuses models that aren't registered)."""
    r = arm("GET", f"namedValues/model-meta-{model.replace('.', '-')}", ok=(200, 404))
    if r.status_code != 200:
        return "openai"
    try:
        return json.loads(r.json()["properties"].get("value") or "{}").get("api", "openai")
    except ValueError:
        return "openai"


def refuse_embedding_models(p):
    """An embedding model returns vectors, not answers: it can't be an agent's model or an evaluation judge. Projects
    use embedding models from their own code (an index build, a vectorizer) on the model API's /embeddings."""
    used = {}
    for a in p["agents"]:
        used.setdefault(model_of(a), []).append(f"agent {a['name']}")
        judge = ((a.get("evals") or {}).get("judge_model") or "").split("/")[-1]
        if judge:
            used.setdefault(judge, []).append(f"judge of {a['name']}")
    wrong = [f"{m} ({', '.join(who)})" for m, who in sorted(used.items()) if m and model_api(m) == "embeddings"]
    if wrong:
        sys.exit("Embedding models can't be an agent's model or a judge: " + "; ".join(wrong)
                 + ". Call them from your own code on the project's model API (/embeddings).")


def compare(ev, new, current):
    """P5: the new version must not be clearly worse than the version the gateway serves, on the same queries and judge:
    per evaluator, new pass rate >= current pass rate - margin (evals.yaml margin, default 0.10)."""
    margin = float(ev.get("margin", 0.10))
    rows, ok = [], True
    for e in ev["evaluators"]:
        n, c = new.get(e), current.get(e)
        if n is None or c is None:
            rows.append(f"| {e} | {c and c['rate']} | {n and n['rate']} | no result |")
            ok = False
            continue
        good = n["rate"] >= c["rate"] - margin
        ok = ok and good
        rows.append(f"| {e} | {c['passed']}/{c['total']} ({c['rate']:.0%}) | {n['passed']}/{n['total']} ({n['rate']:.0%}) "
                    f"| {'ok' if good else 'FAIL'} (≥ {c['rate'] - margin:.0%}) |")
    return ok, rows, margin


def evaluate(name):
    """Evaluate every new agent version (floor, coverage) and compare it with the version the gateway serves (P5).
    Doesn't stop at a failed agent (P2): register pins each agent on its own result. Writes needs_approval to the step
    output: true when a passing version would move an agent onto a model this project is still evaluating (P4)."""
    from azure.ai.projects import AIProjectClient
    p = load_project(name)
    versions = load_state(name, "versions") or sys.exit("Run deploy first: no versions recorded for this run")
    oai = AIProjectClient(endpoint=p["foundry_project_endpoint"], credential=cred).get_openai_client()
    results, needs_approval = {}, False
    for a in p["agents"]:
        v = versions[a["name"]]
        if not v["new"]:
            print(f"{a['name']}: version {v['version']} already approved, evaluation not needed")
            continue
        if (a["evals"] or {}).get("schema") == 2:   # the evaluation section's step (scripts/eval_pipeline.py gate)
            print(f"{a['name']}: target eval schema, evaluated by the evaluation section")
            continue
        status = model_status(name, model_of(a))
        ok, scores, report = run_gate(oai, a, v["version"])
        served = served_version(a["name"])
        cmp = None
        if served and served != v["version"]:
            reused, why = reusable_serving_result(oai, a, served)
            if reused:
                current, current_report = reused["scores"], reused["report"]
                source = (f"v{served}'s result from {reused['date']}, reused: golden set, instructions, evaluators "
                          "and judge unchanged")
            else:
                _, current, current_report = run_gate(oai, a, served, label=" (serving, for comparison)")
                source = f"v{served} evaluated again now: {why}"
            better, rows, margin = compare(a["evals"], scores, current)
            summary(f"**{a['name']}**: v{v['version']} against the serving v{served} (same queries and judge, margin "
                    f"{margin:.0%}): {'no regression' if better else 'REGRESSION'}. Serving version: {source}\n\n"
                    "| Evaluator | Serving | New | No regression |\n|---|---|---|---|\n" + "\n".join(rows))
            cmp = {"serving_version": served, "serving_scores": current, "serving_report": current_report,
                   "no_regression": better, "margin": margin, "rows": rows, "serving_source": source}
            ok = ok and better
        results[a["name"]] = {"version": v["version"], "passed": ok, "scores": scores, "report": report,
                              "model": model_of(a), "model_status": status, "comparison": cmp}
        needs_approval = needs_approval or (ok and status == "evaluating")
    save_state(name, "evals", results)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
            fh.write(f"needs_approval={'true' if needs_approval else 'false'}\n")
    if needs_approval:
        approval_evidence(name, p, results)
    failed = [n for n, r in results.items() if not r["passed"]]
    if failed:
        print(f"Evaluation failed for: {', '.join(failed)}. They keep their current version; register pins the others.")


def approval_evidence(name, p, results):
    """Before the approval wait: what the reviewer approves, per agent that would move onto an evaluating model:
    scores of the new and the serving version, the comparison, the judge and the Foundry reports. Written to the
    run summary, to .pipeline/approval.md (printed by the approve job) and as a comment on the project's open
    model-evaluation issue."""
    run = (f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{os.environ.get('GITHUB_REPOSITORY', '')}"
           f"/actions/runs/{os.environ.get('GITHUB_RUN_ID', '')}")
    parts = [f"### Approval needed: agents of {name} moving onto a model the project is evaluating",
             f"Run: {run}"]
    for agent, r in results.items():
        if not (r["passed"] and r["model_status"] == "evaluating"):
            continue
        a = next(x for x in p["agents"] if x["name"] == agent)
        c = r.get("comparison") or {}
        links = " · ".join(x for x in (f"[v{r['version']} report]({r['report']})" if r.get("report") else "",
                                       f"[v{c['serving_version']} report]({c['serving_report']})" if c.get("serving_report") else "") if x)
        ev = a["evals"] or {}
        data = (f"{len(ev['dataset'])} queries" if ev.get("dataset")
                else "golden dataset " + ", ".join(f"{d['name']} v{d['version']}" for d in ev.get("datasets") or []))
        parts.append(f"**{agent}**: v{r['version']} on `{r.get('model') or model_of(a)}` (evaluating) against the serving "
                     f"v{c.get('serving_version', 'none')} · judge `{ev.get('judge_model')}` · "
                     f"{data} · margin {c.get('margin', ev.get('gate', {}).get('max_regression', 0)):.0%} · {links}")
        if c.get("rows"):
            if c.get("serving_source"):
                parts.append(f"Serving version: {c['serving_source']}.")
            parts.append("| Evaluator | Serving | New | No regression |\n|---|---|---|---|\n" + "\n".join(c["rows"]))
        else:
            # schema 2: the evaluation section compared with the previous run (max_regression); its tables are in the
            # run summary. Scores: a pass rate per evaluator (schema 2) or passed/total (schema 1).
            parts.append("Scores: " + ", ".join(
                f"{k} {v:.0%}" if isinstance(v, (int, float)) else f"{k} {v['passed']}/{v['total']}"
                for k, v in (r.get("scores") or {}).items()))
    parts.append("Approve in the run (Review deployments → the release environment) to pin these versions; reject to "
                 "keep the serving versions.")
    text = "\n\n".join(parts)
    summary(text)
    os.makedirs(STATE, exist_ok=True)
    with open(os.path.join(STATE, "approval.md"), "w", encoding="utf-8") as fh:
        fh.write(text + "\n")
    issue_comment(name, results, text, raw=True)


# ----------------------------------------------------------------------------- APIM (ARM REST)
def arm_base():
    sub = os.environ.get("APIM_SUBSCRIPTION_ID") or env("AZURE_SUBSCRIPTION_ID")
    return (f"https://management.azure.com/subscriptions/{sub}/resourceGroups/"
            f"{env('APIM_RESOURCE_GROUP')}/providers/Microsoft.ApiManagement/service/{env('APIM_NAME')}")


def arm(method, path, body=None, ok=(200, 201, 202, 204), params=None):
    token = cred.get_token("https://management.azure.com/.default").token
    headers = {"Authorization": f"Bearer {token}"}
    if method in ("PUT", "PATCH"):
        headers.update({"Content-Type": "application/json", "If-Match": "*"})
    elif method == "DELETE":
        headers["If-Match"] = "*"
    r = requests.request(method, f"{arm_base()}/{path}", params={"api-version": ARM_API, **(params or {})},
                         headers=headers, json=body, timeout=120)
    if r.status_code not in ok:
        sys.exit(f"{method} {path} failed: {r.status_code} {r.text[:500]}")
    return r


def wait_for(path, check=lambda b: True, timeout=600):
    end = time.time() + timeout
    while time.time() < end:
        r = arm("GET", path, ok=(200, 404))
        if r.status_code == 200 and check(r.json()):
            return r.json()
        time.sleep(5)
    sys.exit(f"Timed out waiting for {path}")


def served_version(agent):
    """The agent version the gateway serves (named value agent-version-<agent>), or None before the first release."""
    r = arm("POST", f"namedValues/agent-version-{agent}/listValue", ok=(200, 404))
    return r.json()["value"] if r.status_code == 200 else None


def put_named_value(name, value, only_if_missing=False):
    path = f"namedValues/{name}"
    if only_if_missing and arm("GET", path, ok=(200, 404)).status_code == 200:
        print(f"  named value {name}: exists, left unchanged")
        return
    arm("PUT", path, {"properties": {"displayName": name, "value": value, "secret": False}})
    wait_for(path, lambda b: b["properties"].get("provisioningState", "Succeeded") == "Succeeded")
    print(f"  named value {name} = {value}")


METHODS = ("GET", "POST", "DELETE")


def agent_paths(a):
    """The Foundry-identical paths a caller uses after {gateway}/<project path>/<agent>/ (see fragment agent-route)."""
    if a["kind"] == "hosted":
        paths = ["POST endpoint/protocols/openai/responses?api-version=v1",
                 "POST endpoint/protocols/openai/conversations?api-version=v1 (then pass `conversation` to responses)",
                 "POST|GET endpoint/sessions?api-version=v1 (sessions; also GET|DELETE endpoint/sessions/{id}, POST endpoint/sessions/{id}:stop)"]
        if any(x.get("protocol") == "invocations" for x in a.get("protocols") or []):
            paths.append("POST endpoint/protocols/invocations?api-version=v1&agent_session_id={id} (the agent's own body format)")
        return paths
    return ["POST openai/v1/responses", "POST openai/v1/conversations (then pass `conversation` to responses)"]


def agent_operation_doc(p, a):
    g, base = a["gateway"], f"https://{env('APIM_NAME')}.azure-api.net/{p['gateway']['path']}/{a['name']}"
    def line(x):
        method, rest = x.split(" ", 1)
        path, _, note = rest.partition(" (")
        return f"- `{method} {base}/{path}`" + (f" ({note}" if note else "")
    usage = "\n".join(line(x) for x in agent_paths(a))
    tools = ("\n\n**Tools:** " + ", ".join(f"`{x['tool']}`" if "tool" in x else f"`{x['model']}` (classic ML model)" for x in a["tools"])) if a.get("tools") else ""
    project, app = p["folder"], env("AGENTS_APP_ID")
    role = f"the role `agent.{project}.{a['name']}` (or `agent.{project}.all`) on the AI gateway's agent app"
    who = {
        "gateway": f"a Microsoft Entra token for the AI gateway's agent app (`Authorization: Bearer`; scope `{app}/.default`) "
                f"instead of one for Foundry. Your identity needs {role}; ask the agent's owner.",
        "foundry": "your Microsoft Entra token for Foundry (`Authorization: Bearer`; scope `https://ai.azure.com/.default`), "
                   "as for Foundry. Foundry checks your role on the project (e.g. Foundry Agent Consumer); ask the "
                   "agent's owner.",
        "gateway+foundry": f"either of your Microsoft Entra tokens (`Authorization: Bearer`): one for the AI gateway's "
                           f"agent app (scope `{app}/.default`; you need {role}), or one for Foundry (scope "
                           f"`https://ai.azure.com/.default`; Foundry checks your role on the project, e.g. Foundry "
                           f"Agent Consumer, and the agent runs as you).",
    }[a["access_mode"]]
    return (a["docs"] + f"\n\n**Call it exactly as you would call Foundry**, with this base URL in place of the agent's "
            f"Foundry address and {who} No subscription key."
            f"\n\n{usage}\n\nBody, query string, `traceparent` and session/conversation IDs pass through; responses "
            f"are Foundry's. The gateway serves the evaluated version only. **Limits per caller:** "
            f"{g['rate_limit_per_minute']} calls a minute, {g['quota_per_day']:,} a day." + tools + pii_doc(a))


def template(name, **values):
    text = read(os.path.join(ROOT, "templates"), name)
    for key, value in values.items():
        text = text.replace(f"__{key}__", str(value))
    left = sorted(set(re.findall(r"__[A-Z][A-Z_]*__", text)))
    if left:
        sys.exit(f"templates/{name}: placeholders not filled: {', '.join(left)}")
    return text


def require_fragments(*templates):
    """The policy fragments the templates include must already be on this APIM. They are shared across every agent
    and deployed by the ai-gateway repository's gateway-policy-deployment pipeline, never by this pipeline."""
    ids = sorted({i for t in templates for i in re.findall(r'fragment-id="([^"]+)"', read(os.path.join(ROOT, "templates"), t))})
    missing = [i for i in ids if arm("GET", f"policyFragments/{i}", ok=(200, 404)).status_code == 404]
    if missing:
        sys.exit(f"Shared policy fragment(s) missing on APIM {env('APIM_NAME')}: {', '.join(missing)}. Run the "
                 "ai-gateway repository's gateway-policy-deployment workflow for this environment first.")


def ensure_product(product):
    if arm("GET", f"products/{product}", ok=(200, 404)).status_code == 404:
        arm("PUT", f"products/{product}", {"properties": {
            "displayName": product, "description": "Agent APIs", "subscriptionRequired": True,
            "approvalRequired": False, "state": "published"}})
        print(f"  product {product}: created")
    arm("PUT", f"products/{product}/groups/developers")   # signed-in developers can see the APIs and docs
    if os.environ.get("PORTAL_ANONYMOUS", "").lower() == "true":
        arm("PUT", f"products/{product}/groups/guests")   # portal without sign-in: anonymous visitors too


def publish_portal(note):
    for attempt in range(1, 11):   # concurrent publishes (other pipelines) get 429: retry
        rev = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d%H%M%S")
        r = arm("PUT", f"portalRevisions/{rev}", {"properties": {"description": note[:100], "isCurrent": True}},
                ok=(200, 201, 202, 412, 429))
        if r.status_code != 429:
            break
        wait = int(r.headers.get("Retry-After", 30)) + 5 * attempt
        print(f"  another portal publish is in progress (429); retrying in {wait}s ({attempt}/10)")
        time.sleep(wait)
    if r.status_code == 429:
        summary("WARNING: Developer Portal publish still busy after 10 attempts; the API and its docs are registered "
                "and appear with the next publish.")
        return
    if r.status_code == 412:   # portal never opened in admin mode: Azure requires that once per APIM instance
        summary("WARNING: the Developer Portal is not provisioned yet. Open it once from the Azure portal "
                "(APIM > Developer portal) and re-run; the API and its docs are already registered.")
        return
    # Polls are throttled too when several pipelines publish at once: a 429 or an empty reply is just retried.
    # Docs never fail a deployment: the API and its docs are registered before this point.
    status, end = None, time.time() + 900
    while time.time() < end and status not in ("completed", "failed"):
        time.sleep(10)
        r = arm("GET", f"portalRevisions/{rev}", ok=(200, 429, 500, 502, 503))
        try:
            status = r.json()["properties"].get("status") if r.status_code == 200 else None
        except ValueError:
            status = None
    if status != "completed":
        summary(f"WARNING: Developer Portal revision {rev} did not complete ({status or 'timed out'}); the API and its "
                "docs are registered and appear with the next publish.")
        return
    print(f"  developer portal published (revision {rev})")


# ----------------------------------------------------------------------------- agent roles (Entra: the gateway's agent app)
GRAPH = "https://graph.microsoft.com/v1.0"


def graph(method, path, body=None, ok=(200, 201, 204)):
    token = cred.get_token("https://graph.microsoft.com/.default").token
    r = requests.request(method, f"{GRAPH}/{path}", json=body, timeout=60,
                         headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    if r.status_code not in ok:
        hint = (" Run this as an owner of the agent app (az login as that person)." if r.status_code in (401, 403, 404) else "")
        sys.exit(f"Microsoft Graph {method} {path}: {r.status_code} {r.text[:400]}{hint}")
    return r.json() if r.text else {}


ROLE_MARKER = "[agent pipeline]"   # ends the description of every role this pipeline manages


def repository_agent_roles():
    """Every role this repository's projects need: agent.<project>.all, and agent.<project>.<agent> for each agent
    whose access lists gateway (folder names); for projects that own tools, tool.<project>.all and
    tool.<project>.<tool> (held by the agents' identities that may call the tool, and by the project's tool-smoke
    agent)."""
    roles = {}
    for proj in sorted(glob.glob(os.path.join(PROJECTS, "*", "project.yaml"))):
        project = os.path.basename(os.path.dirname(proj))
        tools = sorted(glob.glob(os.path.join(PROJECTS, project, "tools", "*", "tool.yaml")))
        if tools:
            roles[f"tool.{project}.all"] = (f"Call every tool of {project}",
                                            f"Call every tool of project {project} through the AI gateway (agent identities).")
        for tl in tools:
            tool = os.path.basename(os.path.dirname(tl))
            roles[f"tool.{project}.{tool}"] = (f"Call tool {tool} ({project})"[:100],
                                               f"Call tool {tool} of project {project} through the AI gateway (agent identities).")
        roles[f"agent.{project}.all"] = (f"Call every agent of {project}",
                                         f"Call every agent of project {project} through the AI gateway.")
        for ag in sorted(glob.glob(os.path.join(PROJECTS, project, "agents", "*", "agent.yaml"))):
            agent = os.path.basename(os.path.dirname(ag))
            if "gateway" not in ((yaml.safe_load(open(ag)) or {}).get("access") or ["gateway"]):
                continue   # called with the caller's Foundry role only: no app role
            roles[f"agent.{project}.{agent}"] = (f"Call agent {agent} ({project})"[:100],
                                                 f"Call agent {agent} of project {project} through the AI gateway.")
    return roles


def sync_agent_roles(projects):
    """`roles`: create on the gateway's agent app (AGENTS_APP_ID) every role this repository's projects need (IDs
    derived from the value), and remove the roles of the given projects' agents that no longer exist or no longer list
    gateway (Entra removes a role only once it is disabled). Roles of other repositories' projects are never touched.
    Run by an owner of the agent app (Azure CLI sign-in); who holds a role is not managed here."""
    app_id = env("AGENTS_APP_ID")
    wanted = repository_agent_roles()
    app = graph("GET", f"applications(appId='{app_id}')?$select=id,appRoles")
    roles = app.get("appRoles") or []
    have = {r["value"] for r in roles}
    add = [{"id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{app_id}/{v}")), "value": v, "isEnabled": True,
            "allowedMemberTypes": ["User", "Application"], "displayName": dn, "description": f"{d} {ROLE_MARKER}"}
           for v, (dn, d) in wanted.items() if v not in have]
    stale = [r for r in roles if any(r["value"].startswith((f"agent.{n}.", f"tool.{n}.")) for n in projects) and r["value"] not in wanted
             and (r.get("description") or "").endswith(ROLE_MARKER)]
    if any(r["isEnabled"] for r in stale):
        graph("PATCH", f"applications/{app['id']}", {"appRoles": [dict(r, isEnabled=False) if r in stale else r for r in roles]})
    if add or stale:
        graph("PATCH", f"applications/{app['id']}", {"appRoles": [r for r in roles if r not in stale] + add})
    for r in add:
        print(f"  role {r['value']}: created")
    for r in stale:
        print(f"  role {r['value']}: removed (agent or tool no longer in the project, or the agent no longer lists gateway)")
    print(f"Agent app {app_id}: {len(wanted)} role(s) for this repository's projects, {len(add)} created, {len(stale)} removed.")


def remind_agent_roles(name):
    """register: the roles callers of this project's agents need. The pipeline can't read or change Entra, so it only
    lists them; an owner of the agent app creates missing ones with `roles`."""
    needed = sorted(v for v in repository_agent_roles() if v.startswith(f"agent.{name}."))
    summary(f"**{name}**: callers need one of the roles {', '.join(f'`{v}`' for v in needed)} on the agent app "
            f"(`{env('AGENTS_APP_ID')}`). New agent? An owner of the agent app creates its role: "
            f"`python3 scripts/agent_pipeline.py roles {name}` (README: Access to agents).")
    p = load_project(name)
    uses = [(a["name"], "tool." + tool_key(name, x["tool"]).replace("/", ".")) for a in p["agents"] for x in a.get("tools") or [] if "tool" in x]
    if uses:
        summary(f"**{name}**: tool calls are authorized per agent. Each agent's own identity "
                f"(`{env('FOUNDRY_ACCOUNT')}-{foundry_project(p)}-<agent>-AgentIdentity` in Entra) needs the tool's "
                f"role, granted by the tool's owner (README: Tools): "
                + ", ".join(f"{a} → `{t}`" for a, t in uses) + ".")


def release_plan(name):
    """Before register: per agent, the version the gateway serves now, the version register would switch it to and that
    version's evaluation scores, in the job summary (what the approver looks at). approval=true when register would
    switch at least one agent to a new version; otherwise nothing changes for callers and no approval is asked."""
    p = load_project(name)
    versions = load_state(name, "versions") or sys.exit("Run deploy first: no versions recorded for this run")
    evals = load_state(name, "evals") or {}
    rows, switch = [], []
    for a in p["agents"]:
        v, served = versions[a["name"]], served_version(a["name"])
        if not v["new"]:
            rows.append(f"| {a['name']} | v{served or '–'} | no change | | |")
            continue
        e = evals.get(a["name"]) or {}
        scores = ", ".join(f"{k} {r:.0%}" for k, r in sorted((e.get("scores") or {}).items()))
        report = f"[Foundry report]({e['report']})" if e.get("report") else ""
        rows.append(f"| {a['name']} | v{served or '– (first release)'} | **v{v['version']}** | "
                    f"{'passed' if e.get('passed') else '**not passed**'}: {scores or 'no scores'} | {report} |")
        switch.append(f"{a['name']} v{v['version']}")
    onto_evaluating = {}
    for a in p["agents"]:
        e = evals.get(a["name"]) or {}
        if versions[a["name"]]["new"] and e.get("passed") and model_status(name, model_of(a)) == "evaluating":
            onto_evaluating[a["name"]] = dict(e, model=e.get("model") or model_of(a), model_status="evaluating")
    if onto_evaluating:   # LLMOps adoption: the evidence goes on the project's model-evaluation issue before the wait
        approval_evidence(name, p, onto_evaluating)
    summary(f"### Release on the gateway: project `{name}`\n\n"
            + (f"Waiting for approval to switch the gateway to {', '.join(switch)}. The evaluation tables above have "
               "the detail per evaluator and the failing rows; approve or reject on the run page (Review deployments)."
               if switch else "No new agent version: the gateway keeps serving the same versions, no approval needed.")
            + "\n\n| Agent | Gateway serves | Switch to | Evaluation (pass rate per evaluator) | Report |\n"
            "|---|---|---|---|---|\n" + "\n".join(rows))
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as fh:
            fh.write(f"approval={'true' if switch else 'false'}\n")


def register(name):
    p = load_project(name)
    g = p["gateway"]
    api_id = f"project-{name}"
    print(f"Registering project {name} in APIM {env('APIM_NAME')} as API {api_id}")
    require_fragments("project-policy.xml", "agent-operation-policy.xml")
    versions = load_state(name, "versions") or sys.exit("Run deploy first: no versions recorded for this run")
    evals = load_state(name, "evals") or {}
    approved = os.environ.get("AGENT_APPROVAL") == "approved"   # set by the workflow when the approve job succeeded
    # P2: each agent is pinned, or kept on its current version, on its own result; one failure doesn't stop the rest.
    # P3 (pin lock): a version on a model this project is still evaluating is pinned only if it passed in this run
    # and the release was approved.
    outcome, live = {}, []
    for a in p["agents"]:
        v = versions[a["name"]]
        served = served_version(a["name"])
        if v["new"]:
            r = evals.get(a["name"]) or {}
            status = r.get("model_status") or model_status(name, model_of(a))
            if not r.get("passed"):
                reason = "failed evaluation"
            elif status == "evaluating" and not approved:
                reason = f"pin lock: {r.get('model') or model_of(a)} is evaluating for {name} and the release wasn't approved"
            else:
                reason = None
            if reason:
                outcome[a["name"]] = {"version": v["version"], "pinned": served, "moved": False, "reason": reason}
                print(f"  {a['name']}: v{v['version']} not pinned ({reason}); the gateway keeps v{served or ' none'}")
                if served:
                    live.append(a)
                continue
        if a["kind"] == "hosted":   # the hosted endpoint takes no version in the request: pin it in Foundry
            pin_endpoint(p, a["name"], v["version"])
        put_named_value(f"agent-name-{a['name']}", a["name"])
        put_named_value(f"agent-version-{a['name']}", v["version"])                # the version the gateway serves
        put_named_value(f"ks-agent-{a['name']}", "active", only_if_missing=True)   # never re-enable a suspended agent
        outcome[a["name"]] = {"version": v["version"], "pinned": v["version"], "moved": v["new"] and served != v["version"],
                              "reason": None}
        live.append(a)
    save_state(name, "register", outcome)

    arm("PUT", f"apis/{api_id}", {"properties": {
        "displayName": f"AI project - {p['display_name']}", "description": p["docs"], "path": g["path"],
        "protocols": ["https"], "subscriptionRequired": False, "serviceUrl": p["foundry_project_endpoint"]}})
    wait_for(f"apis/{api_id}")
    # One operation per agent and method, on /<agent>/*: the caller's Foundry path follows (fragment agent-route).
    wanted = {f"{a['name']}-{m.lower()}": (a, m) for a in live for m in METHODS}   # agents with a version to serve
    for op in arm("GET", f"apis/{api_id}/operations").json().get("value", []):
        if op["name"] not in wanted:   # an operation of an agent removed from the project, or of another layout
            arm("DELETE", f"apis/{api_id}/operations/{op['name']}")
            print(f"  operation {op['name']}: removed")
    for op_id, (a, m) in wanted.items():
        arm("PUT", f"apis/{api_id}/operations/{op_id}", {"properties": {
            "displayName": f"{a['display_name']} ({m})", "method": m, "urlTemplate": f"/{a['name']}/*",
            "description": agent_operation_doc(p, a)}})
    print(f"  API {api_id} at /{g['path']}: {len(wanted)} operation(s), {len(live)} agent(s) served")

    # <base /> first in every section (Azure Policy, Deny in the client's subscriptions): the project's limits run in
    # each agent operation policy, after the agent's caller check (templates/agent-operation-policy.xml).
    arm("PUT", f"apis/{api_id}/policies/policy", {"properties": {"format": "rawxml", "value": template("project-policy.xml")}})
    for op_id, (a, m) in wanted.items():
        ag = a["gateway"]
        arm("PUT", f"apis/{api_id}/operations/{op_id}/policies/policy",
            {"properties": {"format": "rawxml", "value": template(
                "agent-operation-policy.xml", PROJECT=name, AGENT=a["name"], KIND=a["kind"], ACCESS=",".join(a["access"]), RATE=ag["rate_limit_per_minute"],
                PROJECT_RATE=g["rate_limit_per_minute"], PROJECT_QUOTA=g["quota_per_day"],
                QUOTA=ag["quota_per_day"], **pii_settings(a))}})
    print("  project and agent policies applied")

    ensure_product(g["product"])
    arm("PUT", f"products/{g['product']}/apis/{api_id}")
    print(f"  added to product {g['product']} (Developer Portal grouping, visible to the Developers group; no key needed)")

    remind_agent_roles(name)
    publish_portal(f"{name} {os.environ.get('GITHUB_SHA', 'local')[:7]}")
    base = f"https://{env('APIM_NAME')}.azure-api.net/{g['path']}"
    summary(f"**{name}**: API `{base}/<agent>/` + the agent's Foundry path · docs "
            f"https://{env('APIM_NAME')}.developer.azure-api.net/api-details#api={api_id}")


def verdict(name):
    """Last step: one table per release, and a comment on the project's open model-evaluation issue (P6). Fails the run
    when an agent was kept on its current version, after the others were pinned and smoke-tested."""
    evals = load_state(name, "evals") or {}
    outcome = load_state(name, "register") or {}
    rows, held = [], []
    for agent, o in outcome.items():
        r = evals.get(agent) or {}
        if o["moved"]:
            result = f"moved to v{o['version']}"
        elif o["reason"]:
            result = f"kept on v{o['pinned'] or ' none'}: {o['reason']}"
            held.append(agent)
        else:
            result = f"v{o['version']} (unchanged)"
        cmp = r.get("comparison") or {}
        vs = f"v{cmp['serving_version']}: {'no regression' if cmp.get('no_regression') else 'regression'}" if cmp else ""
        model = f"{r['model']} ({r['model_status']})" if r.get("model") else "unchanged"
        rows.append(f"| {agent} | {model} | {vs or '-'} | {result} |")
    table = ("| Agent | Model (project status) | Against serving | Result |\n|---|---|---|---|\n" + "\n".join(rows)
             if rows else "No agent changed.")
    summary(f"### Release of {name}\n\n{table}")
    issue_comment(name, evals, table)
    if held:
        sys.exit(f"Kept on their current version: {', '.join(held)} (see the table). The other agents were pinned.")


def issue_comment(name, evals, table, raw=False):
    """Comment on the open issue "Evaluate model <m> for project <name>" for each model an agent was evaluated on.
    raw: post the text as it is (the approval evidence), not as a release table."""
    repo, token = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_TOKEN")
    if not repo or not token:
        return
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    r = requests.get(f"https://api.github.com/repos/{repo}/issues", headers=headers,
                     params={"state": "open", "per_page": 100}, timeout=30)
    if r.status_code != 200:
        print(f"  (issues not read: HTTP {r.status_code})")
        return
    run = f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{repo}/actions/runs/{os.environ.get('GITHUB_RUN_ID', '')}"
    for model in sorted({e.get("model") for e in evals.values() if e.get("model_status") == "evaluating"}):
        for i in r.json():
            if "pull_request" not in i and i["title"] == f"Evaluate model {model} for project {name}":
                requests.post(i["comments_url"], headers=headers, timeout=30,
                              json={"body": table if raw else
                                    f"Agent release [{os.environ.get('GITHUB_SHA', '')[:7]}]({run}):\n\n{table}"})
                print(f"  commented on issue #{i['number']}")


# ----------------------------------------------------------------------------- smoke test through the gateway
def transient_error(r):
    """A response that is HTTP 200 but reports a server-side failure in its body: a hosted agent's own model call
    failed upstream (error.code server_error / internal_error / rate_limit_exceeded). Retried like a 5xx."""
    if r.status_code != 200:
        return ""
    try:
        code = ((r.json() or {}).get("error") or {}).get("code") or ""
    except ValueError:
        return ""
    return code if code in ("server_error", "internal_error", "rate_limit_exceeded") else ""


def smoke(name):
    p = load_project(name)
    g = p["gateway"]
    scope = f"{env('AGENTS_APP_ID')}/.default"   # the pipeline identity holds agents.all on the agent app
    gw = arm("POST", "namedValues/ks-gateway-all/listValue", ok=(200, 404))
    if gw.status_code == 200 and gw.json()["value"].lower() != "active":
        summary(f"**{name}**: global kill switch ks-gateway-all is '{gw.json()['value']}', smoke test skipped")
        return
    failures, ran = [], 0
    for a in p["agents"]:
        if not served_version(a["name"]):
            summary(f"**{a['name']}**: not served yet (no version passed), smoke test skipped")
            continue
        ks = arm("POST", f"namedValues/ks-agent-{a['name']}/listValue").json()["value"]
        if ks.lower() != "active":
            summary(f"**{a['name']}**: kill switch is '{ks}', smoke test skipped")
            continue
        # The Foundry-identical path and the pipeline identity's token for the agent app (fragments agent-caller, agent-route).
        path = ("endpoint/protocols/openai/responses?api-version=v1" if a["kind"] == "hosted"
                else "openai/v1/responses")
        url = f"https://{env('APIM_NAME')}.azure-api.net/{g['path']}/{a['name']}/{path}"
        # The access list decides which token is accepted (fragment agent-caller). The pipeline identity holds agents.all on the
        # agent app and Foundry User on the agent account, so it passes every mode.
        def headers(kind):
            if kind == "none":
                return {}
            scope_ = scope if kind == "gateway" else "https://ai.azure.com/.default"
            return {"Authorization": f"Bearer {cred.get_token(scope_).token}"}
        # The tokens the agent accepts (both kinds take turns across its tests), and one that must be refused.
        kinds = [k for k in ACCESS if k in a["access"]]
        wrong, label = {"gateway": ("foundry", "Foundry token refused"), "foundry": ("gateway", "agent app token refused"),
                        "gateway+foundry": ("none", "no token refused")}[a["access_mode"]]
        wrong = headers(wrong)
        for attempt in range(6):
            r = requests.post(url, json={"input": "ping"}, headers=wrong, timeout=60)
            if r.status_code != 404:   # 404 while a new API reaches the gateway
                break
            time.sleep(15)
        ran += 1
        print(f"  {'PASS' if r.status_code == 401 else 'FAIL'}  HTTP {r.status_code}  {a['name']} ({a['access_mode']}): {label}")
        if r.status_code != 401:
            failures.append(f"{a['name']} ({a['access_mode']}): {label}: got HTTP {r.status_code}, expected 401")
        for i, t in enumerate(a["tests"]):
            kind = kinds[i % len(kinds)]
            # Retried: 401/403/404 while a new role, policy or API reaches the gateway (up to a minute); 5xx when the
            # model service is briefly unavailable upstream. A failure that lasts is still a failure after 6 attempts.
            for attempt in range(6):
                r = requests.post(url, headers=headers(kind), json={"input": t["input"]}, timeout=180)
                if r.status_code not in (401, 403, 404, 500, 502, 503, 504) and not transient_error(r):
                    break
                print(f"  retry {attempt + 1}/5  HTTP {r.status_code}{' (' + transient_error(r) + ')' if transient_error(r) else ''}  "
                      f"{a['name']}: {t['input'][:55]}")
                time.sleep(15)
            text = ""
            if r.status_code == 200:
                for item in r.json().get("output", []):
                    if item.get("type") == "message":
                        text += " ".join(c.get("text", "") for c in item.get("content", []))
            ok = r.status_code == 200 and any(w.lower() in text.lower() for w in t["must_contain_any"])
            ran += 1
            print(f"  {'PASS' if ok else 'FAIL'}  HTTP {r.status_code}  {a['name']} ({kind} token): {t['input'][:55]}")
            if not ok:
                failures.append(f"{a['name']}: {t['input'][:45]}: HTTP {r.status_code}, "
                                f"answer: {text[:200] or r.text[:200]}")
        # PII check (agent.yaml pii, fragment agent-pii): a message with personal data must be caught as configured.
        for text, category in pii_probes(a):
            mode = a["pii"]["mode"]
            for attempt in range(6):   # 503 while a new role on the Language account applies; 5xx upstream
                r = requests.post(url, headers=headers(kinds[0]), json={"input": text}, timeout=180)
                if r.status_code not in (401, 403, 404, 500, 502, 503, 504) and not transient_error(r):
                    break
                time.sleep(15)
            detected, check = r.headers.get("x-pii-detected", ""), r.headers.get("x-pii-check", "")
            found = category in [x.split(":")[0] for x in detected.split(",")]
            if mode == "block":
                try:
                    code = (r.json().get("error") or {}).get("code")
                except ValueError:
                    code = ""
                ok = r.status_code == 400 and code == "pii_detected" and found
            else:
                ok = r.status_code == 200 and found and check in ("ok", "regex-only")
            ran += 1
            print(f"  {'PASS' if ok else 'FAIL'}  HTTP {r.status_code}  {a['name']} PII {mode}: {category} "
                  f"(x-pii-detected: {detected or '-'}, x-pii-check: {check or '-'})")
            if not ok:
                failures.append(f"{a['name']}: PII {mode} probe for {category}: HTTP {r.status_code}, "
                                f"x-pii-detected '{detected}', x-pii-check '{check}': {r.text[:200]}")
    if failures:
        sys.exit("Smoke test failed:\n  " + "\n  ".join(failures))
    summary(f"**{name}**: smoke test passed ({ran} checks through the gateway)")


if __name__ == "__main__":
    cmd, args = sys.argv[1], sys.argv[2:]
    if cmd == "validate":
        validate(args or sorted(os.path.basename(x) for x in glob.glob(os.path.join(PROJECTS, "*")) if os.path.isdir(x)))
    elif cmd == "evaluate-versions":   # evaluate-versions <project> <agent> <version> ... (comparison only)
        from azure.ai.projects import AIProjectClient
        proj = load_project(args[0])
        agent = next(x for x in proj["agents"] if x["name"] == args[1])
        client = AIProjectClient(endpoint=proj["foundry_project_endpoint"], credential=cred).get_openai_client()
        for ver in args[2:]:
            run_gate(client, agent, ver)
    elif cmd == "roles":   # roles [project ...]: by an owner of the agent app
        sync_agent_roles(args or sorted(os.path.basename(os.path.dirname(x)) for x in glob.glob(os.path.join(PROJECTS, "*", "project.yaml"))))
    elif cmd in ("deploy", "evaluate", "release-plan", "register", "smoke", "verdict"):
        {"deploy": deploy, "evaluate": evaluate, "release-plan": release_plan, "register": register,
         "smoke": smoke, "verdict": verdict}[cmd](args[0])
    else:
        sys.exit(__doc__)
