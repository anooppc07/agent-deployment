# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Project repository of the AI platform: onboards use cases (a Foundry project, a model API and tools per project) and
deploys their agents behind the AI gateway (Azure API Management, APIM). The gateway, model hosting and shared policy
fragments live in the separate `ai-gateway` repository. `README.md` is the reference; read the matching section before
changing a pipeline.

## Commands

CI (`.github/workflows/ci.yml`) runs these, with Python 3.12 and Terraform 1.14.9. None needs Azure.

```bash
pip install -r scripts/requirements.txt
python scripts/check_apim_policies.py
python scripts/agent_pipeline.py validate                 # every project; add a name for one: validate models-demo
python scripts/skills_pipeline.py validate                # also: scan, test-scripts; each takes a project name

# each stack: onboarding/terraform, tool-deploy/terraform
S=onboarding/terraform
terraform -chdir=$S fmt -check -recursive
terraform -chdir=$S init -backend=false -input=false
terraform -chdir=$S test                                  # mocked plan tests
terraform -chdir=$S test -filter=tests/plan.tftest.hcl    # one test file
```

CI only byte-compiles the Python files of hosted agents. Go agents have unit tests that CI doesn't run, so run them
yourself in `projects/<project>/agents/<agent>/src`: `go test ./...`, or `go test -run TestName ./foundryhost`.

`python scripts/pipeline_plan.py agents --base HEAD~1` (also `tools`, `onboarding`, `skills`) shows what a commit would
deploy. Deploy, evaluate and smoke commands need Azure (README, "Run locally"); `proj-default` in the README's examples
isn't in this repository, so use a folder under `projects/`.

## Architecture

**A merge to `main` deploys to dev.** The path decides the pipeline:

| Changed | Pipeline |
|---|---|
| `projects/<p>/tools/`, `tool-deploy/` | `tool-deploy` |
| `projects/<p>/project.yaml`, `onboarding/` | `use-case-onboarding`; `project.yaml` also starts `agent-deploy` |
| `projects/<p>/skills/`, `projects/<p>/toolboxes/` | `skills-release` |
| the rest of `projects/<p>/`, `templates/` | `agent-deploy` |

Changing `onboarding/`, `tool-deploy/` or `templates/` redeploys every project. For one commit the order is tools, then
onboarding, then agents (`scripts/wait_for_runs.py`); agents also wait for skills. Tags `v*` promote to uat and prd, for
stages in the repository variable `PLATFORM_ENVIRONMENTS`. Files starting with `_` in `.github/workflows/` are the
reusable units.

**Agent release** (`_agents.yml`, mostly `scripts/agent_pipeline.py`): deploy creates Foundry versions, the evaluation
gate scores them, a reviewer approves in `agent-<env>-release`, then `register` pins the gateway to exactly the
evaluated versions. A failed evaluation or a rejected approval leaves the previous version served. APIM and Foundry
hold the state of agents and skills; only onboarding and tools use Terraform state.

**Agent kinds** (`kind` in `agent.yaml`): `prompt` is `instructions.md` plus a model; `hosted` is a container built from
`src/`. Agents name their model `<connection>/<model>` and reach it only through the gateway.

**Evaluations.** `evals.yaml` with `schema: 2` uses `scripts/eval_pipeline.py` and the shared `evaluators/`. It runs in its
own environment, `.venv-eval` with `scripts/requirements-eval.txt`, because it needs a newer `azure-ai-projects`.

**Contract with `ai-gateway`.** This repository reads the model registry (`model-meta-*`) and policy fragments from APIM,
never that repository's files. Policies here set context variables and include the fragments by name, so a new fragment
must be deployed there first.

**Model changes.** `model-adoption.yml` (daily) reads the registry and opens draft pull requests that move projects to
a validated replacement, or off a retiring model.

## Rules that are easy to break

- Every section of an APIM policy starts with `<base />`, before any comment: Azure Policy denies it otherwise. In
  `templates/agent-operation-policy.xml` the caller check must run before `project-inbound`, which replaces the token.
- `tokens_per_minute` in `project.yaml` is a share of the model's capacity across all projects. The plan refuses a
  request above what is free.
- The first model in `models.allowed` is the one the tool tests use (`scripts/tool_smoke.py`).
- `models.connection` must be unique in the agent Foundry account.
- The pipeline has no Entra rights: an owner of the agent app creates agent roles with `agent_pipeline.py roles`.
- `agent-<env>-release` needs its reviewers (`scripts/set_release_reviewers.sh`) before the first run, or GitHub creates
  it without any and releases go through unapproved.
