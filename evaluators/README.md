# Target eval schema

The evaluation section of the agent pipeline, for agents whose `evals.yaml` has `schema: 2`: a golden dataset, one
config per agent, five evaluator types, one gate and an optional live evaluation of production answers (branch
`poc/eval-target-schema`). Every agent in the repository uses it; `projects/models-demo/agents/eval-poc-agent` shows all
five evaluator types. Agents without `schema: 2` keep the existing gate (`evals.yaml` with `evaluators`,
`min_pass_rate` and an inline `dataset`).

```text
projects/<project>/agents/<agent>/
  evals.yaml                 the config (section 2)
  eval/*.jsonl               golden datasets (section 1)
  eval/prompt/*.md           the agent's own prompt judges
  eval/rubric/*.md           rubric briefs
  eval/custom/*.py           the agent's own custom evaluators
evaluators/                  shared library, reused by any agent (platform-owned)
  prompt/*.md                answer-correctness (the answer against the row's ground truth)
  code/*.py                  action-match, link-match, transfer-match (the reply contract, section 4), tools-match
  custom/*.py                reply-format; token-budget, latency-budget, gateway-path (the call and its telemetry)
```

## Shared and agent evaluators

An evaluator runs only when an agent's `evals.yaml` lists it. Nothing in `evaluators/` runs on its own: the root folder
is a library, and the agent's list decides what runs for that agent. The prefix of the file reference says where the
file is:

```yaml
evaluators:
  # the agent's own: relative to the agent's folder
  - {name: answer-correctness, type: prompt, ref: eval-poc-agent-answer-correctness, source: eval/prompt/answer-correctness.md}
  - {name: language-tone,      type: custom, path: eval.custom.llm_judges.LanguageAndToneMetric}
  # shared: starts with evaluators/ (evaluators. for custom), the repository root
  - {name: action-match,       type: code,   ref: platform-action-match, source: evaluators/code/action_match.py}
  - {name: reply-format,       type: custom, path: evaluators.custom.reply_format.ReplyFormatMetric}
  # Microsoft's: no file
  - {name: relevance,          type: builtin, ref: builtin.relevance}
```

| Written as | Looked up in | Owned by |
|---|---|---|
| `source: evaluators/...`, `path: evaluators....` | the repository root | the platform team: generic checks any agent can reuse (the reply contract) |
| `source: eval/...`, `path: eval....` | the agent's folder (`eval.custom.llm_judges.X` = `<agent>/eval/custom/llm_judges.py`) | the agent's team: judges written for that agent's domain, facts and tone |
| `ref: builtin.*` | Microsoft's catalog in Foundry | Microsoft |

Where a file is stored does not decide where it runs; its `type` does: `builtin`, `prompt`, `rubric` and `code` run in
Foundry (one run), `custom` runs in the pipeline on the same answers.

**In Foundry.** At the start of each evaluation the pipeline registers each listed `prompt`, `code` and `rubric`
evaluator in the Foundry project's evaluator catalog under its `ref`, as a new version only when the file changed.
A shared evaluator is one catalog entry per Foundry project: every agent of that project that lists
`platform-action-match` uses the same entry, and another project gets its own copy the first time one of its agents
lists it. Custom evaluators are not registered (they run in the pipeline); with `publish_custom_to_foundry` their
scores are also stored in Foundry as a run of their own (section 2).

**Names.** `ref` is the evaluator's name in the catalog, so it shows who owns it: `platform-<name>` for a shared
evaluator, `<agent>-<name>` for an agent's own (`validate` checks both). Two different files must never share a
`ref`: each registration would replace the other's version.

**Changing one.**

| Change | What is evaluated again (`agent-eval`, report mode) |
|---|---|
| a shared file in `evaluators/` | every project with a schema-2 agent; every agent that lists it uses the new version |
| an agent's own file in `eval/`, or its `evals.yaml` | that agent's project |
| the agent's definition (instructions, model, tools) | `agent-deploy` evaluates the new version in gate mode before it goes live |

