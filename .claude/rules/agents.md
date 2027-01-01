---
paths:
  - "projects/*/agents/**"
  - "evaluators/**"
  - "scripts/agent_pipeline.py"
  - "scripts/eval_pipeline.py"
  - ".github/workflows/_agents.yml"
  - ".github/workflows/agent-*.yml"
---

# Agents and evaluations

- `kind: prompt` is `instructions.md` plus a model. `kind: hosted` is a container built from `src/`.
- An agent names its model `<connection>/<model>`.
- `evals.yaml` with `schema: 2` is run by `scripts/eval_pipeline.py` in its own environment, `.venv-eval` with
  `scripts/requirements-eval.txt`, because it needs a newer `azure-ai-projects`.
- CI doesn't run the Go agents' unit tests. Run `go test ./...` in the agent's `src/` after a change.
- `agent-<env>-release` needs required reviewers (`scripts/set_release_reviewers.sh`). Without them the approve job fails.
