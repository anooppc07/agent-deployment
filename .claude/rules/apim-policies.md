---
paths:
  - "templates/**"
  - "**/*.xml.tftpl"
---

# APIM policies

- Every section of a policy starts with `<base />`, before any comment: Azure Policy denies it otherwise. Check with
  `python scripts/check_apim_policies.py`.
- In `templates/agent-operation-policy.xml` the caller check runs before `project-inbound`, which replaces the token.
- Policies set context variables and include the shared fragments by name. A new fragment must be deployed from
  `ai-gateway` first.
- A change here redeploys every project.
