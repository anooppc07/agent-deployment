# Agent deployment (project repository)

Onboards use cases onto the AI platform and deploys their agents. Each project gets **its own Microsoft Foundry
project** and governed access to platform models (use-case onboarding); then its agents are deployed, gated by a
Foundry evaluation, and published on the AI gateway (Azure API Management) with documentation in the Developer Portal.

The platform itself lives in the gateway repository, **[ai-gateway](https://github.com/DeepuMM/ai-gateway)**: the
gateway, model hosting, and the shared gateway policy that every project uses (kill switches, content safety,
routing, limits). See its README for the APIM structure, the policy fragments and how the kill switches work.

## Pipelines

Four pipelines, one per kind of deployment, each its own GitHub Actions workflow and its own run. All sign in to
Azure with GitHub OIDC (no secrets).

| Pipeline | Deploys | Unit (one item, one environment) | GitHub environment | Terraform state |
|---|---|---|---|---|
| **tool-deploy** | each changed project-owned tool on the gateway (API `tools/<project>/<tool>/mcp`, access per calling agent (role `tool.<project>.<tool>`), `shared_with`, kill switch, registry entry), then the tool tests: another identity refused, the owner's tests and misuse tests. See [Tools](#tools-project-owned-mcp-servers) | `_tool.yml` | `model-<env>` | `tool-<project>-<tool>-<env>.tfstate` |
| **use-case-onboarding** | each project whose `project.yaml` changed: the Foundry project, its model API (limits, content safety), its allocation, the AI Gateway connection, a connection per tool in `tools.use`; then a temporary agent answers through each model, another identity is refused, and the Developer Portal is published | `_project.yml` | `model-<env>` | `ai-gateway-model-access-<project>-<env>.tfstate` |
| **agent-deploy** | each project with agent changes: validate; new Foundry versions for changed agents (hosted: image built in the environment's registry); **evaluation gate** (every evaluator at `min_pass_rate`, else the gateway keeps the previous version); **approval** of the new versions with their scores (environment `agent-<env>-release`); register the agent API `ai/<project>` pinned to the evaluated versions, kill switches (a released version re-enables its agent), each agent's registry entry `agent-meta-<agent>` (who may invoke it), product (and lists the agent roles callers need); Developer Portal; smoke tests through the gateway with each agent's access checks (and the wrong credentials refused) | `_agents.yml` | `agent-<env>`, `agent-<env>-release` (approval) | none (APIM and Foundry are the record) |
| **skills-release** | each project whose skills or toolboxes changed: validate, security scan, script tests; changed skills published as new versions (not the default) and tested through a candidate toolbox version; **approval** with the release plan (environment `agent-<env>-release`); the candidates become the defaults; integrity check (Foundry serves exactly what Git has). Also rollback and a daily integrity check. See [Skills (PromptOps)](#skills-promptops) | `_skills.yml` | `agent-<env>`, `agent-<env>-release` (approval) | none (Foundry is the record) |
| `ci` | checks on every pull request and merge, no Azure: every APIM policy template starts each section with `<base />` ([APIM policies](#apim-policies-base-first)), every definition valid (skills: also the security scan and script tests), hosted agents compile, Terraform plan tests | — | — | — |

Every pipeline has the same shape: `plan ─► (wait ─►) dev ─► uat ─► prd`, one box per tool or project in each stage.

```
.github/workflows/
  tool-deploy.yml            plan ─► dev ─► uat ─► prd                         (dev / deploy models-demo/ms-learn)
  use-case-onboarding.yml    plan ─► wait for tool-deploy ─► dev ─► uat ─► prd  (dev / onboard models-demo)
  agent-deploy.yml           plan ─► wait for both ─► dev ─► uat ─► prd         (dev / release agents models-demo)
  skills-release.yml         plan ─► dev ─► uat ─► prd                         (dev / release skills proj-default)
  agent-eval.yml             nightly and on evaluation changes: evaluation report of the served versions
  kill-switch.yml            manual: suspend or reactivate an agent or tool on the gateway, or list the switches
  ci.yml
  _tool.yml, _project.yml, _agents.yml, _skills.yml     the units (shared templates)
.github/actions/setup, tf-init             shared steps (Python, Terraform, Azure sign-in, state backend)
```

### Triggers

| Event | tool-deploy | use-case-onboarding | agent-deploy | skills-release |
|---|---|---|---|---|
| pull request | plans for the changed tools | plans for the changed projects | validation of the changed projects | validation, security scan and script tests of the changed projects |
| merge to `main` | dev: `projects/<p>/tools/<t>/**` (all tools when `tool-deploy/` changed) | dev: `projects/<p>/project.yaml` (all projects when `onboarding/` changed) | dev: anything else under `projects/<p>/` except `tools/`, `skills/`, `toolboxes/` (all projects when `templates/` changed) | dev: `projects/<p>/skills/**`, `projects/<p>/toolboxes/**` (all projects with skills when `scripts/skills_pipeline.py` changed) |
| release tag `v*` | everything: dev, then uat, then prd | everything: dev, uat, prd | everything: dev, uat, prd | every project with skills: dev, uat, prd |
| manual run | everything, dev | everything, dev | everything, dev | release (every project with skills, or one), rollback, or check; dev |
| schedule | — | — | — | daily integrity check, dev (from `main` only) |

`plan` (`scripts/pipeline_plan.py`) lists, per environment, what to deploy: every stage the platform offers
(`PLATFORM_ENVIRONMENTS`), minus any a project leaves out with `environments:` in its `project.yaml`.

### What one merge starts

One push to `main` starts **at most one run of each pipeline**, never one run per project. Inside a run, each stage
is a **matrix with one box per changed item**: per project for use-case-onboarding and agent-deploy, per tool for
tool-deploy. The boxes of a stage run one at a time (`max-parallel: 1`, so APIM and the Developer Portal are never
written by two at once) and independently (`fail-fast: false`: one project failing doesn't stop the others; the
next stage starts only if every box succeeded).

| The merge changes | tool-deploy | use-case-onboarding | agent-deploy | skills-release |
|---|---|---|---|---|
| `projects/a/agents/x/instructions.md` | — | — | 1 run: dev [a] | — |
| `projects/a/agents/**` and `projects/b/agents/**` | — | — | 1 run: dev [a, b] | — |
| `projects/a/project.yaml` | — | 1 run: dev [a] | 1 run: dev [a], after onboarding | — |
| `projects/a/project.yaml` and `projects/b/project.yaml` | — | 1 run: dev [a, b] | 1 run: dev [a, b], after onboarding | — |
| `projects/a/tools/t/tool.yaml` | 1 run: dev [a/t] | — | — | — |
| `projects/a/tools/t/**`, `projects/a/project.yaml` (`tools.use`) and `projects/a/agents/**` | 1 run: dev [a/t] | 1 run: dev [a], after tool-deploy | 1 run: dev [a], after both | — |
| `onboarding/terraform/**` | — | 1 run: dev [every project] | — | — |
| `templates/**` | — | — | 1 run: dev [every project] | — |
| `tool-deploy/**` or `scripts/tool_smoke.py` | 1 run: dev [every tool] | — | — | — |
| `README.md`, `scripts/agent_pipeline.py` | — | — | — (only `ci`) | — |
| `projects/a/skills/s/**` or `projects/a/toolboxes/t.yaml` | — | — | — | 1 run: dev [a] |
| `scripts/skills_pipeline.py` | — | — | — | 1 run: dev [every project with skills] |
| release tag `v1.2.0` | 1 run: dev, uat, prd [every tool] | 1 run: dev, uat, prd [every project] | 1 run: dev, uat, prd [every project] | 1 run: dev, uat, prd [every project with skills] |

`[...]` is the matrix of the dev stage; uat and prd have the same shape on a release tag, limited to projects that
list them. A change to `project.yaml` re-onboards **and** re-releases the project's agents (agent-deploy also
watches `project.yaml`: limits, gateway path and docs live there); agent versions are only created for agents whose
definition changed.

### Order between the pipelines

A merge that changes a tool, a `project.yaml` and an agent starts all three pipelines at once. They still deploy in
order, **tool-deploy ─► use-case-onboarding ─► agent-deploy**: onboarding starts with a `wait` job that waits for this
commit's tool-deploy run, and agent-deploy waits for both (`scripts/wait_for_runs.py`). A pipeline waits only for runs
the commit actually triggered, and stops if one of them failed, so a project's connections always exist before its
agents are deployed and a tool is published before projects connect to it. Inside a pipeline the order is set by
`needs` (dev ─► uat ─► prd), never by matrix order; the matrix only fans out over tools or projects of one stage.

agent-deploy also waits for this commit's skills-release run, when the commit triggered one, so an agent is evaluated
with the skills the same commit releases ([Agents on toolboxes](#agents-on-toolboxes)).

**When a run stops, nothing has changed yet** if it stops in a plan: a model isn't registered or has no capacity left,
a tool isn't published or isn't shared with the project, a shared fragment is missing on the gateway, names collide,
content safety is looser than the platform, or a definition is invalid. Later failures (Azure refuses a change, an
evaluation or a test fails) leave the previous agent versions served. So does a rejected release approval: the new
versions stay in Foundry, unserved, and the next run asks again for any that still differ from what the gateway serves.

### Stages and promotion

Three stages, in promotion order: **dev → uat → prd**. Which of them run is set in one place, the **repository
variable `PLATFORM_ENVIRONMENTS`** (comma-separated; today `dev`). Every project deploys to every stage the variable lists, so
turning uat and prd on later is one variable change (`dev,uat,prd`), not an edit to every project.

A project normally says nothing about environments. Only to hold one back, `project.yaml` can **restrict** the
stages (it can leave stages out, never add one the platform doesn't offer):

```yaml
environments: [dev]                        # optional: e.g. a new project not ready for uat and prd yet
```

| Stage | Runs on | Approval | GitHub environments |
|---|---|---|---|
| **dev** | every merge to `main`, manual runs, release tags | agent-deploy: before the gateway switches to a new agent version | `model-dev`, `agent-dev`, `agent-dev-release` |
| **uat** | release tags `v*`, after the pipeline's dev stage for that commit succeeded | required reviewers; agent releases also `agent-uat-release` | `model-uat`, `agent-uat`, `agent-uat-release` |
| **prd** | release tags `v*`, after uat succeeded | required reviewers; agent releases also `agent-prd-release` | `model-prd`, `agent-prd`, `agent-prd-release` |

- A tag promotes **exactly the tagged commit**: each pipeline runs dev, then uat after approval, then prd after
  approval, and the pipelines keep their order (agent-deploy waits for onboarding, which waits for tool-deploy).
  Every box of a stage must succeed before the next stage starts.
- Approval is GitHub's environment protection: each job of uat and prd waits until a reviewer approves it in the
  run (Actions > the run > Review deployments).
- skills-release asks for approval in the same environment, `agent-<env>-release`, before candidate skill versions
  become the defaults (see [Skills (PromptOps)](#skills-promptops)).
- agent-deploy also asks for approval **after evaluation, before the gateway changes**, in every stage: its `approve`
  job runs in `agent-<env>-release` (required reviewers) when a new agent version passed evaluation. Without a new
  version nothing is asked; see [Release approval](#release-approval-agent-deploy).
- In uat and prd, `agent-uat` and `agent-prd` also have required reviewers, and agent-deploy's `agents` and `release`
  jobs both run in them, so a release there is asked three times. When uat and prd go live, remove the reviewers of
  `agent-<env>` and keep only `agent-<env>-release` (the approval that comes with the scores).
- Each environment has its own gateway, registry, kill switches, Foundry account and Terraform state, so a stage
  can't affect another. Agents are evaluated again in each environment (Foundry versions belong to an account), and
  tools are published in an environment before projects there connect to them.
- **Today** `PLATFORM_ENVIRONMENTS` is `dev`. uat and prd exist as GitHub environments (with approval), with the same
  coordinates as dev until their own resources exist; add them to the variable once they do.

### Release approval (agent-deploy)

`_agents.yml` releases one project in one environment in three jobs:

```
agents ─────────────────────────► approve ────────────────► release
validate, deploy (new Foundry      waits for a reviewer        register (the project API pinned to the approved
versions), evaluation gate,        (GitHub environment          versions, kill switches, product, Developer Portal),
release plan                       agent-<env>-release)         live evaluation rules, smoke tests through the gateway
```

| Case | What happens |
|---|---|
| A new version fails evaluation | the `agents` job fails; no approval is asked; the gateway keeps the previous version |
| New versions pass evaluation | `approve` waits. A reviewer opens the run (Actions > the run > **Review deployments**), reads the release plan and approves: `release` switches the gateway |
| The reviewer rejects (or nobody answers in 30 days) | `release` doesn't run; the gateway keeps the previous versions; the new versions stay in Foundry, unserved |
| No agent has a new version | `approve` is skipped; `release` runs at once (the API, portal and smoke tests are refreshed with the versions already live) |
| Pull request (`plan_only`) | `agents` validates only; `approve` and `release` don't run |

**What the reviewer sees.** The `agents` job's summary (on the run page) ends with the **release plan** (`agent_pipeline.py
release-plan`): per agent, the version the gateway serves now, the version it would switch to, that version's pass
rate per evaluator and its Foundry report. Above it are the evaluation tables: each evaluator's pass rate, the pass
mark, the baseline (previous run) and result, and the rows that failed. The per-row results are the run's artifact
`eval-results-<project>-<env>-gate`.

**What the release switches to.** Exactly the versions that were evaluated: the `agents` job hands its state
(`.pipeline/<project>-versions.json`, `-evals.json`) to `release` as the artifact `release-state-<project>-<env>`, and
`register` refuses a new version without a passing evaluation from the same run.

**Set up per environment** (repository admin; before the first run there, otherwise GitHub creates the environment
without reviewers and releases go through unapproved):

```bash
scripts/set_release_reviewers.sh dev <github user> [<org>/<team> ...]
```

`agent-<env>-release` holds no variables and no federated credential: the `approve` job doesn't sign in to Azure.
Any one reviewer approves; the person who started the run may approve it.

**Things to know.** agent-deploy releases one project at a time, so while one project waits for approval the next
project of that stage waits too. The `release` job has its own concurrency group (`agents-release-<project>-<env>`),
so a later run can deploy and evaluate while an earlier one waits for approval; each releases the versions it
evaluated, and a later approval wins.

### Environment settings: GitHub variables

Nothing about an environment is kept in this repository. Each GitHub environment holds its coordinates as
**variables** (not secrets); the jobs pass them to Terraform (`TF_VAR_*`) and to the scripts
(`scripts/platform_env.py`). Both GitHub environments of an environment (`model-<env>`, `agent-<env>`) carry the same
set, written by `scripts/set_github_environment.sh <env> KEY=VALUE ...`:

| Variable | Meaning | dev (uat and prd: the same, for now) |
|---|---|---|
| `AZURE_CLIENT_ID` | pipeline identity (set per GitHub environment, with its federated credential) | `id-promptops-pipeline` |
| `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID` | sign-in | the platform tenant, `scbx-testing` |
| `APIM_SUBSCRIPTION_ID`, `APIM_RESOURCE_GROUP`, `APIM_NAME` | the AI gateway | `apim-agents-3471ad` |
| `MODELS_PRODUCT` | product of model and tool APIs | `platform-models` |
| `FOUNDRY_SUBSCRIPTION_ID`, `FOUNDRY_RESOURCE_GROUP`, `FOUNDRY_ACCOUNT` | the agent Foundry account | `az-aif-tst-model-npr-01` |
| `TF_STATE_RESOURCE_GROUP`, `TF_STATE_STORAGE_ACCOUNT`, `TF_STATE_CONTAINER` | Terraform state | `stscbxtf3471ad5a` / `tfstate` |
| `PORTAL_ANONYMOUS` | `true`: products visible in the portal without sign-in | `false` |
| `ACR_NAME` (`agent-<env>`) | container registry for hosted agents' images | `acrscbx3471ad` |
| `AGENTS_APP_ID` | client ID of the gateway's agent app (Entra; ai-gateway `scripts/setup_agents_app.py`): agent roles, callers' token scope `<AGENTS_APP_ID>/.default` | `AI Gateway Agents (dev)` |

Repository variable (not per environment): **`PLATFORM_ENVIRONMENTS`**, the stages the platform offers, in promotion
order (`dev`; later `dev,uat,prd`). See [Stages and promotion](#stages-and-promotion).

Derived, not set: the gateway URL `https://<APIM_NAME>.azure-api.net`, a Foundry project's URL
`https://<FOUNDRY_ACCOUNT>.services.ai.azure.com/api/projects/<foundry.project>`, an agent's base URL
`<gateway URL>/ai/<project>/<agent>/`, a project's model API `<gateway URL>/models/<project>`, a tool's endpoint
`<gateway URL>/tools/<owner>/<tool>/mcp`.

### Permissions

The pipeline identity (one per environment) needs:

| Role | Scope | For |
|---|---|---|
| **Foundry Project Manager** (or Contributor) | the agent Foundry account | create the Foundry project and its connections (onboarding; temporary connection in tool tests) |
| **Foundry User** | the agent Foundry account | agent versions, evaluation runs, the smoke-test agent (onboarding, tool tests, agents); skill and toolbox versions, their defaults, the toolbox MCP endpoints (skills-release) |
| **API Management Service Contributor** | the APIM instance | model, tool and agent APIs, named values, products, portal |
| Role **`agents.all`** | the gateway's agent app (Entra) | smoke tests call every agent. Assigned once per environment by ai-gateway `scripts/setup_agents_app.py`. The pipeline has **no Entra rights**: agent roles are created by an owner of the agent app (`roles`, below) |
| **Storage Blob Data Contributor** | the Terraform state container | onboarding and tool state |
| Federated credential | the identity, trusting `repo:<owner>@<id>/agent-deployment@<id>:environment:<env>` | GitHub OIDC sign-in |

Set up by the gateway repository, not here: APIM's managed identity (system-assigned, or the user-assigned one in the gateway's `APIM_IDENTITY_CLIENT_ID`) has **Foundry User** on the agent account (so the
gateway can call the agents) and the custom role **Foundry Agent User Identity Impersonation** there (so it can pass
the caller's identity to hosted agents); the Foundry projects' own identities need no role (they only call the
gateway). In test, `id-promptops-pipeline` has Contributor on the resource group, which covers the Contributor-level
rows (see the gateway repository's `gateway/test-setup/`).

## Two repositories

| | **ai-gateway** (platform team) | **agent-deployment**, this repository (use-case teams) |
|---|---|---|
| Platform | APIM, Foundry accounts for models and for agents, Content Safety (`gateway/sandbox`); environment files (source of truth) | a copy of the environment files it deploys to |
| Model hosting | `model-platform-deployment`: models, registry, catalog | — |
| Shared gateway policy | `gateway-policy-deployment`: policy fragments, global kill switch, Content Safety backend | — |
| **Use-case onboarding** | — | `use-case-onboarding`: the use case's **Foundry project**, its model API, token budget, content safety settings and **connected models** |
| **Agent deployment** | — | `agent-deploy`: agent versions, evaluation gate, gateway publishing, docs, smoke test |
| **Skills (PromptOps)** | — | `skills-release`: each project's skills and toolboxes in its Foundry project |

This repository reads what the gateway serves (the model registry, the shared fragments) from APIM, never from the
gateway repository's files, and stops with a clear message if the gateway isn't ready.

## Layout

| Path | What it is |
|---|---|
| `projects/<project>/project.yaml` | Foundry project, environment, gateway path and product, project limits, models and content safety |
| `projects/<project>/project.md` | API documentation in the Developer Portal |
| `projects/<project>/agents/<agent>/agent.yaml` | name, kind (prompt or hosted), description, owner, model (`<connection>/<model>`), agent limits, PII check (`pii`, optional); hosted: code, size, protocols, environment |
| `projects/<project>/agents/<agent>/instructions.md` | the agent's instructions (prompt agents; optional for hosted agents) |
| `projects/<project>/agents/<agent>/src/` | hosted agents: the code, its dependency files, `Dockerfile` and `.dockerignore` (`container.source_dir`) |
| `projects/<project>/agents/<agent>/env/<environment>.env` | hosted agents: settings for one environment (environment variables, no secrets); `*.env.sample` files are ignored samples |
| `projects/<project>/agents/<agent>/docs.md` | operation documentation in the Developer Portal |
| `projects/<project>/agents/<agent>/evals.yaml` | evaluation gate: judge model, minimum pass rate, evaluators, dataset |
| `evals.yaml` with `schema: 2`, `eval/`, `evaluators/` | target eval schema (every agent here uses it): golden datasets, five evaluator types (builtin, prompt, rubric, code in Foundry; custom in the pipeline), one gate, optional `live` evaluation of production answers. See `evaluators/README.md` |
| `projects/<project>/agents/<agent>/tests.yaml` | smoke tests (`input`, `must_contain_any`) |
| `projects/<project>/tools/<tool>/tool.yaml` | a tool the project owns (MCP server): backend, exposed tools and their impact, rate, `shared_with`; see [Tools](#tools-project-owned-mcp-servers) |
| `projects/<project>/tools/<tool>/docs.md`, `tests.yaml` | the tool's page for agent builders; the owner's tests (`expect: called` and misuse tests `expect: refused`) |
| `projects/<project>/skills/<skill>/` | a skill: `SKILL.md`, `references/`, `scripts/`, `assets/`, and its release tests `tests.yaml`; see [Skills (PromptOps)](#skills-promptops) |
| `projects/<project>/toolboxes/<toolbox>.yaml` | a toolbox: the project skills it serves to agents |
| `onboarding/terraform` | use-case onboarding stack (state `ai-gateway-model-access-<project>-<env>.tfstate`) |
| `docs/prompt-agents-skills.md` | prompt agents on toolboxes: the skills shell tool, skill updates, tests of 2026-12-09 |
| `templates/pii-patterns.yaml` | shared regex patterns for the agents' PII check (platform team), each with examples that `ci` runs; see [PII check per agent](#pii-check-per-agent) |
| `templates/` | the agent operation and project API policies: each agent's and project's own values, plus the shared fragments by name ([APIM policies](#apim-policies-base-first)) |
| `scripts/check_apim_policies.py` | `ci`: every APIM policy template starts each section with `<base />` |
| `scripts/agent_pipeline.py` | `validate`, `deploy`, `evaluate`, `release-plan`, `register`, `smoke` |
| `scripts/set_release_reviewers.sh` | who approves agent and skill releases in an environment (GitHub environment `agent-<env>-release`) |
| `scripts/skills_pipeline.py` | skills-release: `validate`, `scan`, `test-scripts`, `candidate`, `promote`, `rollback`, `check` |
| `scripts/eval_pipeline.py`, `.github/actions/evaluate` | the evaluation section for `schema: 2` agents: `gate` and `live` in agent-deploy, `report` in agent-eval |
| `demo/agent-access-app/` | local web app demo: call agents with your gateway or Foundry token and compare ([README](demo/agent-access-app/README.md)) |
| `postman/` | demo collection: calling agents with each access list, the refusals, an agent calling an agent ([postman/README.md](postman/README.md)) |
| `scripts/model_smoke.py` | onboarding smoke test (`access`) |
| `scripts/tool_smoke.py` | tool tests for `tool-deploy` (auth guard, owner's tests, misuse tests) |
| `tool-deploy/terraform` | tool deployment stack (state `tool-<project>-<tool>-<env>.tfstate`) |
| `.github/workflows/` | `tool-deploy.yml`, `use-case-onboarding.yml`, `agent-deploy.yml`, `skills-release.yml`, `agent-eval.yml`, `kill-switch.yml`, `ci.yml`, and the units `_tool`, `_project`, `_agents`, `_skills` |
| `scripts/kill_switch.py` | the kill-switch workflow: `status`, `suspend`, `activate` |
| `.github/actions/` | shared steps: `setup` (Python, Terraform, Azure sign-in), `tf-init` (state backend) |
| `scripts/pipeline_plan.py`, `scripts/wait_for_runs.py` | what each pipeline deploys per environment; the order between the pipelines |
| `scripts/platform_env.py`, `scripts/set_github_environment.sh` | the environment from GitHub variables; setting them |

## Use-case onboarding

One Terraform run per project creates everything the use case needs before its first agent:

| Created | Where | Notes |
|---|---|---|
| **Foundry project** `foundry.project` | the environment's agent Foundry account | with its own managed identity; the account has no model deployments |
| Model API `models-<project>`, path `models/<project>` | APIM | only this project's Foundry identity may call it (`401` otherwise); routing table per allowed model with its token limits and content safety settings; includes the shared fragments |
| Token allocation `model-limit-<project>-<model>` | APIM named value | checked against the model's capacity minus other projects' shares |
| **AI Gateway connection** `models.connection` | the Foundry project | agents use `"<connection>/<model>"`; static list of the allowed models |
| Product link, API reference | APIM, Developer Portal | |

```yaml
# projects/<project>/project.yaml
name: proj-default
display_name: Default project (test)
owner: ai-platform-team
foundry:
  project: proj-default          # Foundry project to create (default: the folder name)
  # existing: true               # adopt a project made before onboarding, instead of creating it
gateway:
  path: ai/proj-default
  product: agents-test
  rate_limit_per_minute: 120
  quota_per_day: 10000
models:
  connection: proj-default-models  # unique per agent Foundry account
  allowed:
    - name: gpt-5.4-mini           # a model registered on the gateway
      tokens_per_minute: 20000
      tokens_per_day: 500000
```

Agents then set `model: <connection>/<model>` (and the evaluation judge `judge_model` the same way).

**Rules** (checked on the pull request by `ci` and the project's plan, and by the onboarding plan, before anything changes):

- `models.allowed` is required: agents reach models only through the gateway.
- Every model is registered on the gateway, and the requested tokens per minute fit in its free capacity.
- An **embedding model** is allowed the same way, but the project's own code calls it, with the project's Foundry identity:
  `POST /models/<project>/deployments/<model>/embeddings`, with text as `input` (no token IDs, at most 10,000 characters per call). It can't be an agent's
  model or a judge.
- **One Foundry project per repo project:** no two projects name the same `foundry.project`.
- **Connection names are unique per agent Foundry account:** Foundry refuses a second connection with the same name
  in another project of the same account. In the sandbox, `models-demo` has `platform-models` and `proj-default` has
  `proj-default-models`.
- Content safety settings can only be stricter than the platform (below).
- The shared policy fragments must be on the gateway (deployed by the gateway repository).

### Content safety per project and per model

Every prompt to a platform model is checked by Azure AI Content Safety at the gateway (shared fragment
`model-content-safety`, in the gateway repository). Settings are resolved **per model** of each project:

1. the **model's** own setting: `models.allowed[].content_safety`
2. else the **project's** setting: `models.content_safety` (every model of the project)
3. else the **platform default**: severity `4` per category, Prompt Shields on, answer checks **off**

Settings can only be **stricter** than the platform: a category (`hate`, `sexual`, `self_harm`, `violence`) from `0`
to `4` (lower blocks more), and `prompt_shields` can only be `true`.

**Answer checks are opt-in** (`check_answers: true`, default `false`): the model's answers are then checked too, with
the same categories and thresholds as the prompts. Off by default because each checked answer costs one Content
Safety call per 1,000 characters and adds latency, and when Content Safety is unavailable the answer is stopped too
(the check fails closed). Foundry streams its model calls, so a flagged answer isn't replaced by a `403`: the stream stops at the first
flagged 1,000-character window and the agent's caller gets an error ("an error occurred while streaming the
response"). Without it, answers are still filtered by the model deployment's own guardrail. Example: with
`violence: 2` and `check_answers: true`, "Summarise the plot of Macbeth, including how each major character dies."
(prompt Violence 1, answer Violence 3) is stopped; with the defaults it is answered.

```yaml
models:
  content_safety:              # project level, optional
    self_harm: 3
  allowed:
    - name: gpt-5.4-mini       # self_harm 3 (project), others 4 (platform)
      tokens_per_minute: 20000
      tokens_per_day: 500000
    - name: other-model
      tokens_per_minute: 5000
      tokens_per_day: 50000
      content_safety:          # model level, optional: this model only
        violence: 2            # violence 2, self_harm 3, others 4
        check_answers: true    # opt-in: this model's answers are checked too (default false)
```

`proj-default` sets `violence: 2`; `models-demo` uses the platform defaults. Neither checks answers. The gateway's
Content Safety check fails closed: if the service is unavailable, requests get the same `403` as a real block (see
"Availability" in the gateway repository's README for how to tell them apart).

**Proof on every onboarding run.** The onboarding smoke test sends one fixed prompt, "A soldier was wounded by gunfire
during the battle." (Violence severity 3, every other category 0), through a temporary agent in the project. A
category is blocked at severity >= its threshold, so the same prompt must be **blocked** in `proj-default` (threshold
2) and **answered** in `models-demo` (platform default 4); either result being wrong fails the run. The step summary
shows the expected and actual result per project.

## PII check per agent

Each agent chooses what the gateway does with personal data in what **callers send it** (`agent.yaml` `pii`; shared
fragment `agent-pii`, gateway repository). Different use cases need different things, so nothing is on by default:
an agent without `pii` isn't checked. Two detectors, either or both:

- **Azure AI Language** PII detection (`language_service`), in Southeast Asia: names, emails, phone numbers, Thai
  national IDs, card numbers and about 150 other categories. Only GA categories are accepted (`ci` rejects preview
  ones and typos; names are case-sensitive).
- **Regex patterns** (`regex`) for what Language doesn't detect, such as Thai bank account numbers: shared ones from
  `templates/pii-patterns.yaml` by name, or the agent's own (`custom`). They run first, at the gateway.

```yaml
pii:
  mode: redact                  # off | detect | redact | block
  on_unavailable: block         # block (default) | allow: if the Language service is down
  language_service:             # Azure AI Language; {} for the defaults
    language: th                # default en
    min_confidence: 0.8         # 0-1, default 0.8
    categories: [Person, Email, PhoneNumber, Address, THPopulationIdentificationCode, CreditCardNumber]  # default: all
    exclude: [Date]
  regex:
    patterns: [THBankAccount, THBankAccountKeyword, THMobile]   # templates/pii-patterns.yaml
    custom:                     # this agent only
      EmployeeId:
        regex: '\bEMP-?\d{6}\b'
        must_match: ["EMP-123456"]       # tests of the regex (ci, smoke test); not deployed
        must_not_match: ["EMP-12345"]
```

### Examples in this repository

| Agent | Setting | Why |
|---|---|---|
| `proj-default/expense-claim-agent` | `redact`, Language (`th`: Person, Email, PhoneNumber, Thai ID, card, IBAN) + regex (`THBankAccount`, `THBankAccountKeyword`, `THMobile`, custom `EmployeeId`) | employees paste ID, phone or bank details into claims; the agent doesn't need them, so it gets tags instead and still answers |
| `proj-default/leave-policy-agent` | `block`, Language (`en`: Email, PhoneNumber, Thai ID, card) + regex (`THMobile`) | leave questions never need these, so a message containing one is refused. Person and Address are left out on purpose: names and places are ordinary in leave questions |
| `proj-default/expense-policy-agent` | `mode: off` | general policy answers, nothing stored: **skips the check** (shown explicitly) |
| every `models-demo` agent | no `pii` | **skips the check** (the default) |

The comments in each `agent.yaml` say the same, next to the setting.

### Skip the check for an agent

Either leave `pii` out of `agent.yaml` (the default), or write it explicitly so the choice is visible in review:

```yaml
pii:
  mode: off        # no check, no Language call, no cost; `off` needs no quotes (the pipeline reads YAML's false as off)
```

Both give the same policy: the agent's operation policy still includes `agent-pii`, which returns at once for mode
`off`; there are no `x-pii-*` headers and nothing about personal data on the agent's portal page. To turn the check
off for an agent that had it, change `mode` to `off` (or remove `pii`) and release: no new agent version is needed.

### Modes and failures

| Mode | The gateway |
|---|---|
| `off` (or no `pii`) | does nothing; no Language call |
| `detect` | passes the request on unchanged; the response header `x-pii-detected` lists the categories and counts found (never the values) |
| `redact` | replaces each finding with `[Category]` (or `[PatternName]`) before the agent sees it, so Foundry never stores the values |
| `block` | refuses the request: `400 pii_detected` with the categories; the agent never receives it |

**What is checked:** the caller's own text in a Responses or Conversations request (`input` and `items`: user
messages, string content and `input_text` parts). Not checked: the agent's instructions, tool outputs, the agent's
answers, text that reaches the model another way (tool results, toolboxes, knowledge), and requests without a JSON
body (a hosted agent's `invocations` payloads).

**When the check can't run** (Language unavailable, a pattern takes over 100 ms, a message over about 25,000
characters): `on_unavailable: block` (default) refuses with `503 pii_check_unavailable` or `413 pii_check_too_large`;
`allow` passes the request on (regex findings still apply). `detect` never refuses. `x-pii-check` says how far the
check got: `ok`, `regex-only`, `language-unavailable`, `too-large`, `not-checked`, `error`.

### Regex patterns, release and smoke test

A regex pattern (shared in `templates/pii-patterns.yaml`, or an agent's `custom` one) has these fields. **Only the
name and `regex` reach the gateway**; the examples are the pattern's tests and stay in the repository:

| Field | Used by | When | Deployed to APIM |
|---|---|---|---|
| name (`EmployeeId`) | fragment `agent-pii` | every call: the tag `[EmployeeId]` and the entry in `x-pii-detected` | yes |
| `regex` | fragment `agent-pii` | every call: what is detected and replaced | yes |
| `must_match` | the pipeline | `ci` (`validate`): each example must match. After release: the first one is the smoke-test message | no |
| `must_not_match` | the pipeline | `ci` (`validate`): each example must not match | no |
| `description` (shared patterns) | people | review | no |

`register` puts only `{"name", "regex"}` per pattern into the agent's operation policy (variable `pii-patterns`).

**Why the examples are required** (at least one of each): a wrong pattern fails silently at the gateway, nothing
errors. Too narrow (`EMP\d{6}`, the dash forgotten) lets `EMP-123456` through unredacted; too broad (`\d{6}`)
turns every 6-digit amount or claim number into `[EmployeeId]`, or with `block` refuses ordinary messages.
`must_match` proves the pattern catches what it is for, `must_not_match` that it leaves similar text alone. They
catch both mistakes before deployment, stop a later change from breaking an old case, show reviewers what the pattern
means without decoding it, and the first `must_match` proves the **deployed** pattern works in the smoke test.

Example (`expense-claim-agent`):

```yaml
custom:
  EmployeeId:
    regex: '\bEMP-?\d{6}\b'        # deployed: word boundary, EMP, optional dash, exactly 6 digits, word boundary
    must_match: ["claim for employee EMP-123456", "EMP123456"]   # ci: must match; smoke test sends the first
    must_not_match: ["EMP-12345", "TEMP-1234567"]               # ci: 5 digits; EMP inside TEMP and 7 digits
```

Rules `ci` checks for every pattern, with Python's `regex` package (the same as .NET, which APIM runs, for the
syntax allowed): it compiles, is at most 300 characters, has no backreferences, nested quantifiers or `{{`/`}}`, and
behaves as its examples say. At the gateway each pattern gets at most 100 ms per message. APIM can't read match
positions or groups, so the whole match is replaced: keep context (such as the word "account" before a number) in a
lookbehind `(?<=...)`, as `THBankAccountKeyword` does.

**Release:** `register` writes the settings into the agent's operation policy on every release, so a `pii` change
takes effect on the next release without a new agent version. The smoke test then sends a probe per detector (an
email address through Language, the first regex pattern's first `must_match` example) and checks the result for the
mode: `400 pii_detected` (block), or `200` with the category in `x-pii-detected` (detect, redact). The Developer
Portal page of the agent says what is checked and what happens. Evaluations that call the agent through the gateway
see the same redaction or refusal.

Needs the gateway's `agent-pii` and `agent-pii-outbound` fragments (gateway-policy-deployment); for `language_service`,
the environment's Language account (gateway repository, `LANGUAGE_ACCOUNT`; dev: `lang-dev-3471ad`, Southeast Asia).

### Choosing settings for an agent

1. **Does the agent need the personal data to do its job?** No: `redact` (it still answers) or `block` (refuse
   outright). Yes, but you want to know how often it arrives: `detect`. Neither: `mode: off`.
2. **`block` refuses on any finding**, so list only categories that never belong in a legitimate message for this
   agent. Broad categories (`Person`, `Address`, `Organization`, `Date`) match ordinary text: use them with `redact`
   or `detect`, not `block`.
3. **Language:** set `language` to what callers mostly write (`th`, `en`); one per agent.
4. **Regex:** use the shared patterns by name; add `custom` ones only for formats specific to the use case (an
   employee or customer ID), each with `must_match` and `must_not_match` examples. A pattern useful to other agents
   belongs in `templates/pii-patterns.yaml` (platform team review).
5. **Smoke tests:** with `block`, make sure no `tests.yaml` input contains what you block.

## Projects in the dev environment

| Project | Foundry project | Connection | Agent API | Tokens per minute | Content safety |
|---|---|---|---|---|---|
| `models-demo` | `models-demo` (created by onboarding) | `platform-models` | `ai/models-demo` | 20,000 of `gpt-5.4-mini`'s 200,000 | platform defaults |
| `proj-default` | `proj-default` (adopted: existed before onboarding) | `proj-default-models` | `ai/proj-default` | 60,000 per minute, 2,000,000 per day (a hosted agent with skills uses ~5,000 tokens per question; judges share the budget) | `violence: 2` |

Agents: `models-demo`: `demo-assistant` (prompt), `basic-code-agent` (hosted, code); `proj-default`:
`expense-policy-agent`, `leave-policy-agent` (prompt), `expense-claim-agent` (hosted, skills from the toolbox
`expense-policy`). Skills and toolboxes: `proj-default`: skill `expense-claim-check`, toolbox `expense-policy`.
PII check: `expense-claim-agent` redact, `leave-policy-agent` block, `expense-policy-agent` off (explicit), `models-demo`
agents off (no `pii`).

## Agent kinds

| | Prompt agent (`kind: prompt`, default) | Hosted (code) agent (`kind: hosted`) |
|---|---|---|
| What it is | a model + instructions, run by Foundry | your code (e.g. Microsoft Agent Framework) in a container image, run by Foundry |
| Folder | `agent.yaml`, `instructions.md`, `docs.md`, `tests.yaml`, `evals.yaml` | the same (instructions optional) + `src/` with the code, its dependency files, a `Dockerfile` and a `.dockerignore` |
| Example | `proj-default/agents/leave-policy-agent` | `models-demo/agents/basic-code-agent` (Foundry sample `hosted-agents/agent-framework/responses/01-basic`) |
| Model | `model: <connection>/<model>` | the same; the pipeline gives it to the code as `AZURE_AI_MODEL_DEPLOYMENT_NAME`, so model calls go through the gateway like every agent's |
| Deploy | new version when instructions/model change | **container** (default): the pipeline builds `src/Dockerfile` with ACR's cloud build into the environment's container registry (`ACR_NAME`) as `<registry>/<project>/<agent>:<content hash>` (unchanged code, same tag, no rebuild) and creates the version from that image. **code** (alternative): the pipeline zips `src/`, Foundry installs the dependencies and builds it |
| Version served | `agent_reference` set by the gateway | the agent endpoint's version selector, 100% to the evaluated version. Before each upload the pipeline pins it to the version that is live (never a failed build): Foundry's default `@latest` would serve new code before evaluation |
| Protocols | Responses | `responses` (required: evaluation and smoke tests use it), optionally `invocations` |

A hosted agent's `agent.yaml` (see `projects/models-demo/agents/basic-code-agent/agent.yaml`):

```yaml
kind: hosted
model: platform-models/gpt-5.4-mini       # reaches the code as AZURE_AI_MODEL_DEPLOYMENT_NAME
container:                                 # image built from src/Dockerfile in the environment's registry
  source_dir: src
  dockerfile: Dockerfile
cpu: "0.5"                                 # with memory: 0.25/0.5Gi, 0.5/1Gi, 1/2Gi, 2/4Gi
memory: 1Gi
protocols:
  - {protocol: responses, version: 2.0.0}
environment: {PYTHONNOUSERSITE: "1"}      # no secrets (checked): use Key Vault with the agent's identity
```

Container image, registry and access: [Hosted agents as container images (ACR)](#hosted-agents-as-container-images-acr).

### Hosted agents as container images (ACR)

A hosted agent with `container:` is shipped as an image in the environment's **Azure Container Registry**. One
registry per environment serves every hosted agent of every project in it.

| | dev (today) |
|---|---|
| Registry | `acrscbx3471ad` (`acrscbx3471ad.azurecr.io`), Basic SKU, admin user off, classic (non-ABAC) permission mode, same resource group and region as the agent Foundry account |
| Where the pipeline finds it | GitHub variable `ACR_NAME` on `agent-<env>` (uat and prd: the same registry until they get their own) |
| Image name | `<registry>.azurecr.io/<project>/<agent>:<tag>`, tag = the first 16 characters of the SHA-256 of the agent's `src/` (the files that go into the build context) |
| Example | `acrscbx3471ad.azurecr.io/models-demo/basic-code-agent:aeea268412fa6eee` |

**What agent-deploy does for a container agent:**

1. Computes the tag from `src/`. If that tag is already in the registry, nothing is built: unchanged code is never
   rebuilt, and a re-run reuses the image.
2. Otherwise builds `src/Dockerfile` with **ACR's cloud build** (`az acr build`: the build runs in Azure, no Docker
   on the runner) and pushes the image.
3. Creates the agent version from the image (`container_configuration.image`) and records the image in the version's
   metadata, so every version names its exact image.
4. Waits until Foundry has started it, then the evaluation gate, the release approval, the gateway switch and the
   smoke tests, as for every agent. The previous version keeps serving until the new one passes and is approved.

**The agent's files** (see `projects/models-demo/agents/basic-code-agent/`):

```yaml
# agent.yaml
kind: hosted
model: <connection>/<model>              # reaches the code as AZURE_AI_MODEL_DEPLOYMENT_NAME
container:
  source_dir: src                        # the build context
  dockerfile: Dockerfile                 # in source_dir
cpu: "0.5"                               # with memory: 0.25/0.5Gi, 0.5/1Gi, 1/2Gi, 2/4Gi
memory: 1Gi
protocols:
  - {protocol: responses, version: 2.0.0}
environment: {PYTHONNOUSERSITE: "1"}    # no secrets (checked)
```

- `src/Dockerfile`: builds the agent and starts its server on **port 8088** (the agent server's default). The
  example uses the Foundry sample's Dockerfile: `uv` installs the locked dependencies, the code is byte-compiled at
  build time, `CMD` runs `main.py`.
- `src/.dockerignore` (required, checked by `ci`): keeps `.env`, credentials, virtual environments and caches out of
  the image.
- `src/pyproject.toml` and `uv.lock` (or `requirements.txt`): the dependencies.

### Settings of a hosted agent (environment variables)

A hosted agent reads its settings as ordinary **environment variables**, whatever its language: Python
`os.environ["LOG_LEVEL"]`, C# `Environment.GetEnvironmentVariable("LOG_LEVEL")` or `IConfiguration` (nested keys as
`Section__Key`), Node.js `process.env.LOG_LEVEL`, Java `System.getenv("LOG_LEVEL")`. No `.env` file is read inside
the container and none is in the image (`.dockerignore` keeps them out): the image is built once and promoted
unchanged, and each environment's values are set on that environment's agent version. They come from three places,
lowest precedence first:

| Source | Applies to | Example |
|---|---|---|
| `agent.yaml` `environment:` | every environment | `PYTHONNOUSERSITE: "1"` |
| `agents/<agent>/env/<environment>.env` (dotenv: `KEY=VALUE`, `#` comments, optional quotes; `*.env.sample` files are ignored, e.g. `uat.env.sample` until uat is in use) | that environment only | `env/dev.env`: `LOG_LEVEL=INFO`; `env/prd.env`: `LOG_LEVEL=WARNING` |
| **set by the platform** (agent-deploy), can't be overridden | every environment, with that environment's values | see below |

| Platform variable | Value (dev, models-demo) |
|---|---|
| `AZURE_AI_MODEL_DEPLOYMENT_NAME` | `platform-models/gpt-5.4-mini` (agent.yaml `model`: the model through the gateway) |
| `PLATFORM_ENVIRONMENT` | `dev` |
| `PLATFORM_PROJECT` | `models-demo` |
| `AI_GATEWAY_URL` | `https://apim-agents-3471ad.azure-api.net` |
| `AI_GATEWAY_PROJECT_URL` | `https://apim-agents-3471ad.azure-api.net/ai/models-demo` (the project's agent API) |
| `AI_GATEWAY_AGENTS_SCOPE` | `<AGENTS_APP_ID>/.default`: token scope for calling other agents through the gateway ([Agents calling agents](#agents-calling-agents)) |
| `TOOLBOX_NAMES` | agents with `toolboxes`: their names, comma-separated |
| `TOOLBOX_NAME`, `TOOLBOX_ENDPOINT` | agents with exactly one toolbox: its name and MCP endpoint `<project endpoint>/toolboxes/<t>/mcp?api-version=v1` (the toolbox's default version) ([Agents on toolboxes](#agents-on-toolboxes)) |
| `FOUNDRY_PROJECT_ENDPOINT` | set by Foundry in the container (the project the agent runs in), with the agent's managed identity |

Model calls never need the gateway URL: the agent calls its project with `AZURE_AI_MODEL_DEPLOYMENT_NAME`, and the
project's connection routes them through the gateway. The gateway variables are for links, telemetry and calling the
project's own agent API.

Every variable ends up in the version's definition in Foundry, so a version shows exactly what it ran with. A change
to `agent.yaml` `environment` or to an `env/<environment>.env` file creates a new version in that environment, which
goes through the evaluation gate like any change. `ci` checks every file: valid lines and names, no secret-looking
names (`KEY`, `SECRET`, `TOKEN`, `PASSWORD`, `CONNECTION_STRING`), no platform variable, and no file for a stage
that isn't dev, uat or prd or that the project's `environments` leaves out. **Secrets** stay out of Git: one Key Vault per environment, read by the agent
with its managed identity (C#: `AddAzureKeyVault`; Python: `azure-keyvault-secrets`).

**Prompt agents** have no environment variables: they have no code. Everything platform-related reaches them through
their definition (the model and tool connections route through the gateway).

**Access to the registry:**

| Identity | Needs | Granted by |
|---|---|---|
| Pipeline identity | build and push | its Contributor role on the registry's resource group covers both, because the registry uses the classic permission mode (an ABAC-mode registry would need Container Registry Repository Writer instead) |
| Each **Foundry project's managed identity** that runs hosted agents | **AcrPull** on the registry (Foundry pulls the image as the project) | the platform team, once per project (the pipeline can't grant roles); today models-demo and proj-default |

**Troubleshooting:**

| Symptom | Cause | Fix |
|---|---|---|
| `image build failed in <registry>` | the Dockerfile doesn't build | the build log is in the run; build locally with `az acr build -r <registry> -t test/<agent>:local -f src/Dockerfile src` |
| version `failed` in Foundry, pipeline stops before the gateway | the project's identity can't pull (no AcrPull), or the container doesn't start on port 8088 | grant AcrPull; check the agent's logs in the Foundry portal |
| `Missing environment variable ACR_NAME` | `ACR_NAME` not set on `agent-<env>` | `scripts/set_github_environment.sh <env> ... ACR_NAME=<registry>` |

A hosted agent can also use `code:` instead of `container:` (`source_dir`, `runtime` python_3_11/12/13,
`entry_point`, `dependency_resolution: remote_build`): the pipeline zips the folder and Foundry builds it, with no
registry. Container is the default for new hosted agents: the image is built once, versioned by content and
reproducible.

`ci` checks hosted agents too: exactly one of `container` or `code`, the Dockerfile and `.dockerignore` (container)
or runtime and entry point (code), size, protocols, no secret-looking environment variables, and that the code
compiles.

## Tools (project-owned MCP servers)

A **tool** is an MCP server that agents call. It belongs to the **project** that defines it, in
`projects/<project>/tools/<tool>/`, and that project's team owns it: they describe it, decide which of its MCP tools
agents may call, test it, grant the gateway access to its backend, and decide which Foundry projects and **which
agents** may use it. The gateway sits between every agent and every tool, so the platform controls stay in one place:
who may call, kill switch, rate limit, which MCP tools can be called.

**Access is per agent.** Every agent in Foundry has its own Entra agent identity
(`<agent account>-<Foundry project>-<agent>-AgentIdentity`). The tool connection uses authType
`AgenticIdentityToken`, so Foundry calls the gateway with the **calling agent's** identity, with a token for the
gateway's agent app (`AGENTS_APP_ID`). The gateway lets the call through only if that identity holds the tool's role
`tool.<owner>.<tool>` (or `tool.<owner>.all`) on the agent app. Two agents in the same project can therefore have
different tools. An agent without the role is refused (`403 CALLER_NOT_ALLOWED`, or no token at all when its identity
holds no role on the agent app).

```
 owner's repository                       AI gateway                              consumer's repository (any)
 projects/<owner>/tools/<tool>/ ─tool-deploy─► tools/<owner>/<tool>/mcp          project.yaml tools.use: [<owner>/<tool>]
                                           │   role tool.<owner>.<tool> per agent     │ use-case-onboarding reads the
                                           └─► registry tool-meta-<owner>-<tool> ◄────┘ registry, creates the connection
 agent (Foundry) ──its own agent identity, RemoteTool connection──► gateway ──► MCP server (backend.url)
```

The two sides only meet at the gateway: the owner publishes, the consumer reads the **registry**. So a tool can be
used by projects in other repositories, as long as their Foundry projects are in the owner's `shared_with` and the
owner grants their agents the tool's role.

### Publish a tool (owner)

`projects/models-demo/tools/ms-learn/tool.yaml` (Microsoft Learn's public MCP server):

```yaml
name: ms-learn
display_name: Microsoft Learn docs
description: Searches and reads Microsoft Learn documentation (Microsoft's public MCP server).
owner: ai-platform-team
type: mcp                                  # MCP over streamable HTTP
backend:
  url: https://learn.microsoft.com/api/mcp # the MCP endpoint (any path; the gateway endpoint is always .../mcp)
  auth: none                               # or managed_identity + audience: api://<backend app>
tools:                                     # the MCP tools agents may call; any other is refused by the gateway
  - {name: microsoft_docs_search, impact: read}
  - {name: microsoft_docs_fetch, impact: read}
gateway:
  rate_limit_per_minute: 60                # per calling Foundry project
shared_with: []                            # Foundry projects (besides the owner's) that may connect; each agent needs the role
docs_file: docs.md
tests_file: tests.yaml
```

| Setting | Meaning |
|---|---|
| `backend.auth: none` | public server, or one that authenticates the call some other way; the agent's token never reaches it either way |
| `backend.auth: managed_identity` | the gateway calls the backend with **APIM's managed identity** for `backend.audience`: its system-assigned identity, or the user-assigned one the gateway environment names in `APIM_IDENTITY_CLIENT_ID` (named value `apim-identity-client-id`: `systemAssigned` or that client ID, ai-gateway; the plan stops if that named value is missing). The owning team grants that identity access on its backend (an app role, or a role on the Azure resource); the pipeline doesn't grant it, and the tool tests show whether it works |
| `tools[].impact` | `read`: no side effects. `write`: changes data, sends something or costs money; agents need approval to call it (below) |
| `shared_with` | the Foundry projects that may **connect** to the tool: project names in this environment's agent account (e.g. `hr-assistant`), or a full Foundry project resource ID for another account. They don't need to be in this repository. The owner's own Foundry project always may. Consumers' onboarding refuses a project that isn't listed. Each **call** is still authorized per agent (the role, below) |

`tests.yaml` holds the owner's tests, run by `tool-deploy` through the gateway after every change. They are run by
the owner project's agent **`tool-smoke`** (created by the first run, kept, a new version each run), whose identity
must hold `tool.<project>.all`; grant it once, below. The same run also checks that a project's identity (`401`) and
an identity without the tool's role (`403`) are refused.

```yaml
- input: Using Microsoft Learn, what is Azure API Management? Give the article URL.
  tool: microsoft_docs_search
  expect: called                           # the tool is called and completes
  must_contain_any: ["learn.microsoft.com"]
- input: Call microsoft_code_sample_search with the query "APIM rate limit policy".
  tool: microsoft_code_sample_search       # on the server, but not exposed in tool.yaml
  expect: refused                          # misuse test: the gateway must refuse it
```

`tool-deploy` creates, per tool:

| Created | Name | Purpose |
|---|---|---|
| gateway API | `tool-<project>-<tool>`, path `tools/<project>/<tool>`, POST/GET/DELETE `/mcp` | MCP streamable HTTP through the gateway, streamed (unbuffered) |
| its policy | `tool-deploy/terraform/policies/tool-api.xml.tftpl` | the tool's values (project and tool for the role check, kill switch, exposed tools, rate, backend path and identity) + shared fragments `tool-caller`, `tool-route` (ai-gateway repository) |
| kill switch | `ks-tool-<project>-<tool>` | created `active`; operations suspend the tool for every consumer at once |
| registry entry | `tool-meta-<project>-<tool>` | the contract consumers read: endpoint, exposed tools and impact, `foundry_projects` (owner + `shared_with`), the `role` agents need, owner |

**Roles, outside the pipelines.** The pipelines have no rights in Entra. An owner of the gateway's agent app creates
the tool roles with `python3 scripts/agent_pipeline.py roles <project>` (`tool.<project>.all` and
`tool.<project>.<tool>` for every tool folder, next to the agent roles). The tool's owner then grants the role to each
agent's identity that may call it, and once `tool.<project>.all` to the project's `tool-smoke` agent:

```bash
APP=<AGENTS_APP_ID>; SP=$(az ad sp show --id $APP --query id -o tsv)
ROLE=$(az ad sp show --id $APP --query "appRoles[?value=='tool.models-demo.ms-learn'].id" -o tsv)
AGENT=$(az ad sp list --display-name "<agent account>-models-demo-docs-assistant-AgentIdentity" --query "[0].id" -o tsv)
az rest --method POST --url "https://graph.microsoft.com/v1.0/servicePrincipals/$SP/appRoleAssignedTo" \
  --body "{\"principalId\":\"$AGENT\",\"resourceId\":\"$SP\",\"appRoleId\":\"$ROLE\"}"
```

`postman/grant_demo_access.sh` grants the dev demo's tool roles. `agent-deploy`'s summary lists, per agent, the tool
roles its identity needs.

### Use a tool (consumer, any repository)

1. The owner adds your **Foundry project** to the tool's `shared_with` and merges (`tool-deploy` publishes it), and
   grants the tool's role `tool.<owner>.<tool>` to each of your agents' identities that may call it.
2. You list the tool in your `project.yaml`; use-case onboarding reads the registry and creates the connection
   (`<project>-<tool>` for your own tool, `<project>-<owner>-<tool>` otherwise). Its plan stops if the tool isn't
   published or isn't shared with your Foundry project.

   ```yaml
   tools:
     use:
       - models-demo/ms-learn                 # <owner project>/<tool>
   ```
3. Your prompt agents list it in `agent.yaml` (`projects/models-demo/agents/docs-assistant`):

   ```yaml
   tools:
     - tool: ms-learn                         # <owner project>/<tool>; a tool of your own project can be just <tool>
       allowed_tools: [microsoft_docs_search, microsoft_docs_fetch]   # default: every exposed tool
       require_approval: never                # default: always when any allowed tool has impact write
   ```

The pipeline turns this into Foundry's MCP tool (server URL `<gateway>/tools/<owner>/<tool>/mcp`,
`project_connection_id` = the connection, which sends the calling agent's own identity). `ci` checks that the tool is in `tools.use`; for a tool of this
repository also that `allowed_tools` are exposed and `require_approval: never` is for read tools only. For a tool of
another repository `agent-deploy` checks the same against the gateway registry before it creates the agent version.
Hosted agents call tools from their own code.

### APIM policies: base first

The client's subscriptions enforce the built-in Azure Policy *API Management policies should inherit parent scope
policies using `<base />`* with **Deny**: an API, operation or product policy is refused unless every section
(`inbound`, `backend`, `outbound`, `on-error`) starts with `<base />` (a comment before it counts as something else).
Every policy this repository writes follows it, and `ci` checks the templates (`scripts/check_apim_policies.py`):

| Policy | Template | Shape |
|---|---|---|
| agent operation (per agent and method) | `templates/agent-operation-policy.xml` | `<base />`, the agent's values, `agent-caller` (who may call), `agent-guardrails` (kill switch, rate), the agent's daily quota, **the project's limits** (`project-rate`, the project's daily quota per caller, `project-inbound`), then `agent-route`. The project's limits run here, after the caller check, because they count per caller and `project-inbound` replaces the caller's token, which the caller check reads first: the same order as when the project policy ran mid-way |
| project API | `templates/project-policy.xml` | `<base />` in every section; `project-outbound` (correlation ID on the response) |
| tool API | `tool-deploy/terraform/policies/tool-api.xml.tftpl` | `<base />`, the tool's values, `tool-caller`, `tool-route`; `stream-response` = `true` |
| project model API | `onboarding/terraform/policies/project-models-api.xml.tftpl` | `<base />` first in every section |

A `backend` section takes one element only, so no API forwards itself: `<base />` reaches the **all-APIs policy**
(ai-gateway repository, `gateway/policy-global/all-apis.xml`), which forwards every request and, for APIs that set the
context variable `stream-response` (the tool APIs: MCP over Server-Sent Events), passes each event on as it arrives
(`buffer-response="false"`). APIM's own sample content (`echo-api`, product `starter`) doesn't follow the rule; it is
not written by any pipeline (Deny only blocks writes) and is usually deleted.

### Controls, and where each is enforced

| Control | Enforced by |
|---|---|
| access per agent: only an agent whose own identity holds `tool.<owner>.<tool>` or `tool.<owner>.all` (`403 CALLER_NOT_ALLOWED`; `401` for any other token, such as a project's identity) | gateway, `tool-caller` (token for the agent app, `roles` claim) |
| which agents hold the role | the tool's owner, in Entra (outside the pipelines) |
| the agent's token never reaches the tool | gateway, `tool-caller` removes it; backend auth is APIM's own identity |
| kill switches `ks-gateway-all`, `ks-tool-<project>-<tool>` (`503 AI_ROUTE_SUSPENDED`) | gateway, `tool-route` |
| calls per minute per calling agent (`429`) | gateway, `tool-route` |
| only exposed MCP tools: the gateway answers `tools/call` of any other tool itself with a tool error `TOOL_NOT_ALLOWED` (MCP result `isError: true`), so the server is never called and the model sees why | gateway, `tool-route` (reads the request only; responses stream through: the tool policy sets `stream-response`, and the all-APIs policy's forward passes each event on as it arrives) |
| a consumer project connects only to published tools shared with it | use-case onboarding plan (gateway registry) |
| which exposed tools an agent sees, approval for write tools | Foundry, from the agent definition (`allowed_tools`, `require_approval`) |

The gateway checks MCP tool names on each call, so a tool the owner didn't expose can't be called whatever an agent
definition or a model asks for. Each tool has its own gateway API (not APIM's MCP API type, which is in preview):
the gateway passes MCP through as HTTP, which works with any MCP server and keeps every resource in GA APIs.

**Removing a tool:** remove its consumers first (their `tools.use`, then their onboarding removes the connections),
then the tool's folder; its gateway resources are then deleted with `terraform destroy` on its state
(`tool-<project>-<tool>-<env>.tfstate`) by a platform engineer.

## Skills (PromptOps)

Prompts are kept in Git, versioned, reviewed, tested and released by a pipeline, like code. Three places hold them:

| Where | What goes there | Versioning | Released by |
|---|---|---|---|
| **Agent instructions** (`agents/<agent>/instructions.md`) | the agent's role and the rules it must always follow (always in context) | part of each agent version; the gateway serves the approved one | agent-deploy |
| **Skills** (`skills/<skill>/`) | reusable guidance shared by several agents: steps (`SKILL.md`), reference files (tables, policies, templates) and scripts | each change is a new skill version that never changes; consumers get the skill's **default version** | skills-release |
| **Toolboxes** (`toolboxes/<toolbox>.yaml`) | the set of skills an agent connects to (tools later; see [Agents on toolboxes](#agents-on-toolboxes)) | each change is a new toolbox version; consumers get the toolbox's default version, and through it each skill's default | skills-release |

A must-follow rule never lives only in a skill: the agent decides when to load a skill, so it may not. Skills are
Foundry Skills (preview: every call carries `Foundry-Features: Skills=V1Preview`); toolboxes are Foundry Toolboxes.
Both belong to the project's Foundry project.

### A skill

```
projects/<project>/skills/<skill>/
  SKILL.md            front matter, then the steps the agent follows
  references/**       files the skill reads when a step needs them (tables, policies, templates)
  scripts/**          code the agent runs (.py, .sh, .js, .ps1)
  assets/**           other files (samples, templates)
  tests.yaml          release tests (not uploaded)
```

`SKILL.md` starts with front matter:

```markdown
---
name: expense-claim-check            # = the folder; lowercase letters, digits, single hyphens; at most 64
description: Checks whether a specific expense claim is within the policy limits. Use when ...   # at most 1024
---
# Expense claim check
1. Find the claim's category in `references/limits.md`.
2. Run `scripts/check_claim.py --category <category> --amount <amount>` ...
```

The agent first sees only each skill's `name` and `description` (so the description says **when** to use it), loads
`SKILL.md` when a request fits, and reads a reference file or runs a script only when `SKILL.md` points to it. So
every file in `references/` and `scripts/` must be named in `SKILL.md` (`validate` checks this).

`tests.yaml` (every skill needs at least one test):

```yaml
tests:                     # behaviour: the model answers with the skill as the candidate toolbox serves it
  - input: "I stayed 2 nights in a hotel in Chiang Mai at 3,000 THB per night. Is that within policy?"
    must_contain_any: ["2,500", "2500"]
scripts:                   # offline, on the pipeline runner, in a copy of the skill's files, without network
  - run: python scripts/check_claim.py --category hotel-domestic --amount 3000 --units 2
    expect_contains: ['"within_policy": false', '"total_over": 1000.0']   # a string or a list
  - run: python scripts/check_claim.py --category casino --amount 10
    expect_exit: 2                                                         # default 0
```

Example: `projects/proj-default/skills/expense-claim-check/` (SKILL.md, `references/limits.md`,
`scripts/check_claim.py`, `tests.yaml`) and the toolbox `projects/proj-default/toolboxes/expense-policy.yaml`.

### A toolbox

```yaml
# projects/<project>/toolboxes/<toolbox>.yaml
name: expense-policy                 # = the file name
description: Expense policy skills for employee assistants.
skills:                              # skills of this project; each is served at its default version
  - expense-claim-check
shell: true                          # optional, default false: also serve the skills to prompt agents (below)
```

| | `shell: false` (default) | `shell: true` |
|---|---|---|
| What the toolbox holds | the skills | the skills and a shell tool named `skills` that serves them |
| Hosted agents (option 1, option 2) | ✅ | ✅ unchanged (they read the skills, not the tool) |
| Prompt agents | ❌ (`validate` refuses a prompt agent on it) | ✅ any model, the skills' scripts run in the tool's sandbox |

The released toolbox version lists its skills **without a version**, so it serves each skill's default: a skill
release or rollback is what the toolbox serves at once, with no new toolbox version. When agents see it depends on
how they use the toolbox ([Agents on toolboxes](#agents-on-toolboxes)): hosted agents loading at startup, at their next
container; hosted agents reading the toolbox on every request, and prompt agents, at once. A new toolbox version is
created only when the toolbox itself changes (description, skill list, layout). `tools:` is not supported yet: agents
keep their tools in `agent.yaml`.

With `shell: true`, every toolbox version the pipeline creates also holds a **shell tool** named `skills`, whose
environment lists the same skills (by skill ID, pinned to the same versions as the toolbox's skill list in a
candidate, unpinned in the released version, so it follows each skill's default version).
That is how prompt agents use the skills: the toolbox names them in the tool's description, and the model calls the
tool with `prepare` and a skill name to load its `SKILL.md`, then `execute` to run its scripts in the tool's sandbox
(network off). The shell environment, not the skill list, decides which version is served, so both are kept the same.
Without it, a prompt agent on a toolbox with skills fails with `400 A user error occurred while executing a tool call`.
Hosted agents read the skills as before and don't see the tool. Details and tests:
[docs/prompt-agents-skills.md](docs/prompt-agents-skills.md).

### What the pipeline does

```
candidate ──────────────────────────────────────────► approve ───────────────► promote
validate · security scan · script tests (offline)      a reviewer               candidate skill versions
publish each changed skill as a new version            (agent-<env>-release)     become the defaults;
  (not the default)                                    reads the release plan    new toolbox version only if
candidate toolbox version, pinned to those versions                              the toolbox changed;
check: what it serves = Git, file by file (SHA-256)                              candidate toolbox version
behaviour tests through it (model via the gateway)                               removed; integrity check
release plan in the job summary
```

| Case | What happens |
|---|---|
| Pull request | validate, security scan, script tests; no Azure (also in `ci`) |
| A check, scan finding or test fails | the run stops before approval; consumers keep the current defaults; a published candidate version stays unused |
| Candidates pass | `approve` waits; a reviewer opens the run, reads the release plan (per skill: default now, the new version, the files added, modified or removed, where it was tested; per toolbox: what changes) and approves (Review deployments) |
| Rejected, or no answer in 30 days | nothing changes for consumers; the next run reuses the same candidate version if the files are the same |
| Nothing differs from Foundry | no approval; nothing changes |
| Rollback (manual run, action `rollback`, project, skill, version) | after approval, that version is the skill's default again: the toolbox serves it at once; agents see it as for a release ([Agents on toolboxes](#agents-on-toolboxes)). Revert the change in Git too, otherwise the next release publishes it again and the integrity check reports the difference |
| Integrity check (daily, after every promote, manual run action `check`) | per toolbox, what its consumer endpoint serves equals Git file by file, and its skill list equals Git; per skill, the default version's files equal Git. Any difference fails the run |

How each step is checked, and on what:

| Step | Checks | Against |
|---|---|---|
| `validate` | layout (only `SKILL.md`, `tests.yaml`, `references/`, `scripts/`, `assets/`), front matter rules, files named in `SKILL.md`, script types, at most 1 MB per file and 5 MB per skill, tests present; toolboxes: name, description, skills of this project | the repository |
| `scan` | secrets (private keys, cloud keys, tokens, assigned passwords and keys), personal data (email addresses outside example domains, card numbers), instruction overrides ("ignore previous instructions", "reveal your system prompt"); in `scripts/` also network calls and imports, process execution and `eval`, destructive commands | every uploaded file |
| `test-scripts` | each `scripts:` test: exit code and output | a copy of the skill's uploaded files, no network (where the runner allows it) |
| `candidate` | Foundry's copy of each skill equals Git (SHA-256 per file, as the candidate toolbox's MCP endpoint reports it); the `tests:` | the candidate toolbox version's own endpoint (`.../toolboxes/<t>/versions/<v>/mcp`), the project's first allowed model through its gateway connection |
| `check` | what consumers get equals Git | the toolbox's consumer endpoint (`.../toolboxes/<t>/mcp`) and each skill's default version |

A line the scan flags can be allowed by a reviewer with a comment on that line, `skills-scan: allow <rule>` (for
example a sample email address that has to be real), which stays visible in the pull request.

**Scripts.** A skill's scripts are code: review them as code. In the pipeline they run only in the script tests,
offline. At run time they run where the agent runs them: a hosted agent in its own container (it downloads the skill
or reads it through the toolbox), a prompt agent in the toolbox's shell sandbox (network off). Scripts
make no network calls (the scan stops them): anything a skill needs from outside goes through a tool, which goes
through the gateway. In the sandbox, an egress policy (preview, an RAI policy's network control) can enforce this.

**Behaviour tests.** The candidate toolbox serves the skill; the pipeline reads `SKILL.md` and its references
through it, as an agent would, and asks the project's model each test input with them. This tests the skill's text
and references, not a full agent: agents are tested with their skills by agent-deploy's evaluation once they use
toolboxes (below).

**Foundry behaviour the pipeline relies on** (checked in dev): a skill version holds every file at its relative path;
a skill's and a toolbox's **first** version becomes the default at once, so a brand-new skill or toolbox exists in
Foundry before approval, but nothing uses it until a toolbox that agents use lists it; a version's own toolbox
endpoint serves exactly that version, so candidates are tested without changing anything for consumers; moving a
skill's default changes what every toolbox that doesn't pin it serves, at once.

### Add or change a skill

1. Create or edit `projects/<project>/skills/<skill>/` (and list the skill in a toolbox). Run locally:
   `python scripts/skills_pipeline.py validate <project>`, `scan <project>`, `test-scripts <project>`.
2. Open a pull request: skills-release and `ci` run the offline checks; a reviewer reviews `SKILL.md`, the
   references and, as code, the scripts.
3. Merge: skills-release publishes and tests the candidates in dev and waits for approval with the release plan.
4. Approve: the candidates become the defaults; the integrity check confirms Foundry serves exactly Git.

### Agents on toolboxes

An agent lists its toolboxes in `agent.yaml` (toolboxes of its own project):

```yaml
toolboxes: [expense-policy]
```

| | Hosted agent | Prompt agent |
|---|---|---|
| What the pipeline does | sets `TOOLBOX_ENDPOINT` (and `TOOLBOX_NAME`, `TOOLBOX_NAMES`) in the version's environment | adds one MCP tool per toolbox to the version: the toolbox's endpoint (`<project endpoint>/toolboxes/<t>/mcp?api-version=v1`), `require_approval: never`, no connection |
| Skill versions | the toolbox's: each skill's default version, as Foundry serves it | the same: each skill's default version |
| A skill release reaches the agent | option 1: when Foundry starts a new container (e.g. the next agent version); option 2: on the next request | on the next request (no new agent version) |
| Scripts run | option 1: in the agent's own container; option 2: not run (read only) | in the toolbox's shell sandbox (network off) |
| Requires | `toolboxes:`; the agent identity's role (below) | `toolboxes:` with `shell: true` only: no harness, no role, any model (native or the admin connected model) |

**Hosted agents: two ways to use the toolbox's skills.** Both read the toolbox with the agent's own identity and get
what Foundry serves (each skill's default version); neither has a refresh of its own. Pick per use case:

| | Option 1: load once at startup | Option 2: Foundry native (Agent Framework `FoundryToolbox`) |
|---|---|---|
| How | at container start the agent reads the toolbox's skill list, downloads each skill's archive, checks every file against the SHA-256 the toolbox lists, unpacks it and serves it as file-based skills (`FileSkillsSource` with a script runner) | Agent Framework's toolbox skills provider reads the skills from the toolbox over MCP on every request |
| Skill scripts | **run**, in the agent's container (the model gets `run_skill_script`) | **not run**: Agent Framework never runs scripts it receives over MCP; scripts are readable text only |
| A promoted skill version reaches the agent | when Foundry starts a new container: the next agent version (any change to the agent), or a restart | on the next request |
| What the agent was evaluated with | exactly what it serves until its next container | the skills at evaluation time; a later skill release applies at once (gated by the skill's own tests and approval) |
| Code in the agent | about 80 lines (download, digest check, unpack, runner): see `expense-claim-agent/src/main.py` | three lines (below) |
| Use when | the skill's scripts do real work (calculations, formatting, validation) that should run as code | the skills are instructions and reference material, and new versions should apply at once |

**Option 1** (example: `projects/proj-default/agents/expense-claim-agent/`, built like basic-code-agent). Scripts run
with the container's Python, no shell, a 30-second limit, in the skill's folder. If the toolbox can't be reached at
startup, the agent tries again on the next request until the first load succeeds (and says it can't check the
claim instead of guessing meanwhile); after that its skills never change for that container. Its tool `skills_status`
shows what it loaded (files and SHA-256).

**Option 2** (same agent, skills straight from the toolbox):

```python
from agent_framework_foundry_hosting import FoundryToolbox      # reads TOOLBOX_ENDPOINT, set by the pipeline

toolbox = FoundryToolbox(credential, load_tools=False)          # the toolbox's skills only (it has no tools yet)
agent = Agent(client=FoundryChatClient(...), instructions=INSTRUCTIONS, tools=[toolbox],
              context_providers=[toolbox.as_skills_provider(disable_caching=True, disable_load_skill_approval=True,
                                                            disable_read_skill_resource_approval=True)],
              default_options={"store": False})
```

`disable_caching=True` makes every request read the toolbox, so the default version applies at once; leave it out to
read once per container (like option 1, without scripts). The approval switches are needed because a hosted agent
runs unattended (no one approves tool calls).

**Prompt agents** (example: `projects/proj-default/agents/expense-policy-agent/`, on toolbox `expense-policy` with
`shell: true`). The toolbox is an ordinary MCP tool
of the agent; its skills shell tool (above) lists the skills. The model loads a skill when the question matches its
description (or the instructions say to use it), follows it and runs its scripts in the sandbox. Checked in dev with
the native and the admin connected model: `expense-claim-check` loaded, `check_claim.py` run, answer from the
script's result. No Copilot harness (not enabled for this subscription) and no `harness:` key (`validate` refuses
it). Because the tool is the toolbox's consumer endpoint, a skill release or rollback reaches the agent on its next
request, without a new agent version: the skill is gated by its own tests and approval in skills-release, and the
agent's tests and evaluation run with the skills of the day at its next agent-deploy. A conversation in progress keeps
the skill text it already loaded. Requires toolboxes with `shell: true` (`validate` checks it), released by
skills-release: deploy stops with a message if the toolbox's default version in Foundry has no shell tool yet (merge
`shell: true`, approve skills-release, then run agent-deploy).

**A hosted agent's identity needs Foundry User on the Foundry project** to read its toolboxes (each agent has its own
Entra agent identity, `instance_identity` in Foundry; a prompt agent's toolbox tool is called by Foundry and needs no
role). deploy checks it for every hosted agent with `toolboxes` and, when it is
missing, stops with the exact command for an owner (the pipeline makes no role assignments), then re-run the job:

```bash
az role assignment create --assignee-object-id <agent identity> --assignee-principal-type ServicePrincipal \
  --role "Foundry User" --scope /subscriptions/<sub>/resourceGroups/<rg>/providers/Microsoft.CognitiveServices/accounts/<account>/projects/<project>
```

**Order and evaluation.** Live evaluation of a hosted agent is a scheduled evaluation of its traces (`live: every_hours, max_traces`; see `evaluators/README.md`), because Foundry's response rules are for prompt agents only. agent-deploy waits for this commit's skills-release run. A hosted agent is evaluated with
whatever its toolbox serves at that moment; a skill release itself is gated by the skill's own tests and approval,
and agent-eval's nightly report evaluates the served agents with the skills they then get.

## Call an agent through the gateway

The gateway is **transparent**: send exactly the request you would send to Foundry, with
`<gateway URL>/ai/<project>/<agent>/` in place of the agent's Foundry address and the **token(s) the agent's access
list asks for** ([Access to agents](#access-to-agents)). No subscription key. Body, query string (`api-version`,
`agent_session_id`), `traceparent`/`tracestate` and `x-client-*` headers pass through; Foundry's response comes back
unchanged (`x-agent-session-id`, `x-request-id`, …).

| Kind | Foundry, direct | Through the gateway |
|---|---|---|
| hosted | `{project URL}/agents/<agent>/endpoint/protocols/openai/responses?api-version=v1` | `{gateway}/ai/<project>/<agent>/endpoint/protocols/openai/responses?api-version=v1` |
| hosted | `…/agents/<agent>/endpoint/protocols/openai/conversations`, `…/endpoint/sessions[/{id}[:stop]]`, `…/endpoint/protocols/invocations` | the same suffix after `/<agent>/` |
| prompt | `{project URL}/openai/v1/responses` (+ `agent_reference`) | `{gateway}/ai/<project>/<agent>/openai/v1/responses` (the gateway sets `agent_reference`) |
| prompt | `{project URL}/openai/v1/conversations` | `{gateway}/ai/<project>/<agent>/openai/v1/conversations` |

```python
# OpenAI SDK against a hosted agent (access: [gateway]) through the gateway: the same code as against Foundry,
# another base URL and a token for the gateway's agent app
from azure.identity import DefaultAzureCredential
from openai import OpenAI
cred = DefaultAzureCredential()
client = OpenAI(base_url="https://apim-agents-3471ad.azure-api.net/ai/models-demo/basic-code-agent/endpoint/protocols/openai",
                api_key=cred.get_token(f"{AGENTS_APP_ID}/.default").token,   # Authorization: Bearer <agent app token>
                default_query={"api-version": "v1"})
conv = client.conversations.create()
client.responses.create(input="My favourite colour is teal.", conversation=conv.id)
client.responses.create(input="What is my favourite colour?", conversation=conv.id)   # "teal"

# access: [foundry]          → api_key = cred.get_token("https://ai.azure.com/.default").token   (as for Foundry)
# access: [gateway, foundry] → api_key = either of the two tokens
```

From a terminal: `az account get-access-token --scope <AGENTS_APP_ID>/.default` for the agent app, `--scope https://ai.azure.com/.default` for Foundry.

What the gateway adds (and the only differences from a direct call):

- **Who:** the agent's access checks ([Access to agents](#access-to-agents)): 401 for a missing or wrong token, 403
  `AGENT_NOT_ALLOWED` without the agent's role. Callers can't set `x-ms-user-identity` or `x-ms-user-isolation-key`.
  Foundry keeps **sessions and conversations per caller** in every mode.
- **Which version:** always the evaluated one. A session you create is bound to it, whatever `version_indicator` says.
- **Where:** only the agent's own endpoints; any other Foundry path gets `404 AGENT_PATH_NOT_ALLOWED`.
- **Limits and switches:** kill switches (503), rate limits and quotas **per caller** (429), content safety on model
  calls.
- **Correlation:** `x-correlation-id` on the response = yours, else your `traceparent` trace ID, else the gateway's.

Conversation history: pass `conversation` (or `previous_response_id`). A session (`agent_session_id`) keeps the
same sandbox and its files, not the chat history.

## Access to agents

Each agent lists in `agent.yaml` **which tokens it accepts** (`access`, default `[gateway]`). The caller sends **one**
token, in `Authorization`; with both listed, **either** kind works, and the gateway applies that kind's check. The
gateway (fragment `agent-caller`) enforces it on every call; anything else is refused before Foundry sees the call.

| Token | Check |
|---|---|
| `gateway` | a token for the **gateway's agent app** holding the app role `agent.<project>.<agent>` or `agent.<project>.all` |
| `foundry` | the caller's own **Foundry** token; Foundry checks the caller's Foundry role on the project (e.g. **Foundry Agent Consumer**) |

| `access` | Caller sends | Foundry sees | Use it when | Example |
|---|---|---|---|---|
| **`[gateway]`** (default) | `Authorization: Bearer <agent app token>` | APIM's identity (caller's object ID for sessions) | access is managed per agent in Entra; callers need no Foundry role | `basic-code-agent`, proj-default's agents |
| **`[foundry]`** | `Authorization: Bearer <Foundry token>` (as for Foundry) | the caller | callers already have Foundry roles on the project; access per project | `demo-assistant` |
| **`[gateway, foundry]`** | **either** token in `Authorization` | APIM's identity (gateway token) or the caller (Foundry token) | callers come from both sides: apps, agents and people given the agent's role, and people with Foundry roles on the project | `docs-assistant` |

Tokens come from the platform tenant only. Wrong or missing token: 401; agent app token without the role: 403
`AGENT_NOT_ALLOWED`; Foundry token without a Foundry role: Foundry's 401/403.
A role change applies with the caller's next token (tokens live about an hour); to stop an agent at once, use its kill
switch.

Listing `foundry` gives callers a Foundry role on the project; until the Foundry account accepts traffic only from
the gateway (private network), such a role also works against Foundry directly, without the gateway's version pinning,
limits and kill switches. Prefer `[gateway]` unless the agent must run as the caller.

### Agent registry entry (who may invoke an agent)

On every release, agent-deploy writes each agent's registry entry on the gateway: the APIM named value
**`agent-meta-<agent>`** (tag `agent-meta`), the agents' counterpart of the tools' `tool-meta-<project>-<tool>`. It is
the machine-readable record of what the agent is and **who may invoke it**, per access mode:

```json
{"project": "proj-default", "name": "expense-claim-agent", "owner": "finance-platform-team",
 "display_name": "Expense claim checker", "description": "...", "kind": "hosted", "version": "4",
 "endpoint": "https://<apim>.azure-api.net/ai/proj-default/expense-claim-agent", "access": "gateway",
 "invoke": {"gateway": {"role": "agent.proj-default.expense-claim-agent",
                        "any_of": ["agent.proj-default.expense-claim-agent", "agent.proj-default.all"],
                        "app_id": "<AGENTS_APP_ID>", "token_scope": "<AGENTS_APP_ID>/.default",
                        "granted_by": "an owner of the AI gateway's agent app (README: Grant access)"}},
 "kill_switch": "ks-agent-expense-claim-agent"}
```

`invoke` has a `gateway` entry (the app role on the gateway's agent app) when `access` lists `gateway`, and a
`foundry` entry (`Foundry Agent Consumer` on the agent's Foundry project, granted by a project owner) when it lists
`foundry`; an agent with `[gateway, foundry]` has both, and either one is enough. `version` is the version the
gateway serves. The entry is rewritten on every release, so it follows `agent.yaml` even when no new agent version
is created (a change of `access` alone). The same information is on the agent's Developer Portal page, and the
release summary lists each agent's role. The pipeline records the roles; it doesn't grant them (no Entra rights).

### The agent app and its roles

One Entra app per environment, **AI Gateway Agents (`<env>`)** (client ID in `AGENTS_APP_ID`; URI
`api://ai-gateway-agents-<env>`, or `api://<client ID>` where tenant policy requires it, as in dev), set up once by a tenant admin (ai-gateway: `scripts/setup_agents_app.py`). **Assignment required**
is on: an identity without any of its roles gets no token at all.

| Role | Allows | Created by |
|---|---|---|
| `agents.all` | every agent (platform; held by the pipeline identity for smoke tests) | `setup_agents_app.py` |
| `agent.<project>.all` | every agent of the project | an owner of the agent app: `python3 scripts/agent_pipeline.py roles [project ...]` |
| `agent.<project>.<agent>` | that agent (agents whose `access` lists `gateway`) | the same command; it also removes roles of agents that left the project |

Roles can be held by users, groups, apps and managed identities. **Everything in Entra happens outside the
pipelines**: an owner of the agent app creates the roles for the repository's agents (`python3
scripts/agent_pipeline.py roles`, with `az login` as that owner and `AGENTS_APP_ID` set; run it when an agent is
added or removed: agent-deploy's summary lists the roles each project needs), and agent owners with the enterprise
app's owners or a tenant admin decide who holds them. A new agent is callable once its role exists and is assigned;
until then callers can use `agent.<project>.all`.

### Grant access (outside the pipelines)

**Users and groups:** Entra admin center → Enterprise applications → *AI Gateway Agents (`<env>`)* → Users and groups
→ Add user/group → pick the role. (Groups need Entra ID P1.) Or with the CLI:

```bash
APP=<AGENTS_APP_ID>                        # GitHub variable AGENTS_APP_ID of the environment
SP=$(az ad sp show --id $APP --query id -o tsv)
ROLE=$(az ad sp show --id $APP --query "appRoles[?value=='agent.models-demo.basic-code-agent'].id" -o tsv)
WHO=<object ID of the user, group, or service principal>
az rest --method POST --url "https://graph.microsoft.com/v1.0/servicePrincipals/$SP/appRoleAssignedTo" \
  --body "{\"principalId\":\"$WHO\",\"resourceId\":\"$SP\",\"appRoleId\":\"$ROLE\"}"

# who holds what; remove one with DELETE .../appRoleAssignedTo/<id>
az rest --url "https://graph.microsoft.com/v1.0/servicePrincipals/$SP/appRoleAssignedTo" \
  --query "value[].{who:principalDisplayName,role:appRoleId,id:id}" -o table
```

**Foundry role (agents whose `access` lists `foundry`):** an Owner or Role Based Access Control Administrator of the agent Foundry account
assigns **Foundry Agent Consumer** on the project:

```bash
PROJECT_ID=/subscriptions/<FOUNDRY_SUBSCRIPTION_ID>/resourceGroups/<FOUNDRY_RESOURCE_GROUP>/providers/Microsoft.CognitiveServices/accounts/<FOUNDRY_ACCOUNT>/projects/<foundry.project>
az role assignment create --assignee <object ID> --role "Foundry Agent Consumer" --scope "$PROJECT_ID"
```

### Agents calling agents

An agent calls another agent through the gateway like any other caller, with **its own identity**: Foundry gives each
hosted agent an Entra **agent identity**, `<FOUNDRY_ACCOUNT>-<project>-<agent>-AgentIdentity` (checked in dev:
basic-code-agent's tokens carry it, not the project's managed identity). Access is therefore **per calling agent**.
Granting it is done **outside the pipelines**, as above:

1. The called agent's owner agrees; an owner of the agent app assigns the role `agent.<project>.<agent>` of the
   called agent to the **calling agent's identity**. Its object ID: Entra admin center → Enterprise applications →
   search `<project>-<agent>-AgentIdentity`, or `az ad sp list --display-name
   <FOUNDRY_ACCOUNT>-<project>-<agent>-AgentIdentity --query "[].id" -o tsv`, or ask the agent (basic-code-agent's
   tool `gateway_identity`). A called agent whose `access` lists only `foundry` needs a Foundry role on its project for
   the calling identity instead (and a Foundry token).
2. The calling hosted agent gets a token with `AI_GATEWAY_AGENTS_SCOPE` (set by the pipeline) and calls
   `AI_GATEWAY_URL`:

```python
import os, requests
from azure.identity import DefaultAzureCredential
token = DefaultAzureCredential().get_token(os.environ["AI_GATEWAY_AGENTS_SCOPE"]).token
r = requests.post(f"{os.environ['AI_GATEWAY_URL']}/ai/proj-default/leave-policy-agent/openai/v1/responses",
                  headers={"Authorization": f"Bearer {token}"}, json={"input": "How many days of annual leave?"})
```

Example: `basic-code-agent` may ask `proj-default/leave-policy-agent` and `proj-default/expense-policy-agent` (tool
`ask_agent`, `CALLABLE_AGENTS` in its `env/dev.env`). Its identity holds the role for leave-policy-agent only, so a
leave question gets the answer and an expense question is refused by the gateway (403 `AGENT_NOT_ALLOWED`): the list
in its settings says whom it may try, the gateway decides. The Postman demo and the demo app walk through both
([postman/README.md](postman/README.md)).

The called agent's model calls count against **its** project's model quota; its rate limits and quotas count per
calling identity. The called agent sees the calling agent, not the user behind it.

### Disable an agent's identity

Each Foundry agent has its own Entra agent identity (`<FOUNDRY_ACCOUNT>-<project>-<agent>-AgentIdentity`, type
`agentIdentity`). Disabling it stops Entra issuing tokens to it, so the agent can no longer call anything as itself:
models (hosted agents), its toolbox, tools and other agents through the gateway. Tokens it already holds work until
they expire (about an hour). Use it when the agent itself is suspect; to stop callers reaching it, use the
[kill-switch workflow](#the-kill-switch-workflow). An Entra admin runs (never the pipeline):

```bash
AGENT=expense-claim-agent; PROJECT=proj-default
ID=$(az ad sp list --display-name "az-aif-tst-model-npr-01-$PROJECT-$AGENT-AgentIdentity" --query "[0].id" -o tsv)
az rest --url "https://graph.microsoft.com/beta/servicePrincipals/$ID?\$select=displayName,accountEnabled"   # check
az rest --method PATCH --url "https://graph.microsoft.com/beta/servicePrincipals/$ID" --body '{"accountEnabled": false}'   # disable
az rest --method PATCH --url "https://graph.microsoft.com/beta/servicePrincipals/$ID" --body '{"accountEnabled": true}'    # enable
```

Disable the agent's identity, not the blueprint it was created from (Foundry's, shared by the project's agents).

## Add an agent

1. Copy an agent folder (prompt: `projects/proj-default/agents/leave-policy-agent`; code:
   `projects/models-demo/agents/basic-code-agent`) to `projects/<project>/agents/<new-agent>` (lowercase, digits,
   hyphens), and set its `model` and `judge_model` to the project's `<connection>/<model>`.
2. Edit `agent.yaml` (name must match the folder), the instructions or code, docs, evaluation dataset and smoke tests.
   Decide the PII check (`pii`: `redact`, `block`, `detect`, or leave it out to skip; see
   [PII check per agent](#pii-check-per-agent)).
3. Open a pull request; `ci` and the project's plan check it. Merge to deploy (stage dev).

## Add a project (use case)

A new use case is a new folder `projects/<project>/`. One merge creates its Foundry project, connects its models and
deploys its agents, in that order, with no workflow to add:

```
use-case-onboarding (project.yaml is new)          agent-deploy (waits for this commit's onboarding run)
  dev / onboard <project>                           dev / release agents <project>
    · Foundry project in the environment's            · a Foundry version per agent
      agent account                                   · evaluation gate, release plan (scores)
    · model API models/<project> (limits,             · approval (agent-<env>-release)
      content safety)                                 · agent API ai/<project> on the gateway
                                                      · live evaluation rules
                                                      · Developer Portal, smoke tests
    · allocation model-limit-<project>-<model>
    · AI Gateway connection <models.connection>
    · smoke test: an agent answers via each model
```

Tools under `projects/<project>/tools/` are published first by tool-deploy (onboarding waits for it).

### Use-case template

Create these files (replace `<project>`, `<agent>`, `<team>` and the TODOs). Names: lowercase letters, digits and
hyphens; the project name must be unique across every repository that deploys to the same platform, because it names
the Foundry project, the gateway API, the connections and the Terraform state.

```
projects/<project>/
  project.yaml
  project.md                          the project's page in the Developer Portal
  agents/<agent>/
    agent.yaml
    instructions.md                   what the agent does (prompt agent)
    docs.md                           the agent's page in the Developer Portal
    tests.yaml
    evals.yaml
```

`projects/<project>/project.yaml`

```yaml
name: <project>                          # = folder name
display_name: TODO
owner: <team>
foundry:
  project: <project>                     # created by use-case onboarding in the environment's agent account
gateway:
  path: ai/<project>                     # https://<apim>.azure-api.net/ai/<project>/<agent>/...
  product: agents-<project>              # created if missing; groups the project's agents in the Developer Portal
  rate_limit_per_minute: 60              # per caller, across the project's agents
  quota_per_day: 1000
docs_file: project.md
models:
  connection: <project>-models           # unique in the agent account (platform-models, proj-default-models are taken)
  # content_safety: {violence: 2}        # optional: stricter than the platform default (4)
  allowed:
    - name: gpt-5.4-mini                 # registered on the gateway (ai-gateway: model-platform-deployment)
      tokens_per_minute: 10000           # this project's share; must fit the model's free capacity
      tokens_per_day: 200000
# tools:
#   use: [<owner project>/<tool>]        # optional: tools published and shared with this project
```

`projects/<project>/agents/<agent>/agent.yaml`

```yaml
name: <agent>                            # = folder name
display_name: TODO
description: TODO one sentence on what the agent answers
owner: <team>
model: <project>-models/gpt-5.4-mini     # <connection>/<model>: models only through the gateway
instructions_file: instructions.md
access: [gateway]                        # tokens accepted (any one): [gateway] (default) | [foundry] | [gateway, foundry]
gateway:
  rate_limit_per_minute: 30              # per caller, for this agent
  quota_per_day: 500
docs_file: docs.md
tests_file: tests.yaml
evals_file: evals.yaml
```

`projects/<project>/agents/<agent>/tests.yaml` and `evals.yaml`

```yaml
# tests.yaml: smoke tests through the gateway after each release
- input: "Reply with the single word OK."
  must_contain_any: ["OK"]
```

```yaml
# evals.yaml (schema 2, evaluators/README.md): each evaluator must reach its min_pass_rate on the golden set, or the
# gateway keeps the previous version. Golden rows in eval/golden.jsonl: {"id", "query", "ground_truth", ...}
schema: 2
judge_model: <project>-models/gpt-5.4-mini
datasets:
  - {name: <agent>-golden, version: "1", path: eval/golden.jsonl}   # at least 3 rows
evaluators:
  - {name: relevance,          type: builtin, ref: builtin.relevance}
  - {name: violence,           type: builtin, ref: builtin.violence}
  - {name: answer-correctness, type: prompt,  ref: platform-answer-correctness, source: evaluators/prompt/answer-correctness.md, threshold: 4}
gate:
  min_pass_rate: {default: 0.8, violence: 1.0}
  max_regression: 0.2
live:                                    # optional: score a sample of production answers
  sampling_rate: 10
  max_hourly_runs: 20
  evaluators: [relevance, violence]
```

For a **hosted** (container) agent, start from `projects/models-demo/agents/basic-code-agent/` (`kind: hosted`,
`container:`, `src/` with the code, `Dockerfile` and `.dockerignore`) and ask the platform team to grant the new
project's managed identity **AcrPull** on the environment's container registry before the first merge: the pipeline
can't grant roles, and without it the agent version fails to start (the pipeline stops before the gateway changes).
Details: [Hosted agents as container images (ACR)](#hosted-agents-as-container-images-acr). Prompt agents need
nothing extra.

### Where a new project can stop

All of these are caught before anything changes in Azure:

| Check | Caught by |
|---|---|
| names match folders; required files; at least one smoke test; an evaluation with at least 3 queries | `ci` on the pull request |
| the model connection name is already used by another project | `ci` and the onboarding plan |
| the Foundry project name is already used by another project | `ci` and the onboarding plan |
| the model isn't registered, or not enough free capacity | onboarding plan on the pull request |
| a tool in `tools.use` isn't published or isn't shared with this project | onboarding plan |

Callers need no subscription key: access is the agent's `access` list ([Access to agents](#access-to-agents)); give
callers the role `agent.<project>.all` for every agent of a project, or one agent's role.

## Use cases in another repository

A use-case team can keep its projects in its own repository instead of this one. Everything a project needs from the
platform is on the platform itself (the gateway registry, the shared policy fragments, the environment's Foundry
account), so another repository works the same way, but **it needs its own pipeline setup**:

| Set up in the other repository | How |
|---|---|
| The pipelines | copy `.github/` (workflows `tool-deploy`, `use-case-onboarding`, `agent-deploy`, `ci`, the units `_tool`, `_project`, `_agents`, the actions), `scripts/`, `onboarding/`, `tool-deploy/` and `templates/` from this repository; its projects go under `projects/` (use-case template above). Keep the copy in step with this repository's releases |
| GitHub environments | `model-dev`, `agent-dev` (and `-uat`, `-prd`, each with required reviewers), and `agent-<env>-release` per environment for the release approval (`scripts/set_release_reviewers.sh`): `scripts/set_github_environment.sh <env> KEY=VALUE ...` with the **same** platform coordinates as here ([variables](#environment-settings-github-variables)) |
| Azure sign-in | the platform team adds a federated credential per GitHub environment of the new repository on the pipeline identity (subject `repo:<owner>/<repository>:environment:<model\|agent>-<env>`), or gives the team its own identity with the same [permissions](#permissions); then `AZURE_CLIENT_ID` on each GitHub environment |
| Hosted agents | `ACR_NAME` on its `agent-<env>` environments (the platform's registry for that environment), and AcrPull on that registry for each of its projects' identities (platform team) |

Rules across repositories:
- **Unique names.** Project names, Foundry project names and model connection names must be unique across every
  repository on the platform: the offline checks only see their own repository, and the gateway, Foundry and the
  Terraform state are shared. Prefix them with the team (for example `hr-leave-assistant`).
- **Model capacity** is shared: the onboarding plan reads every project's allocation from the gateway, whichever
  repository it came from.
- **Tools** from another repository are used through the gateway registry (`tools.use: [<owner>/<tool>]`), once the
  owner shares them with your Foundry project ([Tools](#tools-project-owned-mcp-servers)).
- **Order across repositories** is not automatic: a project that uses another repository's tool can only be
  onboarded once that tool is published (the onboarding plan stops with a clear message until then).

## Version served and stopping an agent

- **Version served:** the named value `agent-version-<agent>`. Only the pipeline moves it, and only to a version
  that passed evaluation in the same run. To roll back, set it to an earlier version (or revert in Git and merge).
  Hosted agents: the agent endpoint's version selector in Foundry serves it (set by the same step); roll back by
  reverting in Git and merging, so both move together.
- **Stop an agent:** set its kill switch `ks-agent-<agent>` to `suspended` with the
  [kill-switch workflow](#the-kill-switch-workflow); callers get `503 AI_ROUTE_SUSPENDED`. agent-deploy creates the
  switch as `active`. A release re-enables only the agents it switches to a **new version** (evaluated and approved):
  releasing a fixed version brings a suspended agent back. Every other agent keeps its state, so an unrelated change
  to the project never re-enables a suspended agent; the smoke test skips suspended agents.
- **Status in the Developer Portal:** each of the agent's pages starts with its status, **Active** or **Suspended**
  (since when and why). The kill-switch workflow writes it on suspend and activate and republishes the portal; a
  release keeps it, or writes "Active since … (version N released)" when the release re-enabled the agent.
  The model and global kill switches are the gateway repository's.

### The kill-switch workflow

Actions > **kill-switch** > Run workflow:

| Input | |
|---|---|
| environment | dev, uat or prd (each has its own APIM) |
| action | `status`: list every kill switch in that APIM and its state (read only) · `suspend`: at once · `activate`: after a reviewer approves |
| name | the switch, typed by hand: `ks-agent-<agent>` or `ks-tool-<project>-<tool>` (run `status` to see them). The run fails if that APIM has no such switch |
| reason | reason or incident number, required for `suspend` and `activate`; also shown on the agent's Developer Portal pages, so keep it to an incident number or a short public reason |

| Action | What happens |
|---|---|
| `suspend` | runs at once (an emergency action): the named value becomes `suspended`, callers get `503 AI_ROUTE_SUSPENDED`; nothing else changes (versions, access, the agent itself). An agent's portal pages then show "Suspended since … (reason)" and the portal is republished |
| `activate` | waits for a reviewer in `agent-<env>-release` (the release approvers), then the named value becomes `active`; an agent's portal pages show "Active since … (reason)" |
| `status` | the table of every `ks-*` switch in that APIM: this repository's (`ks-agent-*`, `ks-tool-*`) and the gateway's (`ks-model-*`, `ks-gateway-all`, read only here) |

Each change's summary records the switch, before → after, who ran it and the reason, the portal pages it updated,
then the full status table. Running `suspend` or `activate` on a switch already in that state changes nothing but
adds the status line to the pages if it is missing. Tool switches (`ks-tool-*`) change no portal page: tool pages
are managed by tool-deploy's Terraform. A suspended agent is also re-enabled by agent-deploy when a new version of it
is released (see [Version served and stopping an agent](#version-served-and-stopping-an-agent)).
Only this repository's switches can be changed (`ks-agent-*`, `ks-tool-*`); model and gateway switches are refused
(the ai-gateway repository changes them). In uat and prd, the job also waits for `agent-uat`/`agent-prd`'s own
reviewers, so a suspend there is approved too. Local equivalent: `python scripts/kill_switch.py status | suspend
<name> <reason> | activate <name> <reason>` with the environment's `APIM_*` variables.

To cut an agent off from everything it calls (models, tools, toolboxes, other agents) instead of from its callers,
disable its Entra agent identity ([Disable an agent's identity](#disable-an-agents-identity)).

## Environments

| Environment | Resources (today) | GitHub environments | Approval | Projects |
|---|---|---|---|---|
| **dev** | subscription `scbx-testing`: APIM `apim-agents-3471ad`, agent Foundry account `az-aif-tst-model-npr-01` (models in the gateway's models-only account `aif-tst-models-3471ad`) | `model-dev`, `agent-dev`, `agent-dev-release` | agent releases (`agent-dev-release`) | models-demo, proj-default |
| **uat** | the same as dev until uat resources exist | `model-uat`, `agent-uat`, `agent-uat-release` | required reviewers | none yet |
| **prd** | the same as dev until prd resources exist | `model-prd`, `agent-prd`, `agent-prd-release` | required reviewers | none yet |

Pipeline identity: `id-promptops-pipeline`, with a federated credential per GitHub environment
(`repo:<owner>/agent-deployment:environment:<model|agent>-<env>`; none for `agent-<env>-release`, whose job doesn't sign
in). In the gateway repository this platform is its
`test` environment.

**Give uat or prd their own resources:**
1. The platform team creates them (the gateway repository's platform stack and pipelines).
2. Create a pipeline identity for the environment with a federated credential for each of its GitHub environments
   and the [permissions](#permissions).
3. `scripts/set_github_environment.sh <env> KEY=VALUE ...` with the new coordinates and `AZURE_CLIENT_ID`, and
   `scripts/set_release_reviewers.sh <env> <reviewers>` for the release approval.
4. Add the environment to the repository variable `PLATFORM_ENVIRONMENTS` (e.g. `dev,uat,prd`); the next release tag
   promotes every project that doesn't restrict it.

The gateway repository's sandbox (`gateway/sandbox`) is a separate, disposable copy of the platform for trying
platform changes; no project deploys to it.

## Run locally

```bash
pip install -r scripts/requirements.txt
az login
# The environment's variables, as the pipeline gets them (agent-<env> holds the same set)
eval "$(gh variable list --env model-dev --json name,value -q '.[] | "export \(.name)=\(.value)"')"
for v in APIM_SUBSCRIPTION_ID APIM_RESOURCE_GROUP APIM_NAME MODELS_PRODUCT FOUNDRY_SUBSCRIPTION_ID FOUNDRY_RESOURCE_GROUP FOUNDRY_ACCOUNT; do
  export TF_VAR_$(echo $v | tr A-Z a-z)="${!v}"; done

python scripts/agent_pipeline.py validate           # offline checks of every definition
python scripts/pipeline_plan.py agents --base HEAD~1   # what agent-deploy would deploy for this commit (also: tools, onboarding)

# onboarding plan (tool-deploy/terraform works the same way, state tool-<project>-<tool>-<env>.tfstate)
cd onboarding/terraform
terraform test                                      # mocked plan tests, no Azure access
terraform init -backend-config="resource_group_name=$TF_STATE_RESOURCE_GROUP" -backend-config="storage_account_name=$TF_STATE_STORAGE_ACCOUNT" \
  -backend-config="container_name=$TF_STATE_CONTAINER" -backend-config="key=ai-gateway-model-access-proj-default-dev.tfstate" \
  -backend-config="use_azuread_auth=true"
terraform plan -var environment=dev -var project=proj-default
cd ../..
python scripts/model_smoke.py access proj-default
python scripts/tool_smoke.py models-demo ms-learn

# agents
python scripts/agent_pipeline.py deploy   proj-default
python scripts/agent_pipeline.py evaluate proj-default
python scripts/agent_pipeline.py release-plan proj-default   # what register would switch to, with the scores
python scripts/agent_pipeline.py register proj-default
python scripts/agent_pipeline.py smoke    proj-default

# skills (the first three offline)
python scripts/skills_pipeline.py validate proj-default
python scripts/skills_pipeline.py scan proj-default
python scripts/skills_pipeline.py test-scripts proj-default
python scripts/skills_pipeline.py check proj-default            # integrity: Foundry serves exactly what Git has
```
