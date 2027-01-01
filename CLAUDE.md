# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Project repository of the AI platform: onboards use cases and deploys their agents behind the AI gateway (Azure API
Management, APIM). The gateway, model hosting and shared policy live in the separate `ai-gateway` repository.

Read `docs/ARCHITECTURE.md` before exploring files. `README.md` is long: find the heading, then read only that section.
Rules for a folder are in `.claude/rules/` and load when you open a matching file.

## Commands

CI runs these with Python 3.12 and Terraform 1.14.9. None needs Azure.

```bash
pip install -r scripts/requirements.txt
python scripts/check_apim_policies.py
python scripts/agent_pipeline.py validate    # one project: validate models-demo
python scripts/skills_pipeline.py validate   # also: scan, test-scripts

S=onboarding/terraform                       # and tool-deploy/terraform
terraform -chdir=$S fmt -check -recursive
terraform -chdir=$S init -backend=false -input=false
terraform -chdir=$S test                     # one file: -filter=tests/plan.tftest.hcl
```

## Invariants

- A merge to `main` deploys to dev. `python scripts/pipeline_plan.py agents --base HEAD~1` (also `tools`, `onboarding`,
  `skills`) shows what a commit would deploy.
- The gateway serves only agent versions that passed evaluation and were approved by a reviewer.
- Agents reach models and tools only through the gateway.
- This repository reads the model registry and policy fragments from APIM, never from the `ai-gateway` files.
- The pipeline has no Entra rights. An owner of the agent app creates agent roles (`agent_pipeline.py roles`).
- The README's examples use `proj-default`, which isn't in this repository. Use a folder under `projects/`.
