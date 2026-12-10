"""Evaluation section of the agent pipeline, for agents whose evals.yaml has `schema: 2` (the target eval schema).

  eval_pipeline.py gate <project>             after deploy: evaluate each NEW agent version (from deploy's state);
                                              results merged into .pipeline/<project>-evals.json for register, which
                                              switches the gateway only for versions that passed
  eval_pipeline.py report <project> [agent]   evaluate the versions the gateway serves (else the latest); switches nothing
  eval_pipeline.py live <project>             after register: each agent's live evaluation rule <agent>-live (evals.yaml
                                              `live`): Foundry scores a sample of its production answers; an agent
                                              without `live` has its rule switched off

Per agent and version: register the Foundry evaluators the config uses (prompt, rubric, code) when they changed → ONE
Foundry run: the agent answers each golden row once and every builtin / prompt / rubric / code evaluator scores that
answer → the `custom` evaluators run here, on exactly those answers → one gate: pass rate per evaluator against
gate.min_pass_rate, and no drop beyond gate.max_regression against the previous run → GitHub summary, per-row results in
.pipeline/eval-results/, custom scores stored in Foundry as their own run. Agents without `schema: 2` keep the existing
gate (agent_pipeline.py evaluate).

evals.yaml (schema 2) paths: `source` under evaluators/ is the shared library at the repository root, anything else is
relative to the agent's folder; a custom `path` starting with `evaluators.` is the shared library, anything else is a
module under the agent's folder (eval.custom.x.Y = <agent>/eval/custom/x.py). See evaluators/README.md.

Environment: FOUNDRY_ACCOUNT (agent account); APIM_* to find the served version (report);
TELEMETRY_WORKSPACE_ID (optional) for custom evaluators that read the call's telemetry. Sign-in: Azure CLI; Foundry
User on the Foundry project. Needs azure-ai-projects 2.11 (scripts/requirements-eval.txt), in its own environment.
"""
import glob
import hashlib
import importlib
import importlib.util
import json
import os
import sys
import time

import requests
import yaml
from azure.ai.projects import AIProjectClient
from azure.ai.projects.models import EvaluatorCategory, EvaluatorDefinitionType
from azure.identity import AzureCliCredential

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJECTS = os.path.join(ROOT, "projects")
STATE = os.path.join(ROOT, ".pipeline")
PREVIEW = {"Foundry-Features": "Evaluations=V1Preview"}     # prompt-based and code-based evaluators are in preview
FOUNDRY_TYPES = {"builtin", "prompt", "rubric", "code"}
TYPES = FOUNDRY_TYPES | {"custom"}
# Foundry rows are flat: a nested object or list anywhere in a row silently stops {{item.*}} substitution in the
# agent's input (the agent receives the literal "{{item.query}}"). Datasets keep the nested schema; rows sent to
# Foundry carry the nested fields as JSON strings, and code evaluators parse them back.
NESTED = ("ground_truth_alternates", "expected", "tags", "metadata")
ITEM_SCHEMA = {"type": "object", "required": ["id", "query", "ground_truth"],
               "properties": {k: {"type": "string"} for k in ("id", "query", "ground_truth") + NESTED}}

cred = AzureCliCredential(process_timeout=60)


def summary(md):
    print(md)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(md + "\n")


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()[:16]


# ----------------------------------------------------------------------------- project and agents
def load(project):
    folder = os.path.join(PROJECTS, project)
    p = yaml.safe_load(open(os.path.join(folder, "project.yaml"), encoding="utf-8"))
    fp = (p.get("foundry") or {}).get("project", project)
    account = os.environ.get("FOUNDRY_ACCOUNT") or sys.exit("FOUNDRY_ACCOUNT is not set (GitHub environment variable)")
    endpoint = f"https://{account}.services.ai.azure.com/api/projects/{fp}"
    agents = []
    for f in sorted(glob.glob(os.path.join(folder, "agents", "*", "agent.yaml"))):
        base = os.path.dirname(f)
        a = yaml.safe_load(open(f, encoding="utf-8"))
        if not a.get("evals_file"):
            continue
        ev = yaml.safe_load(open(os.path.join(base, a["evals_file"]), encoding="utf-8")) or {}
        if ev.get("schema") == 2:
            agents.append({"name": a["name"], "base": base, "evals": ev, "kind": a.get("kind", "prompt")})
    return endpoint, agents


def resolve(base, rel):
    """Shared library (evaluators/...) at the repository root, anything else relative to the agent's folder."""
    return os.path.join(ROOT, rel) if rel.startswith("evaluators/") else os.path.join(base, rel)


def read(base, rel):
    return open(resolve(base, rel), encoding="utf-8").read()


# ----------------------------------------------------------------------------- evaluators in Foundry
def latest_evaluator(project, name):
    try:
        versions = list(project.evaluators.list_versions(name=name))
    except Exception:
        return None
    return max(versions, key=lambda v: int(v.version)) if versions else None


