## Template test (sandbox)

Agents from the **platform-templates** catalogue, deployed to the sandbox to check them against the real AI gateway.
They run in their own Microsoft Foundry project, **tpl-test**, and use platform models through the gateway.

**Owner:** AI platform team · **Status:** test. Not for use by other teams.

### Calling an agent

`POST /ai/tpl-test/{agent}/responses` with the user's question. The caller's own Microsoft Foundry role decides who may call
(`access: [foundry]`): send a Foundry token (`Authorization: Bearer <token>` for `https://ai.azure.com/.default`), and the caller
needs **Foundry Agent Consumer** on the `tpl-test` Foundry project. The sandbox has no gateway agent app, so there is no
`agent.tpl-test.<agent>` role to grant.