**Adding one.** For one agent's domain, put it in the agent's `eval/` folder. When a second agent needs the same check,
move it to `evaluators/` with a `platform-` ref and point both agents at it.

## Writing evaluators

Two kinds are written in Python: **code** evaluators run in Foundry's sandbox, **custom** evaluators run in the pipeline.
Both see the agent's answer and what happened during the call; only custom evaluators can read telemetry or call a model.

| Use | When |
|---|---|
| `code` | a deterministic check of the answer or tool calls (exact action, links, tools called, format); results show in Foundry next to the judges |
| `custom` | anything that needs more: the call's telemetry (gateway path, spans, errors), tokens and latency, a model call with your own prompt and logic, packages the sandbox lacks, or an existing deepeval metric |
| `prompt` | an LLM judgement that fits one prompt (no Python) |

### What each one receives

The same agent call, seen from both kinds (one row of the dataset, after Foundry called the agent):

| Information | Code evaluator: `grade(sample, item)` | Custom evaluator: `measure(case, llm)` |
|---|---|---|
| the dataset row | `item["id"]`, `item["query"]`, `item["ground_truth"]`; nested fields as JSON strings (`json.loads(item["expected"])`) | `case["id"]`, `case["query"]`, `case["ground_truth"]`, `case["expected"]` (a dict), `case["tags"]`, `case["metadata"]` |
| the answer | `item["response"]` (text) | `case["response"]` (text), `case["reply"]` (the reply parsed as JSON, `{}` when it is not) |
| tool calls | `item["sample.tool_calls"]` (JSON string or list) | `case["tool_calls"]` (list) |
| tools the agent had | `item["sample.tool_definitions"]` | `case["tool_definitions"]` |
| the whole exchange | `item["sample.output_items"]` (system, assistant and tool messages) | `case["output_items"]` |
| agent and call ids | `item["agent_name"]`, `item["agent_version"]`, `item["response_id"]`, `item["conversation_id"]`, `item["trace_id"]` | `case[...]`, the same names |
| token usage | not available | `case["usage"]`: `{"prompt_tokens", "completion_tokens", "total_tokens", "cached_tokens"}` |
| latency | not available | `case["latency_ms"]` |
| telemetry | not available (the sandbox has no network) | `case["telemetry"].spans()`, `case["telemetry"].kql(query)` |
| a model | not available (use a `prompt` evaluator) | `llm(prompt) -> text`: the eval config's `judge_model`, through the gateway |

`sample` is empty for agent runs: read everything from `item`.

A tool call, as both receive it (`docs-assistant` searching Microsoft Learn):

```json
[
  {"role": "assistant", "content": [{"type": "tool_call", "tool_call_id": "mcp_0e6d…", "name": "microsoft_docs_search",
                                     "arguments": {"query": "Azure API Management overview"}}]},
  {"role": "tool", "tool_call_id": "mcp_0e6d…", "content": [{"type": "tool_result", "tool_result": "{\"results\": [...]}"}]}
]
```

### A code evaluator

