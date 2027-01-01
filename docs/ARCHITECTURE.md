# Architecture

A map of this repository, so you don't have to explore it. `README.md` holds the detail.

## Folders

| Path | What it is |
|---|---|
| `projects/<p>/project.yaml` | the project: Foundry project, gateway path, limits, allowed models, tools it uses |
| `projects/<p>/agents/<a>/` | an agent: `agent.yaml`, instructions, `evals.yaml`, `eval/`, `tests.yaml`, `docs.md` |
| `projects/<p>/agents/<a>/src/`, `env/<env>.env` | hosted agents only: container code and its settings (no secrets) |
| `projects/<p>/tools/<t>/` | a tool (MCP server) the project owns |
| `projects/<p>/skills/<s>/`, `toolboxes/<t>.yaml` | skills, and the toolboxes that serve them to agents |
| `onboarding/terraform/` | stack per project: Foundry project, model API, token share, connections |
| `tool-deploy/terraform/` | stack per tool: gateway API, kill switch, registry entry |
| `templates/` | APIM policies for agents and projects; shared PII patterns |
| `evaluators/` | shared evaluators: `code/`, `custom/`, `prompt/` |
| `scripts/` | the pipeline logic |
| `.github/workflows/` | pipelines; files starting with `_` are reusable units |
| `demo/`, `postman/` | demos for calling agents through the gateway |

Projects: `models-demo` (sample agents), `platform-eval` (platform model evaluation, no agents), `tpl-test` (agent
templates under test).

## Entry points

| Workflow | Starts on | Does | Main script |
|---|---|---|---|
| `ci` | pull request, merge | offline checks | `agent_pipeline.py validate` |
| `tool-deploy` | merge, tag, by hand | publish tools (`_tool.yml`) | `tool_smoke.py` |
| `use-case-onboarding` | merge, tag, by hand | set up projects (`_project.yml`) | `model_smoke.py` |
| `agent-deploy` | merge, tag, by hand | release agents (`_agents.yml`) | `agent_pipeline.py`, `eval_pipeline.py` |
| `skills-release` | merge, tag, daily check, by hand | release skills and toolboxes (`_skills.yml`) | `skills_pipeline.py` |
| `agent-eval` | nightly, evaluation changes | score the served versions | `eval_pipeline.py report` |
| `model-adoption` | daily, by hand | propose moving projects to a validated model, or off a retiring one | `model_adoption.py` |
| `kill-switch` | by hand | suspend or reactivate an agent or tool | `kill_switch.py` |
| `separation-of-duties` | pull request | independent approval check | `approval_check.py` |

`pipeline_plan.py` decides what each pipeline deploys; `wait_for_runs.py` keeps the order between pipelines.

## Data flow

**Agent release**

```
merge -> deploy: new Foundry version for each changed agent
      -> evaluation gate (every evaluator at its pass mark)
      -> reviewer approves in the GitHub environment agent-<env>-release
      -> register: gateway pinned to exactly the evaluated versions
      -> smoke tests through the gateway
```

A failed evaluation or a rejected approval leaves the previous version served.

**At run time**

```
caller -> /ai/<project>/<agent> in APIM -> caller check, kill switches, limits -> Foundry agent (pinned version)
       -> /models/<project> in APIM -> model deployment
       -> /tools/<project>/<tool>/mcp in APIM -> tool
```

**State:** APIM and Foundry hold the state of agents and skills. Onboarding and tools use Terraform state, one file per
project or tool.

**Contract with `ai-gateway`:** the model registry (named values `model-meta-<model>`) and the policy fragments, both
read from APIM.

## What a merge deploys

| Changed | Pipeline |
|---|---|
| `projects/<p>/tools/`, `tool-deploy/` | `tool-deploy` |
| `projects/<p>/project.yaml`, `onboarding/` | `use-case-onboarding`; `project.yaml` also starts `agent-deploy` |
| `projects/<p>/skills/`, `projects/<p>/toolboxes/` | `skills-release` |
| the rest of `projects/<p>/`, `templates/` | `agent-deploy` |

Changing `onboarding/`, `tool-deploy/` or `templates/` redeploys every project. For one commit the order is tools,
onboarding, agents; agents also wait for skills. Tags `v*` go on to uat and prd after approval, for the stages in the
repository variable `PLATFORM_ENVIRONMENTS`.

## Build and test

The offline checks are in `CLAUDE.md`. CI only compiles hosted Python agents and doesn't run the Go agents' tests, so
run those yourself in the agent's `src/`:

```bash
go test ./...
go test -run TestName ./foundryhost
```

Deploy, evaluate and smoke commands need Azure and the environment's GitHub variables: `README.md`, "Run locally".