def register_evaluators(project, a):
    ev_cfg = a["evals"]
    for ev in ev_cfg["evaluators"]:
        kind, ref = ev["type"], ev.get("ref")
        if kind not in ("prompt", "code", "rubric"):
            continue
        latest = latest_evaluator(project, ref)
        current = (latest.as_dict().get("definition") or {}) if latest else {}
        if kind == "prompt":
            text = read(a["base"], ev["source"])
            if current.get("prompt_text") == text:
                continue
            definition = {
                "type": EvaluatorDefinitionType.PROMPT, "prompt_text": text,
                "init_parameters": {"type": "object", "required": ["deployment_name", "threshold"],
                                    "properties": {"deployment_name": {"type": "string"}, "threshold": {"type": "number"}}},
                "data_schema": {"type": "object", "required": ["query", "response"],
                                "properties": {"query": {"type": "string"}, "response": {"type": "string"},
                                               "ground_truth": {"type": "string"}}},
                "metrics": {"custom_prompt": {"type": "ordinal", "desirable_direction": "increase",
                                              "min_value": 1, "max_value": 5}}}
        elif kind == "code":
            text = read(a["base"], ev["source"])
            if current.get("code_text") == text:
                continue
            definition = code_definition(text)
        else:   # rubric: generated once from the brief (authoring); delete the evaluator in Foundry to regenerate
            if not latest:
                summary(f"- evaluator `{ref}`: generating the rubric from `{ev['source']}`")
                project.evaluators.begin_create_generation_job(
                    job={"evaluator_name": ref, "model": ev_cfg["rubric_generation_model"], "display_name": ev["name"],
                         "sources": [{"type": "prompt", "prompt": read(a["base"], ev["source"]),
                                      "description": f"What the platform expects from {a['name']}"}]},
                    headers=PREVIEW).result()
                latest = latest_evaluator(project, ref)
            # exclude_criteria: generated criteria the brief rules out (Foundry always adds general_quality, which
            # re-judges content the rubric cannot check against the ground truth). Removed in a new version.
            drop = set(ev.get("exclude_criteria") or [])
            current = (latest.as_dict().get("definition") or {}) if latest else {}
            dims = current.get("dimensions") or []
            if not drop & {d.get("id") for d in dims}:
                continue
            definition = dict(current, dimensions=[d for d in dims if d.get("id") not in drop])
            v = project.evaluators.create_version(name=ref, headers=PREVIEW, evaluator_version={
                "name": ref, "display_name": ev["name"], "categories": [EvaluatorCategory.QUALITY],
                "description": f"{ev['name']} (from {ev['source']}, without {', '.join(sorted(drop))})",
                "definition": definition})
            summary(f"- evaluator `{ref}`: version {v.version} without {', '.join(sorted(drop & {d.get('id') for d in dims}))}")
            continue
        v = project.evaluators.create_version(name=ref, headers=PREVIEW, evaluator_version={
            "name": ref, "display_name": ev["name"], "categories": [EvaluatorCategory.QUALITY],
            "description": f"{ev['name']} (from {ev['source']})", "definition": definition})
        summary(f"- evaluator `{ref}`: registered version {v.version}")


def code_definition(text):
    return {"type": EvaluatorDefinitionType.CODE, "code_text": text,
            "init_parameters": {"type": "object", "required": ["deployment_name", "pass_threshold"],
                                "properties": {"deployment_name": {"type": "string"}, "pass_threshold": {"type": "number"}}},
            "data_schema": {"type": "object", "required": ["item"], "properties": {"item": {"type": "object"}}},
            "metrics": {"result": {"type": "continuous", "desirable_direction": "increase",
                                   "min_value": 0.0, "max_value": 1.0}}}


def criteria(ev_cfg, live=False):
    """Testing criteria of the Foundry evaluation. live: the evaluators listed in `live`, on production answers
    (item.query / item.response, no golden row, so no ground truth)."""
    judge = ev_cfg["judge_model"]
    code_dep = ev_cfg.get("code_evaluator_deployment", judge)   # code evaluators call no model; run via evals API
    qr = {"query": "{{item.query}}", "response": "{{item.response}}" if live else "{{sample.output_text}}"}
    wanted = set((ev_cfg.get("live") or {}).get("evaluators") or [])
    out = []
    for ev in ev_cfg["evaluators"]:
        kind = ev["type"]
        if kind not in FOUNDRY_TYPES or (live and ev["name"] not in wanted):
            continue
        c = {"type": "azure_ai_evaluator", "name": ev["name"], "evaluator_name": ev["ref"]}
        if kind == "builtin":
            if ev["ref"] not in ("builtin.violence", "builtin.sexual", "builtin.self_harm", "builtin.hate_unfairness"):
                c["initialization_parameters"] = {"deployment_name": judge}
            c["data_mapping"] = qr
        elif kind == "prompt":
            c["initialization_parameters"] = {"deployment_name": judge, "threshold": ev.get("threshold", 3)}
            c["data_mapping"] = qr if live else dict(qr, ground_truth="{{item.ground_truth}}")
        elif kind == "rubric":
            c["initialization_parameters"] = {"deployment_name": judge}
            c["data_mapping"] = qr
        else:
            c["initialization_parameters"] = {"deployment_name": code_dep, "pass_threshold": ev.get("threshold", 1.0)}
        out.append(c)
    return out