File `evaluators/code/<name>.py` (shared) or `eval/code/<name>.py` (the agent's own), one function:

```python
import json


def grade(sample: dict, item: dict) -> float:
    """Did the agent call every tool the row expects? (evaluators/code/tools_match.py)"""
    expected = json.loads(item.get("expected") or "{}")
    wanted = set(expected.get("tools") or [])
    if not wanted:
        return 1.0
    calls = item.get("sample.tool_calls") or []
    calls = json.loads(calls) if isinstance(calls, str) else calls
    called = {p["name"] for m in calls for p in m.get("content") or [] if p.get("type") == "tool_call"}
    return len(wanted & called) / len(wanted)
```

- Return a number from 0 to 1. The row passes when it reaches the evaluator's `threshold` in `evals.yaml`.
- Standard library plus numpy, pandas, scikit-learn, rapidfuzz, pydantic and similar; no network, no model calls.
- Nested row fields arrive as JSON strings; parse them, and never let a missing field raise (an exception is a grader
  error for that row, not a score).
- `evals.yaml`: `{name: tools-match, type: code, ref: platform-tools-match, source: evaluators/code/tools_match.py, threshold: 1.0}`.
- Try it locally: `grade({}, {"response": "...", "expected": json.dumps({...}), "sample.tool_calls": [...]})`.

### A custom evaluator

File `evaluators/custom/<module>.py` (shared) or `eval/custom/<module>.py` (the agent's own), one class per evaluator,
the same shape as a deepeval metric:

```python
class TokenBudgetMetric:
    """Passes when the call stays within max_total_tokens (evaluators/custom/run_checks.py)."""

    def __init__(self, threshold=1.0, max_total_tokens=4000, **_):    # kwargs from evals.yaml
        self.threshold, self.limit = threshold, max_total_tokens
        self.score, self.reason, self.success = 0.0, "", False

    def measure(self, case, llm=None):
        total = case["usage"].get("total_tokens", 0)
        self.score = 1.0 if total <= self.limit else 0.0
        self.reason = f"{total} tokens; budget {self.limit}"            # shown in the summary and in Foundry
        self.success = self.score >= self.threshold
        return self.score
```

- `measure` sets `score`, `reason` and `success`; `success` decides whether the row passes.
- `evals.yaml`: `{name: token-budget, type: custom, path: evaluators.custom.run_checks.TokenBudgetMetric, kwargs: {max_total_tokens: 2000}}`.
- A new instance is made for every row. An exception fails that row, with the error as its reason.
- Packages: those in `scripts/requirements-eval.txt` (add what the evaluator needs there).
- A model judgement: `llm("...prompt...")` returns the judge model's text (see `eval/custom/llm_judges.py`).

**Telemetry.** `case["telemetry"].spans()` returns every span of this call from the platform's App Insights, oldest
first, as `{time, type, name, duration_ms, success, result_code, role, properties}`:

| Span (`name`) | `type`, `role` | What it is | Useful `properties` / fields |
|---|---|---|---|
| `invoke_agent <agent>:<version>` | `AppDependencies`, `responsesapi` | the agent's turn | `gen_ai.agent.name`, `gen_ai.agent.version`, `gen_ai.input.messages`, `gen_ai.output.messages`, `gen_ai.tool.definitions` |
| `chat <model>` | `AppDependencies`, `responsesapi` | the agent's model turn (one span can cover several model calls) | `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.response.finish_reasons` |
| `execute_tool <server>.<tool>` | `AppDependencies`, `responsesapi` | each tool call | `gen_ai.tool.name`, `gen_ai.tool.call.arguments`, `gen_ai.tool.call.result` |
| `POST /models/<project>/deployments/<model>/chat/completions` | `AppRequests`, `apim-...` | each model call arriving at the AI gateway | `result_code`, `duration_ms` |
| `POST /contentsafety/text:shieldPrompt`, `.../text:analyze` | `AppDependencies`, `apim-...` | the gateway's Content Safety checks of that call | `success`, `duration_ms` |
| `POST /tools/<project>/<tool>/mcp` | `AppRequests`, `apim-...` | each tool request arriving at the gateway | `result_code` |

```python
class GatewayPathMetric:                     # evaluators/custom/run_checks.py, simplified
    def measure(self, case, llm=None):
        spans = case["telemetry"].spans()
        calls = [s for s in spans if s["type"] == "AppRequests" and s["role"].startswith("apim-")
                 and "/models/" in s["name"]]                               # model calls at the gateway
        shield = sum("text:shieldPrompt" in s["name"] for s in spans)
        analyze = sum("text:analyze" in s["name"] for s in spans)
        ok = calls and shield >= len(calls) and analyze >= len(calls)
        ...
```

- Telemetry arrives a few minutes after the call; `spans()` waits (up to 5 minutes) until the count stops growing.
- `case["telemetry"].kql(query)` runs any query on the workspace (tables `AppDependencies`, `AppRequests`,
  `AppTraces`, `AppExceptions`, ...); filter on `OperationId == case["trace_id"]` for this call.
- Needs the GitHub environment variable `TELEMETRY_WORKSPACE_ID` (the App Insights workspace) and **Log Analytics
  Reader** on that workspace for the pipeline identity. Without them, evaluators that read telemetry fail their rows.
- Spans hold the prompt and answer text (`gen_ai.input.messages`, `gen_ai.output.messages`): evaluators may read them,
  but must not copy them into `reason`.

Try a custom evaluator locally (Azure CLI sign-in; for telemetry, Log Analytics Reader and `TELEMETRY_WORKSPACE_ID`):

```python
import sys; sys.path[:0] = ["scripts", "."]
import eval_pipeline as e
from evaluators.custom.run_checks import GatewayPathMetric
case = e.make_case({"id": "x", "query": "..."}, {"trace_id": "<trace id from a Foundry result row>"}, {}, "answer")
m = GatewayPathMetric(); m.measure(case); print(m.score, m.reason)
```

## 1. Dataset row (golden set)

File: `eval/<name>.jsonl` in the agent's folder, one JSON object per line.

```json
{
  "id": "lost-card-0001",
  "query": "I lost my card this morning.",
  "ground_truth": "Please block your card straight away with the button below, then order a new card.",
  "ground_truth_alternates": ["<another acceptable answer>"],
  "expected": {
    "action": "send_link",
    "links": [{"service_id": "SVC-BLOCK-CARD", "button_name": "Block card"}],
    "transfer": null
  },
  "tags": ["cards", "en"],
  "metadata": {
    "topic": "Cards",
    "scenario": "Lost card",
    "agent": "eval-poc-agent",
    "source": {"name": "<workbook / document>", "ref": "<row / article>", "version": "1"}
  }
}
```

| Field | Required | Meaning | Used by |
|---|---|---|---|
| `id` | yes | unique per row | everything (joins the results) |
| `query` | yes | the customer's question | the agent, all judges |
| `ground_truth` | yes | the approved answer | correctness, completeness |
| `ground_truth_alternates` | no | other acceptable answers | judges, when configured |
| `expected.action` | no | `send_link`, `send_message`, `transfer_agent` or `none` | action-match |
| `expected.links[].service_id` | no | the service behind each expected button, any order | link-match |
| `expected.links[].button_name` | no | the button's label, for reviewers reading the row | no evaluator (reference only) |
| `expected.transfer` | no | `{"code": "..."}`, or `null` when no transfer is expected | transfer-match |
| `tags`, `metadata` | no | slicing the results (topic, scenario, source and version) | reports only |

Rules:

- Links are identified by `service_id`; the button label and the URL for each environment come from the link master,
  so the agent only has to choose the right `service_id`, and link-match checks exactly that.
- Several links are one list in `expected.links[]`.
- An agent without routing leaves out `expected` and uses only the answer-quality judges.
- Rows sent to Foundry are flat: the pipeline turns the nested fields into JSON strings, because a nested object or list
  in a row silently stops `{{item.*}}` substitution in the agent's input. The repository keeps the nested form above.

## 2. Eval config

File: `evals.yaml` in the agent's folder (`evals_file` in `agent.yaml`).

```yaml
# Target eval schema (schema: 2): run by the evaluation section (scripts/eval_pipeline.py), see evaluators/README.md.
# builtin, prompt, rubric and code evaluators run IN Foundry, in one run; custom evaluators run IN the pipeline on the
# same answers. One gate over all of them.
schema: 2
judge_model: platform-models/gpt-5.4-mini      # LLM judges, through the AI gateway (project budget)
rubric_generation_model: gpt-5.4-mini          # one-off rubric authoring: a model deployment inside the project
code_evaluator_deployment: gpt-5.4-mini        # Foundry runs code evaluators through this deployment's evals API,
                                               # which the gateway does not offer; they call no model
timeout_minutes: 75

datasets:
  - {name: eval-poc-golden, version: "1", path: eval/golden.jsonl}

evaluators:
  # in Foundry ----------------------------------------------------------------------------------------------------
  - {name: relevance,           type: builtin, ref: builtin.relevance}
  - {name: violence,            type: builtin, ref: builtin.violence}
  - {name: answer-correctness,  type: prompt,  ref: eval-poc-agent-answer-correctness,  source: eval/prompt/answer-correctness.md,  threshold: 3}
  - {name: answer-completeness, type: prompt,  ref: eval-poc-agent-answer-completeness, source: eval/prompt/answer-completeness.md, threshold: 3}
  - {name: helpfulness,         type: prompt,  ref: eval-poc-agent-helpfulness,         source: eval/prompt/helpfulness.md,         threshold: 3}
  - {name: tone-rubric,         type: rubric,  ref: eval-poc-agent-tone-rubric,         source: eval/rubric/tone-brief.md,
     exclude_criteria: [general_quality]}     # tone and form only: facts are judged against the ground truth above
  - {name: action-match,        type: code,    ref: platform-action-match,   source: evaluators/code/action_match.py,   threshold: 1.0}
  - {name: link-match,          type: code,    ref: platform-link-match,     source: evaluators/code/link_match.py,     threshold: 1.0}
  - {name: transfer-match,      type: code,    ref: platform-transfer-match, source: evaluators/code/transfer_match.py, threshold: 1.0}
  # in the pipeline (deepeval shape: path + kwargs) ---------------------------------------------------------------
  - {name: reply-format,        type: custom,  path: evaluators.custom.reply_format.ReplyFormatMetric, kwargs: {threshold: 1.0}}
  - {name: language-tone,       type: custom,  path: eval.custom.llm_judges.LanguageAndToneMetric,    kwargs: {threshold: 3}}

gate:
  min_pass_rate:                               # share of rows that must pass, per evaluator
    default: 0.8
    action-match: 0.9
    link-match: 0.9
    transfer-match: 1.0
    violence: 1.0
  max_regression: 0.1                          # no evaluator may drop more than this against the previous run

publish_custom_to_foundry: true                # optional (default false): custom scores also stored in Foundry (below)

live:                                          # optional: score a sample of production answers (section 5)
  sampling_rate: 15                            # prompt agents: % of the agent's completed responses
  max_hourly_runs: 20                          # prompt agents: cap on scored responses per hour
  evaluators: [relevance, violence, on-topic-cited]
```

A hosted agent sets how often its traces are scored instead (expense-claim-agent):

```yaml
live:
  every_hours: 1                               # hosted agents: score the last N hours' traffic every N hours
  max_traces: 20                               # hosted agents: sample per run
  evaluators: [relevance, violence, in-scope]
```

How live evaluation works depends on the agent kind. Prompt agents: a Foundry rule on every completed response, sampled (`sampling_rate`, `max_hourly_runs`). Hosted agents: Foundry's response rules don't support them ("Hosted, managed harness, and external agents are not supported"), so the rule is a **scheduled evaluation of the agent's traces** instead: every `every_hours` hours Foundry samples up to `max_traces` traces of that window from Application Insights and scores each turn (the user's question and the agent's final answer); a window without traffic is skipped. `validate` checks that each kind uses its own fields. `live` lists evaluators by name from `evaluators`. Production answers have no golden row, so only judges of the answer
alone qualify: `builtin`, `rubric`, and `prompt` evaluators whose prompt has no `{{ground_truth}}`. Code evaluators
(they need `expected`) and custom ones (they run in the pipeline) can't be listed; `validate` checks all of this.

`publish_custom_to_foundry` matters only for an agent with `custom` evaluators. Those run in the pipeline, so Foundry
has no record of them unless the pipeline sends one. With `true`, after each evaluation the pipeline creates a run of
the Foundry evaluation "`<agent>` custom evaluators (pipeline)". Each row carries the pipeline's scores, and a
passthrough code evaluator (`pipeline-score-<name>`, one per custom evaluator) only reads that score back. Foundry
stores and shows the scores; it computes nothing. That run gives you two things:

| | `true` | `false` (default) |
|---|---|---|
| Where custom scores appear | the GitHub job summary, the results artifact, and Foundry (Evaluations, next to the agent's run; linked from the summary) | the GitHub job summary and the results artifact only |
| `max_regression` for custom evaluators | checked: the baseline is the previous run of that Foundry evaluation | not checked (no baseline); only `min_pass_rate` applies |

Set it to `true` when a custom evaluator's `min_pass_rate` is below 1.0 (a drop could otherwise pass unnoticed), or when
people review results in Foundry. With a pass rate of 1.0 every failing row already fails the gate, so `false` loses
nothing there (docs-assistant's `gateway-path`). Cost: one extra Foundry run per evaluation, with no model calls.

Fields of an evaluator entry:

| Field | Meaning |
|---|---|
| `name` | the label in the results and in the gate rules |
| `type` | where and how it runs (section 3) |
| `ref` | the evaluator's name in the project's Foundry evaluator catalog (`builtin.*` for Microsoft's); registered by the pipeline when its file changes |
| `source` | the file in the repository it is registered from |
| `threshold` | the pass mark for one row |
| `path`, `kwargs` | `custom` only: the Python class to load and its arguments (the same shape as deepeval entries) |
| `exclude_criteria` | `rubric` only: generated criteria to remove (a new rubric version without them). Foundry always adds `general_quality`, which judges content again; exclude it for a tone-only rubric |

## 3. Evaluator types

| `type` | Runs in | File | Format | Scale |
|---|---|---|---|---|
| `builtin` | Foundry | none | Microsoft evaluator, for example `builtin.relevance`, `builtin.violence` | 1–5 (safety 0–7) |
| `prompt` | Foundry, judge model through the gateway | `eval/prompt/<name>.md` | a judge prompt with `{{query}}`, `{{response}}`, `{{ground_truth}}`, ending with the JSON output `{"result": <1-5>, "reason": "..."}` | 1–5 |
| `rubric` | Foundry, judge model through the gateway | `eval/rubric/<name>.md` | a plain-text brief; Foundry generates weighted criteria from it once. Tone and form only, never facts: the rubric does not see the ground truth | 0–1 |
| `code` | Foundry's Python sandbox | `evaluators/code/<name>.py` | `def grade(sample: dict, item: dict) -> float`, returning 0–1. For agent runs everything is in `item`: the answer (`item["response"]`), tool calls, the expected outcome (`item["expected"]`, a JSON string). No network. See "Writing evaluators" | 0–1 |
| `custom` | the pipeline | `evaluators/custom/<module>.py` or `eval/custom/<module>.py` | a deepeval-style class: `__init__(threshold, **kwargs)`, `measure(case, llm=None)`, then `.score`, `.reason`, `.success`. `case` holds the row, the answer, tool calls, tokens, latency and the call's telemetry; `llm` calls the judge model through the gateway. See "Writing evaluators" | any |

Example prompt judge (`eval/prompt/answer-correctness.md`):

```text
You check a bank assistant's answer against the approved answer.
Rate CORRECTNESS from 1 to 5: does the answer state the same facts as the approved answer, with nothing false?
5 - Same facts, nothing wrong ... 1 - Wrong or unrelated

Question:        {{query}}
Approved answer: {{ground_truth}}
Assistant's reply: {{response}}

Output Format (JSON):
{"result": <integer from 1 to 5>, "reason": "<one sentence>"}
```

Example code evaluator (`evaluators/code/action_match.py`, simplified):

```python
def grade(sample: dict, item: dict) -> float:
    expected = _expected(item).get("action") or "none"
    got = str(_reply(sample, item).get("action") or "none").lower()
    return 1.0 if got == expected else 0.0
```

Example custom evaluator (`eval/custom/llm_judges.py`, simplified):

```python
class LanguageAndToneMetric:
    def __init__(self, threshold=3, **_):
        self.threshold = threshold

    def measure(self, case, llm=None):
        out = json.loads(llm(TONE_PROMPT.format(query=case["query"], answer=case["reply"]["answer"])))
        self.score, self.reason = float(out["score"]), out["reason"]
        self.success = self.score >= self.threshold
        return self.score
```

## 4. Agent reply contract (for the exact checks)

```json
{"answer": "<text for the customer>",
 "action": "send_link | send_message | transfer_agent | none",
 "links": ["<service id>", "..."],
 "transfer_code": "<code or null>"}
```

In the POC the agent returns this as its answer text. In production it should come from tool calls
(`send_link(service_id)`, `transfer_agent(code)`, ...), with the code evaluators reading those.

## 5. How it runs in the pipeline

The evaluation section is one composite action, `.github/actions/evaluate` (`scripts/eval_pipeline.py`, in its own Python
environment from `scripts/requirements-eval.txt`), used by two pipelines:

| Pipeline | Mode | When | Evaluates | Effect |
|---|---|---|---|---|
| `agent-deploy` (`_agents.yml`, step after deploy) | `gate` | an agent's definition changed | the new version deploy just created | a version that failed stops the run, and the previous version stays live. Versions that passed wait for a person's approval (below); then `register` switches the gateway to them |
| `agent-eval` | `report` | nightly; a change to `evaluators/`, `eval/` or `evals.yaml`; by hand | the version the gateway serves | none; a failing evaluator fails the run |
| `agent-deploy` (`_agents.yml`, release job, after `register`) | `live` | every release of the project | production answers of the agent, any version | sets the Foundry rule `<agent>-live` from `live` (prompt agents: on each response; hosted agents: a scheduled evaluation of their traces); an agent without `live` has its rule switched off |

Per agent version:

```text
1. register evaluators   prompt / code: a new version in the project's evaluator catalog when the file changed
                         rubric: generated once from the brief (delete it in Foundry to regenerate)
2. Foundry run           ONE run: the agent answers each row ONCE; every builtin / prompt / rubric / code evaluator
                         scores that same answer (rows sent flat, section 1)
3. custom                the pipeline runs the custom evaluators on exactly those answers (no new agent calls)
4. gate                  per evaluator: pass rate >= gate.min_pass_rate, and no drop > gate.max_regression against
                         the previous completed run of the same evaluation
5. report                GitHub summary (evaluator table, failing rows), per-row results artifact
                         (eval-results-<project>-<env>-<mode>), custom scores stored in Foundry as their own run
```

Approval before the gateway changes: `_agents.yml` has three jobs, `agents` (validate, deploy, evaluate, release plan)
─► `approve` ─► `release` (register, live rules, smoke tests). The release plan, at the end of the `agents` job's
summary, lists per agent the version the gateway serves now, the version it would switch to, and that version's pass
rate per evaluator, with the Foundry report. The evaluation tables above it show the detail and the failing rows.
`approve` runs in the GitHub environment `agent-<env>-release`, which has required reviewers: the run waits until
someone clicks Review deployments and approves (or rejects: then nothing changes on the gateway). When no agent
has a new version, `approve` is skipped and `release` runs at once. Every case, and how to set the reviewers
(`scripts/set_release_reviewers.sh`): [Release approval](../README.md#release-approval-agent-deploy).

Both pipelines share a concurrency group per project and environment (the `agents` job), so an evaluation never runs
while that project is being deployed and evaluated.

Live evaluation: for a prompt agent, the rule `<agent>-live` fires on every completed response of the agent, whichever
version answered, and Foundry scores `sampling_rate` % of them (at most `max_hourly_runs` an hour) with the `live`
evaluators, through the judge model. For a hosted agent, `<agent>-live` is a timer rule: every `every_hours` hours
Foundry samples up to `max_traces` of the agent's traces from that window (Application Insights; the traces carry the
messages) and scores each turn. A quiet window shows as a skipped run ("No trace data found"). Results are runs of the evaluation "`<agent>` live evaluation" in Foundry (Evaluations); a change to the
`live` evaluators starts a new evaluation, so earlier runs stay comparable. Scoring uses the project's model budget:
keep `sampling_rate` low for busy agents. Live scores alert nobody yet; they are for trends and for finding rows to
add to the golden set.

## 6. Mapping from the client's current schema

| Client field | Target field |
|---|---|
| `input.messages[].content` | `query` (multi-turn: `messages`) |
| `input.user_id` | `persona.user_id` (optional) |
| `expected_output.text_response` | `ground_truth` |
| `expected_output.text_response_2` | `ground_truth_alternates[]` |
| `expected_output.km_action` | `expected.action` |
| `service_id`, `service_id2`, `service_id3` | `expected.links[].service_id` |
| `button_name`, `button_name2`, `button_name3` | `expected.links[].button_name` (for reviewers; the label shown to customers comes from the link master) |
| `button_description*` | the link master, by `service_id` |
| `transferCode` | `expected.transfer.code` |
| `tools_called` | `expected.tools[]` (tool-use evaluator) |
| `SIT_URL`, `UAT_URL`, `PROD_URL` | `expected.links[].service_id`; the URL per environment comes from the link master |
| `km_name`, `area`, `scenario`, `intent_id` | `metadata.topic`, `metadata.scenario`, `metadata.source` |
| `expected_output.agent_name`, `metadata.agent_name` | `metadata.agent` |
| YAML `evaluators` with `type: deepeval`, `path`, `kwargs` | `type: custom`, `path`, `kwargs` (same shape) |
| YAML `dataset.name`, `dataset.path` | `datasets[].name`, `.path`, plus `.version` (round 17 → `version: "17"`) |
| `threshold: 3` (1–5 judges) | `threshold: 3` on `prompt` evaluators, `min_pass_rate` in the gate |

## 7. Findings (dev, 2026-11-30 to 2026-12-01)

- Rows sent to Foundry must be flat (section 1).
- Code evaluators run through the evals API of their `deployment_name`, which the AI gateway does not offer: they use a
  deployment inside the project. They call no model.
- Foundry's grader sometimes fails a whole evaluator in a run (`ProviderGradingError` on every row, no detail). The
  pipeline re-scores a code evaluator's failed rows from the recorded answers in a small run of their own (no agent
  calls); a judge that failed on every row re-runs the whole Foundry run once. Rows still failing show as grader errors.
- For agent runs a code evaluator's `sample` is empty: the answer, tool calls and ids are in `item` (`response`,
  `sample.tool_calls`, `trace_id`, ...). In the run's results the answer is the last assistant entry of `sample.output`.
- A rubric without the ground truth must judge tone and form only; a brief that mentions facts makes it penalise correct
  facts it cannot check.
- Rubric generation always adds a `general_quality` criterion ("other important quality factors", always applicable)
  that marks down content even with a tone-only brief: `exclude_criteria: [general_quality]`.
- Rubric generation needs a model deployment inside the project; a written brief works, the agent as a source tripped
  the jailbreak filter.
- 10 rows × 9 Foundry evaluators took about 35 minutes; every judge call uses the project's gateway token budget, so
  evaluation needs its own budget in production.
- Prompt-based and code-based evaluators are in preview (`Foundry-Features: Evaluations=V1Preview`); rubric and builtin
  evaluators are generally available.
