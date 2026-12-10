"""Code evaluator (runs in Foundry's sandbox): did the agent call the tools the row expects?

Row: "expected": {"tools": ["microsoft_docs_search", ...]} (names, any order). No expected.tools: 1.0.
Score: the share of expected tools the agent called (1.0 = all of them).

What Foundry passes for an agent run: `sample` is empty; `item` holds the dataset row (nested fields as JSON strings)
plus what Foundry recorded, among them "response" (the answer text) and "sample.tool_calls": a list of messages,
assistant entries with content [{"type": "tool_call", "name", "arguments", "tool_call_id"}] and tool entries with
content [{"type": "tool_result", "tool_result"}]."""
import json


def _load(value, default):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return default
    return value if value is not None else default


def called_tools(item):
    names = []
    for message in _load((item or {}).get("sample.tool_calls"), []):
        for part in (message or {}).get("content") or []:
            if isinstance(part, dict) and part.get("type") == "tool_call" and part.get("name"):
                names.append(part["name"])
    return names


def grade(sample: dict, item: dict) -> float:
    expected = _load((item or {}).get("expected"), {}) or {}
    wanted = set(expected.get("tools") or [])
    if not wanted:
        return 1.0
    return len(wanted & set(called_tools(item))) / len(wanted)