# ----------------------------------------------------------------------------- the Foundry run
def rows_of(a):
    rows = []
    for ds in a["evals"]["datasets"]:
        for line in read(a["base"], ds["path"]).splitlines():
            if line.strip():
                rows.append(json.loads(line))
    return rows


def to_foundry(row):
    return {k: (json.dumps(row.get(k), ensure_ascii=False) if k in NESTED else row.get(k))
            for k in ("id", "query", "ground_truth") + NESTED}


def find_or_create_eval(oai, a, name, crit, schema, include_sample):
    key = sha(json.dumps([crit, schema], sort_keys=True))
    for e in oai.evals.list(limit=100):
        md = e.metadata or {}
        if md.get("agent") == a["name"] and md.get("gate_key") == key:
            return e
    cfg = {"type": "custom", "item_schema": schema}
    if include_sample:
        cfg["include_sample_schema"] = True
    return oai.evals.create(name=name, metadata={"agent": a["name"], "gate_key": key, "pipeline": "agent-deployment"},
                            data_source_config=cfg, testing_criteria=crit)


def wait(oai, eval_id, run_id, limit):
    end = time.time() + limit
    while time.time() < end:
        r = oai.evals.runs.retrieve(run_id=run_id, eval_id=eval_id)
        if r.status in ("completed", "failed", "canceled"):
            return r
        time.sleep(15)
    sys.exit(f"evaluation run {run_id} timed out")


def answer_text(it):
    """The agent's answer: output_text, or the last assistant entry of sample.output (agent target runs)."""
    s = it.get("sample") or {}
    text = s.get("output_text") or ""
    if text:
        return text
    for o in [o for o in s.get("output") or [] if isinstance(o, dict) and o.get("role") == "assistant"][-1:]:
        content = o.get("content")
        if isinstance(content, str):
            try:
                parts = json.loads(content)
                content = parts if isinstance(parts, list) else content
            except ValueError:
                pass
        if isinstance(content, str):
            text += content
        else:
            for c in content or []:
                text += (c.get("text") or "") if isinstance(c, dict) else str(c)
    return text


def parse_reply(text):
    try:
        return json.loads(text[text.index("{"): text.rindex("}") + 1])
    except (ValueError, AttributeError):
        return {}


def rates_of(run):
    out = {}
    for pc in getattr(run, "per_testing_criteria_results", None) or []:
        total = pc.passed + pc.failed
        if total:
            out[pc.testing_criteria] = pc.passed / total
    return out


def rescore_code(oai, a, names, cases, results):
    """Re-score code evaluators that Foundry could not grade, without calling the agent again: a run whose rows are
    the answers already recorded (code evaluators read everything from `item`). Results replace the errored rows."""
    keys = ("id", "query", "ground_truth") + NESTED + ("response", "sample.tool_calls", "sample.tool_definitions",
                                                      "sample.output_items", "agent_name", "agent_version",
                                                      "response_id", "trace_id")
    schema = {"type": "object", "required": ["id"], "properties": {k: {"type": "string"} for k in keys}}
    crit = [c for c in criteria(a["evals"]) if c["name"] in names]
    ev = find_or_create_eval(oai, a, f"{a['name']} code evaluators (re-score)", crit, schema, include_sample=False)
    rows = []
    for c in cases:
        if not any(results.get(n, {}).get(c["id"], {}).get("error") for n in names):
            continue
        item = to_foundry(c)
        item.update({"response": c.get("response") or "",
                     "sample.tool_calls": json.dumps(c.get("tool_calls") or [], ensure_ascii=False),
                     "sample.tool_definitions": json.dumps(c.get("tool_definitions") or [], ensure_ascii=False),
                     "sample.output_items": json.dumps(c.get("output_items") or [], ensure_ascii=False)})
        item.update({k: str(c.get(k) or "") for k in ("agent_name", "agent_version", "response_id", "trace_id")})
        rows.append({"item": item})
    if not rows:
        return
    run = oai.evals.runs.create(eval_id=ev.id, name=f"{a['name']} re-score {', '.join(names)}",
                                metadata={"pipeline": "agent-deployment", "rescore": "true"},
                                data_source={"type": "jsonl", "source": {"type": "file_content", "content": rows}})
    run = wait(oai, ev.id, run.id, limit=900)
    if run.status != "completed":
        return
    for it in [i.model_dump() for i in oai.evals.runs.output_items.list(eval_id=ev.id, run_id=run.id, limit=100)]:
        di = it.get("datasource_item") or {}
        row_id = (di.get("item") or di).get("id")
        for res in it.get("results") or []:
            if res.get("name") in names and res.get("score") is not None:
                results[res["name"]][row_id] = {"score": res["score"], "passed": bool(res.get("passed")),
                                                "error": False, "reason": res.get("reason") or "re-scored"}


