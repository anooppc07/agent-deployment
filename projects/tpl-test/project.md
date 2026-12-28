## Template test (sandbox)

Agents from the **platform-templates** catalogue, deployed to the sandbox to check them against the real AI gateway.
They run in their own Microsoft Foundry project, **tpl-test**, and use platform models through the gateway.

**Owner:** AI platform team · **Status:** test. Not for use by other teams.

### Calling an agent

- **instruction-based-agent** (`access: [gateway]`): `POST /ai/tpl-test/instruction-based-agent/openai/v1/responses` with a token for
  the gateway's agent app. The caller needs the role `agent.tpl-test.instruction-based-agent`.
- **custom-code-agent** (hosted, `access: [gateway]`): `POST /ai/tpl-test/custom-code-agent/endpoint/protocols/openai/responses?api-version=v1`.
  The caller needs the role `agent.tpl-test.custom-code-agent`.
- **basic-prompt-agent** (`access: [foundry]`): `POST /ai/tpl-test/basic-prompt-agent/openai/v1/responses` with a Foundry token
  (`https://ai.azure.com/.default`). The caller needs **Foundry Agent Consumer** on the `tpl-test` Foundry project.
