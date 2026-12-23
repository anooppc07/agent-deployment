# Microsoft Learn docs (tool)

Gives agents in **<project>** search and read access to Microsoft Learn documentation through Microsoft's public
MCP server (`https://learn.microsoft.com/api/mcp`), fronted by the AI gateway. Replace this page with your own tool's.

| MCP tool | Impact | What it does |
|---|---|---|
| `microsoft_docs_search` | read | Searches Microsoft Learn and returns relevant excerpts with their URLs |
| `microsoft_docs_fetch` | read | Returns a Microsoft Learn page as markdown |

`microsoft_code_sample_search` is also on the server but is not exposed: the gateway refuses calls to it.

**Use it:** add `<project>/example-tool` to `tools.use` in your `project.yaml`, then in an agent (`agent.yaml`):

```yaml
tools:
  - tool: example-tool
    allowed_tools: [microsoft_docs_search]
```

**Owner:** `<your-team>`. The server is public and needs no credentials, so there is no backend access to grant.