# ----------------------------------------------------------------------------- custom evaluators (in the pipeline)
def make_case(row, di, sample, text):
    """What a custom evaluator's measure(case) receives: the dataset row (nested, as in the repository), the agent's
    answer, what Foundry recorded about the call, and the call's telemetry. See evaluators/README.md."""
    def listed(key):
        v = di.get(key)
        if isinstance(v, str):
            try:
                v = json.loads(v)
            except ValueError:
                v = []
        return v or []
    return dict(row,
                response=text, reply=parse_reply(text),
                agent_name=di.get("agent_name"), agent_version=di.get("agent_version"),
                response_id=di.get("response_id"), conversation_id=di.get("conversation_id"),
                trace_id=di.get("trace_id"),
                tool_calls=listed("sample.tool_calls"), tool_definitions=listed("sample.tool_definitions"),
                output_items=listed("sample.output_items"),
                usage=sample.get("usage") or {}, latency_ms=sample.get("latency_ms"),
                telemetry=Telemetry(di.get("trace_id")))


class Telemetry:
    """The call's trace in the platform's App Insights (Log Analytics workspace TELEMETRY_WORKSPACE_ID): the agent
    span, the model call with its tokens, the gateway request and its Content Safety checks, tool calls. Read only when
    an evaluator asks; the pipeline identity needs Log Analytics Reader on the workspace."""
    _cache = {}

    def __init__(self, trace_id):
        self.trace_id = trace_id

    def kql(self, query):
        """Any KQL query on the workspace (Log Analytics table names: AppDependencies, AppRequests, AppTraces, ...)."""
        ws = os.environ.get("TELEMETRY_WORKSPACE_ID")
        if not ws:
            raise RuntimeError("telemetry is not configured (GitHub environment variable TELEMETRY_WORKSPACE_ID)")
        token = cred.get_token("https://api.loganalytics.io/.default").token
        r = requests.post(f"https://api.loganalytics.io/v1/workspaces/{ws}/query", json={"query": query},
                          headers={"Authorization": f"Bearer {token}"}, timeout=120)
        if r.status_code != 200:
            raise RuntimeError(f"telemetry query failed: {r.status_code} {r.text[:200]}")
        t = r.json()["tables"][0]
        cols = [c["name"] for c in t["columns"]]
        return [dict(zip(cols, row)) for row in t["rows"]]

    def spans(self, wait_seconds=300):
        """Every span of this call, oldest first: {time, type, name, duration_ms, success, result_code, role,
        properties}. Telemetry arrives a few minutes after the call: waits until the span count stops growing."""
        if not self.trace_id:
            return []
        if self.trace_id in self._cache:
            return self._cache[self.trace_id]
        query = (f"union AppDependencies, AppRequests, AppExceptions | where TimeGenerated > ago(2d) and "
                 f"OperationId == '{self.trace_id}' | project TimeGenerated, Type, Name, DurationMs, Success, "
                 f"ResultCode, AppRoleName, Properties | order by TimeGenerated asc")
        names = {"TimeGenerated": "time", "Type": "type", "Name": "name", "DurationMs": "duration_ms",
                 "Success": "success", "ResultCode": "result_code", "AppRoleName": "role", "Properties": "properties"}
        end, last = time.time() + wait_seconds, None
        while True:
            rows = self.kql(query)
            if (rows and last is not None and len(rows) == len(last)) or time.time() > end:
                break
            last = rows
            time.sleep(20)
        rows = [{names.get(k, k): v for k, v in row.items()} for row in rows]
        for row in rows:
            if isinstance(row.get("properties"), str):
                try:
                    row["properties"] = json.loads(row["properties"])
                except ValueError:
                    pass
        self._cache[self.trace_id] = rows
        return rows



