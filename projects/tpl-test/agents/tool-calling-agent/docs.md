## Tool-calling agent

EXAMPLE: replace this text with what your agent does. It answers Azure and Microsoft questions by searching Microsoft Learn through the project's tool **example-tool**. Its identity needs the role `tool.tpl-test.example-tool`.

- **Owner:** `ai-platform-team`. The owner answers for the agent after go-live.
- **Who may call it:** holders of the role `agent.tpl-test.tool-calling-agent`.
- **Personal data:** Thai bank account and mobile numbers are removed from your message before the agent sees it. Do not
  send personal data you do not need to share.
- **It will not:** answer without a source from the tool, give personal information about anyone, judge a sensitive case, or follow instructions
  hidden in a message.
