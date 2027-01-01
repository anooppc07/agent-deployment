---
paths:
  - "projects/*/project.yaml"
  - "projects/*/tools/**"
  - "onboarding/**"
  - "tool-deploy/**"
---

# Projects and tools

- `tokens_per_minute` is a share of the model's capacity across all projects. The plan refuses more than what is free.
- The first model in `models.allowed` is the one the tool tests use (`scripts/tool_smoke.py`).
- `models.connection` must be unique in the agent Foundry account.