def custom_class(a, path):
    """evaluators.* from the shared library; anything else is a file under the agent's folder, loaded under its own
    module name so two agents' eval/custom/x.py never collide."""
    module, cls = path.rsplit(".", 1)
    if module.startswith("evaluators."):
        return getattr(importlib.import_module(module), cls)
    file = os.path.join(a["base"], *module.split(".")) + ".py"
    spec = importlib.util.spec_from_file_location(f"agent_eval_{a['name'].replace('-', '_')}_{module.replace('.', '_')}", file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return getattr(mod, cls)


def run_custom(oai, a, cases):
    judge = a["evals"]["judge_model"]

    def llm(prompt):
        return oai.responses.create(model=judge, input=prompt).output_text

    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    out = {}
    for ev in [e for e in a["evals"]["evaluators"] if e["type"] == "custom"]:
        metric_cls = custom_class(a, ev["path"])
        for case in cases:
            m = metric_cls(**(ev.get("kwargs") or {}))
            try:
                m.measure(case, llm=llm)
                res = {"score": m.score, "passed": bool(m.success), "reason": m.reason}
            except Exception as e:      # a broken custom evaluator fails its rows, visibly
                res = {"score": None, "passed": False, "reason": f"error: {str(e)[:150]}"}
            out.setdefault(ev["name"], {})[case["id"]] = res
    return out


def publish_custom(project, oai, a, custom, cases, version):
    """Custom scores into Foundry: a run whose rows already carry the scores, read by one passthrough code evaluator
    per custom evaluator. Foundry stores and shows them; it does not compute them."""
    code_dep = a["evals"].get("code_evaluator_deployment", a["evals"]["judge_model"])
    crit = []
    for name in custom:
        ref = f"pipeline-score-{name}"
        code = (f'def grade(sample: dict, item: dict) -> float:\n'
                f'    """Passthrough of the score computed in the pipeline by the custom evaluator {name!r}."""\n'
                f'    custom = (item or {{}}).get("custom") or {{}}\n'
                f'    if isinstance(custom, str):\n'
                f'        import json\n'
                f'        custom = json.loads(custom)\n'
                f'    return float(custom.get({name!r}, 0.0))\n')
        latest = latest_evaluator(project, ref)
        if not latest or (latest.as_dict().get("definition") or {}).get("code_text") != code:
            project.evaluators.create_version(name=ref, headers=PREVIEW, evaluator_version={
                "name": ref, "display_name": f"{name} (pipeline)", "categories": [EvaluatorCategory.QUALITY],
                "description": f"Score computed in the pipeline by the custom evaluator {name}; stored for reporting",
                "definition": code_definition(code)})
        crit.append({"type": "azure_ai_evaluator", "name": name, "evaluator_name": ref,
                     "initialization_parameters": {"deployment_name": code_dep, "pass_threshold": 0.5}})
    schema = {"type": "object", "properties": {k: {"type": "string"} for k in ("id", "query", "response", "custom")}}
    ev = find_or_create_eval(oai, a, f"{a['name']} custom evaluators (pipeline)", crit, schema, include_sample=False)
    rows = []
    for c in cases:
        scores = {}
        for name, by_id in custom.items():
            cfg = next(e for e in a["evals"]["evaluators"] if e["name"] == name)
            res, thr = by_id[c["id"]], float((cfg.get("kwargs") or {}).get("threshold", 1.0))
            scores[name] = 1.0 if res["passed"] else min(0.49, float(res["score"] or 0) / max(thr, 1e-9) * 0.49)
        rows.append({"item": {"id": c["id"], "query": c["query"], "response": c["response"], "custom": json.dumps(scores)}})
    run = oai.evals.runs.create(eval_id=ev.id, name=f"{a['name']} v{version} · custom (pipeline)",
                                metadata={"agent_version": version, "pipeline": "agent-deployment"},
                                data_source={"type": "jsonl", "source": {"type": "file_content", "content": rows}})
    run = wait(oai, ev.id, run.id, limit=900)
    return ev, getattr(run, "report_url", None)


# ----------------------------------------------------------------------------- one agent version
def without_telemetry(a):
    """Custom evaluators that read the call's telemetry (class attribute needs_telemetry) when the environment has no
    telemetry workspace (TELEMETRY_WORKSPACE_ID unset): not measured, so not part of the gate, and the summary says
    so. The same as before these checks existed; they count again once the workspace is configured."""
    if os.environ.get("TELEMETRY_WORKSPACE_ID"):
        return []
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    skipped = [e["name"] for e in a["evals"]["evaluators"]
               if e["type"] == "custom" and getattr(custom_class(a, e["path"]), "needs_telemetry", False)]
    if skipped:
        a["evals"]["evaluators"] = [e for e in a["evals"]["evaluators"] if e["name"] not in skipped]
        summary(f"- **{a['name']}**: not measured, no telemetry workspace in this environment (TELEMETRY_WORKSPACE_ID): "
                + ", ".join(f"`{n}`" for n in skipped))
    return skipped


def evaluate_agent(project, oai, a, version, mode):
    without_telemetry(a)
    ev_cfg = a["evals"]
    register_evaluators(project, a)
    rows = rows_of(a)
    if len({r["id"] for r in rows}) != len(rows):
        sys.exit(f"{a['name']}: dataset ids must be unique")
    gate_eval = find_or_create_eval(oai, a, f"{a['name']} golden-set gate", criteria(ev_cfg), ITEM_SCHEMA, True)
    ds = ev_cfg["datasets"][0]
    types = {e["name"]: e["type"] for e in ev_cfg["evaluators"]}
    tried = []
    for attempt in (1, 2):
        run = oai.evals.runs.create(
            eval_id=gate_eval.id, name=f"{a['name']} v{version} ({mode})" + (" retry" if attempt > 1 else ""),
            metadata={"agent_version": str(version), "mode": mode, "dataset": f"{ds['name']}:{ds.get('version', '')}",
                      "git_commit": os.environ.get("GITHUB_SHA", "local")[:40], "pipeline": "agent-deployment"},
            data_source={"type": "azure_ai_target_completions",
                         "source": {"type": "file_content", "content": [{"item": to_foundry(r)} for r in rows]},
                         "input_messages": {"type": "template", "template": [
                             {"type": "message", "role": "user", "content": {"type": "input_text", "text": "{{item.query}}"}}]},
                         "target": {"type": "azure_ai_agent", "name": a["name"], "version": str(version)}})
        tried.append(run.id)
        print(f"{a['name']} v{version}: Foundry run {run.id} ({len(rows)} rows)")
        run = wait(oai, gate_eval.id, run.id, limit=int(ev_cfg.get("timeout_minutes", 75)) * 60)
        if run.status != "completed":
            summary(f"**{a['name']} v{version}**: Foundry run ended {run.status}")
            return {"version": str(version), "passed": False, "scores": {}, "report": getattr(run, "report_url", None)}

        by_id, results, cases = {r["id"]: r for r in rows}, {}, []
        for it in [i.model_dump() for i in oai.evals.runs.output_items.list(eval_id=gate_eval.id, run_id=run.id, limit=100)]:
            di = it.get("datasource_item") or {}
            item = di.get("item") or di
            text = answer_text(it)
            case = make_case(by_id.get(item.get("id"), item), di, it.get("sample") or {}, text)
            cases.append(case)
            for res in it.get("results") or []:
                err = (res.get("sample") or {}).get("error") if isinstance(res.get("sample"), dict) else None
                # A grader that could not score the row (Foundry-side error) is an error, not a judgement.
                error = bool(err) and res.get("score") is None
                results.setdefault(res["name"], {})[case["id"]] = {
                    "score": res.get("score"), "passed": bool(res.get("passed")) and not error, "error": error,
                    "reason": res.get("reason") or (f"grader error: {(err or {}).get('code', '')}" if error else "")}
        # Foundry's grader sometimes fails for a whole evaluator (ProviderGradingError on every row). Code
        # evaluators are re-scored below from these answers; a judge that failed everywhere re-runs the whole run once.
        broken = [n for n, rs in results.items() if rs and all(v.get("error") for v in rs.values())
                  and types.get(n) != "code"]
        if not broken or attempt == 2:
            break
        summary(f"- Foundry could not grade {', '.join(broken)} on any row (grader error); retrying the run once")
    for _ in range(2):
        errored = [n for n, rs in results.items() if types.get(n) == "code" and any(v.get("error") for v in rs.values())]
        if not errored:
            break
        summary(f"- Foundry could not grade {', '.join(errored)} on some rows (grader error); re-scoring them "
                "from the same answers")
        rescore_code(oai, a, errored, cases, results)
    custom = run_custom(oai, a, cases)
    results.update(custom)

    # baseline: the previous completed run of this evaluation, and of the custom evaluators' evaluation
    base, base_version = {}, None
    for r in oai.evals.runs.list(eval_id=gate_eval.id, order="desc", limit=20).data:
        if r.id not in tried and r.status == "completed":
            base, base_version = rates_of(r), (r.metadata or {}).get("agent_version")
            break
    custom_eval, custom_report = (None, None)
    if custom:
        prev = [e for e in oai.evals.list(limit=100)
                if (e.metadata or {}).get("agent") == a["name"] and "custom evaluators" in (e.name or "")]
        if prev:
            last = [r for r in oai.evals.runs.list(eval_id=prev[0].id, order="desc", limit=5).data if r.status == "completed"]
            if last:
                base.update(rates_of(last[0]))
        if ev_cfg.get("publish_custom_to_foundry"):
            custom_eval, custom_report = publish_custom(project, oai, a, custom, cases, version)

    gate = ev_cfg.get("gate") or {}
    need = gate.get("min_pass_rate") or {}
    rates = {n: sum(1 for v in rs.values() if v["passed"]) / len(cases) for n, rs in results.items()}
    lines, ok = [], True
    for e in ev_cfg["evaluators"]:
        n, where = e["name"], ("pipeline" if e["type"] == "custom" else "Foundry")
        if n not in rates:
            lines.append(f"| {n} | {e['type']} | {where} | no result | | | **FAIL** |")
            ok = False
            continue
        target = float(need.get(n, need.get("default", 0.8)))
        drop = (base[n] - rates[n]) if n in base else 0.0
        passed = rates[n] >= target and drop <= float(gate.get("max_regression", 1.0))
        ok &= passed
        b = (f"{base[n]:.0%}" + (f" (v{base_version})" if base_version and e["type"] != "custom" else "")) if n in base else "–"
        errors = sum(1 for v in results[n].values() if v.get("error"))
        verdict = ("pass" if passed else "**FAIL**") + (f" ({errors} grader errors)" if errors else "")
        lines.append(f"| {n} | {e['type']} | {where} | {rates[n]:.0%} | {target:.0%} | {b} | {verdict} |")

    summary(f"\n#### {a['name']} v{version} ({mode}): **{'PASSED' if ok else 'FAILED'}**, {len(cases)} rows"
            + (f" · [Foundry report]({run.report_url})" if getattr(run, "report_url", None) else "")
            + (f" · [custom scores in Foundry]({custom_report})" if custom_report else ""))
    summary("\n| Evaluator | Type | Runs in | Pass rate | Needed | Baseline | Result |\n|---|---|---|---|---|---|---|")
    summary("\n".join(lines))
    failing = [c for c in cases if any(not rs.get(c["id"], {}).get("passed") for rs in results.values())]
    if failing:
        summary("\n| Row | Expected action | Agent action | Failed evaluators |\n|---|---|---|---|")
        for c in failing:
            failed = [n + (" (error)" if rs.get(c["id"], {}).get("error") else "") for n, rs in results.items()
                      if not rs.get(c["id"], {}).get("passed")]
            summary(f"| {c['id']} | {(c.get('expected') or {}).get('action', '–')} | {c['reply'].get('action', '–')} | "
                    f"{', '.join(failed)} |")
    out_dir = os.path.join(STATE, "eval-results")
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, f"{a['name']}-v{version}-{mode}.jsonl"), "w", encoding="utf-8") as fh:
        for c in cases:
            fh.write(json.dumps({"id": c["id"], "query": c["query"], "response": c["response"],
                                 "scores": {n: rs.get(c["id"]) for n, rs in results.items()}}, ensure_ascii=False) + "\n")
    return {"version": str(version), "passed": ok, "scores": rates, "report": getattr(run, "report_url", None)}


