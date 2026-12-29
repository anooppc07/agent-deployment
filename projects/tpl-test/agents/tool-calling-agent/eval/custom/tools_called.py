"""Did the agent call the tools the row expects? Row: "expected": {"tools": ["microsoft_docs_search"]}. No tools expected: passes."""


def called_tools(case):
    """Names from what Foundry recorded about the call: the tool_calls messages, or the output items of the response."""
    names = set()
    for message in case.get("tool_calls") or []:
        content = message.get("content") if isinstance(message, dict) else None
        for part in content if isinstance(content, list) else []:
            if isinstance(part, dict) and part.get("type") == "tool_call":
                names.add(part.get("name"))
    for item in case.get("output_items") or []:
        if isinstance(item, dict) and item.get("type") in ("mcp_call", "function_call"):
            names.add(item.get("name"))
    return names - {None}


class ToolsCalledMetric:
    def __init__(self, threshold=1.0, **kwargs):
        self.threshold, self.score, self.reason, self.success = threshold, 0.0, "", False

    def measure(self, case, llm=None):
        wanted, called = set((case.get("expected") or {}).get("tools") or []), called_tools(case)
        self.score = len(wanted & called) / len(wanted) if wanted else 1.0
        self.success = self.score >= self.threshold
        self.reason = f"expected {sorted(wanted)}, called {sorted(called)}"
        return self.score