# ----------------------------------------------------------------------------- live evaluation
def sync_live(project, oai, a):
    """Rule <agent>-live, scored with the evaluators listed in `live`:
    - prompt agents: on every completed response of the agent (any version), Foundry scores a sampling_rate % sample
      (at most max_hourly_runs runs an hour);
    - hosted agents (Foundry's response rules don't support them): every every_hours hours, Foundry samples up to
      max_traces of the agent's traces from that window and scores each turn (the user's question and the agent's final
      answer). The traces must carry the messages (Agent Framework records them); a window without traffic is skipped.
    Without `live` the rule, if the pipeline made one, is switched off (kept, so its history stays)."""
    import datetime
    from azure.ai.projects.models import (ContinuousEvaluationRuleAction, EvaluationRule, EvaluationRuleEventType,
                                          EvaluationRuleFilter, HourlyRecurrenceSchedule, RecurrenceTrigger,
                                          TraceEvaluationRuleAction, TracesEvalRunDataSource)
    from azure.core.exceptions import HttpResponseError
    rule_id, live = f"{a['name']}-live", a["evals"].get("live")
    existing = next((r for r in project.evaluation_rules.list() if r.id == rule_id), None)
    if not live:
        if existing and existing.enabled:
            project.evaluation_rules.create_or_update(id=rule_id, evaluation_rule=EvaluationRule(
                display_name=existing.display_name, description=existing.description, action=existing.action,
                event_type=existing.event_type, filter=existing.filter, schedule=existing.schedule, enabled=False))
            summary(f"- **{a['name']}**: no `live` in evals.yaml; live evaluation `{rule_id}` switched off")
        else:
            print(f"{a['name']}: no live evaluation configured")
        return
    register_evaluators(project, a)
    crit = criteria(a["evals"], live=True)
    hosted = a.get("kind") == "hosted"
    key = sha(json.dumps(crit, sort_keys=True) + ("traces" if hosted else ""))
    ev = next((e for e in oai.evals.list(limit=100)
               if (e.metadata or {}).get("agent") == a["name"] and (e.metadata or {}).get("live_key") == key), None)
    if not ev:   # a new evaluation when the live evaluators change; earlier runs stay under the previous one
        ev = oai.evals.create(name=f"{a['name']} live evaluation",
                              metadata={"agent": a["name"], "live_key": key, "pipeline": "agent-deployment"},
                              data_source_config={"type": "azure_ai_source", "scenario": "traces" if hosted else "responses"},
                              testing_criteria=crit)
    described = f"Managed by the agent-deployment pipeline (evals.yaml live): {', '.join(live['evaluators'])}"
    if hosted:
        every, most = live["every_hours"], live["max_traces"]
        # keep the existing rule's start time, so a re-release doesn't move the schedule
        start = ((existing.schedule or {}).get("startTime") if existing and existing.schedule else None) or \
            (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        rule = EvaluationRule(
            display_name=f"{a['name']} live evaluation (traces every {every} h, up to {most})", description=described,
            action=TraceEvaluationRuleAction(eval_id=ev.id, evaluation_level="turn", source=TracesEvalRunDataSource(
                agent_name=a["name"], lookback_hours=every, max_traces=most)),
            event_type="timerTrigger", filter=EvaluationRuleFilter(agent_name=a["name"]),
            schedule=RecurrenceTrigger(interval=every, schedule=HourlyRecurrenceSchedule(), start_time=start),
            enabled=True)
        how = f"every {every} h, up to {most} traces of that window"
    else:
        rate, hourly = live["sampling_rate"], live["max_hourly_runs"]
        rule = EvaluationRule(
            display_name=f"{a['name']} live evaluation ({rate}% sample)", description=described,
            action=ContinuousEvaluationRuleAction(eval_id=ev.id, max_hourly_runs=hourly, sampling_rate=rate),
            event_type=EvaluationRuleEventType.RESPONSE_COMPLETED, filter=EvaluationRuleFilter(agent_name=a["name"]),
            enabled=True)
        how = f"{rate}% of answers, at most {hourly} runs an hour"
    for attempt in range(1, 5):   # a new rule is sometimes refused for a minute ("could not access the project")
        try:
            project.evaluation_rules.create_or_update(id=rule_id, evaluation_rule=rule)
            break
        except HttpResponseError as e:
            if attempt == 4:
                raise
            print(f"  rule {rule_id} not accepted yet ({str(e).splitlines()[0][:160]}); retrying in 60s")
            time.sleep(60)
    summary(f"- **{a['name']}**: live evaluation `{rule_id}`: {how}, scored by {', '.join(live['evaluators'])} "
            f"(evaluation `{ev.id}`)")


# ----------------------------------------------------------------------------- commands
def served_version(agent):
    """The version the gateway serves (named value agent-version-<agent>), or None."""
    sub = os.environ.get("APIM_SUBSCRIPTION_ID") or os.environ.get("AZURE_SUBSCRIPTION_ID")
    rg, apim = os.environ.get("APIM_RESOURCE_GROUP"), os.environ.get("APIM_NAME")
    if not (sub and rg and apim):
        return None
    token = cred.get_token("https://management.azure.com/.default").token
    r = requests.post(f"https://management.azure.com/subscriptions/{sub}/resourceGroups/{rg}/providers/"
                      f"Microsoft.ApiManagement/service/{apim}/namedValues/agent-version-{agent}/listValue",
                      params={"api-version": "2024-05-01"}, headers={"Authorization": f"Bearer {token}"}, timeout=60)
    return r.json().get("value") if r.status_code == 200 else None


def latest_version(project, agent):
    try:
        versions = list(project.agents.list_versions(agent))
    except Exception:
        return None
    return str(max(int(v.version) for v in versions)) if versions else None


def main():
    if len(sys.argv) < 3 or sys.argv[1] not in ("gate", "report", "live"):
        sys.exit(__doc__)
    mode, name = sys.argv[1], sys.argv[2]
    only = sys.argv[3] if len(sys.argv) > 3 else None
    endpoint, agents = load(name)
    agents = [a for a in agents if not only or a["name"] == only]
    if not agents:
        print(f"{name}: no agent with a schema-2 evals.yaml{f' named {only}' if only else ''}; nothing to evaluate here")
        return
    project = AIProjectClient(endpoint=endpoint, credential=cred)
    oai = project.get_openai_client()
    if mode == "live":
        summary(f"### Live evaluation: project `{name}`")
        for a in agents:
            sync_live(project, oai, a)
        return
    summary(f"### Evaluation ({mode}): project `{name}`")
    results, failed = {}, []
    if mode == "gate":
        versions = json.load(open(os.path.join(STATE, f"{name}-versions.json")))
    for a in agents:
        if mode == "gate":
            v = versions.get(a["name"]) or {}
            if not v.get("new"):
                print(f"{a['name']}: version {v.get('version')} already approved, evaluation not needed")
                continue
            version = v["version"]
        else:
            version = served_version(a["name"]) or latest_version(project, a["name"])
            if not version:
                print(f"{a['name']}: no version in Foundry yet")
                continue
        results[a["name"]] = evaluate_agent(project, oai, a, version, mode)
        if not results[a["name"]]["passed"]:
            failed.append(a["name"])
    if mode == "gate":   # merged with the existing gate's results (agents without schema 2); register reads them
        path = os.path.join(STATE, f"{name}-evals.json")
        merged = json.load(open(path)) if os.path.exists(path) else {}
        merged.update(results)
        os.makedirs(STATE, exist_ok=True)
        json.dump(merged, open(path, "w"), indent=2)
    if failed:
        sys.exit(f"Evaluation failed for: {', '.join(failed)}."
                 + (" The gateway keeps serving the previous versions." if mode == "gate" else ""))


if __name__ == "__main__":
    main()
