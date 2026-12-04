import json


def _text(src):
    """Answer text from a sample: output_text, or the last assistant entry of output (agent target runs)."""
    text = src.get("output_text") or src.get("response") or ""
    if text:
        return text
    for o in [o for o in src.get("output") or [] if isinstance(o, dict) and o.get("role") == "assistant"][-1:]:
        content = o.get("content")
        if isinstance(content, str):
            try:                                   # content can arrive as a JSON string of parts
                parts = json.loads(content)
                content = parts if isinstance(parts, list) else content
            except ValueError:
                pass
        if isinstance(content, str):
            text += content
        else:
            for c in content or []:
                text += (c.get("text") or "") if isinstance(c, dict) else str(c)
    return text


def _reply(sample, item):
    """The agent's reply (a JSON object as text), from wherever this Foundry release puts it."""
    for src in (sample or {}, (item or {}).get("sample") or {}, item or {}):
        text = _text(src)
        if text:
            break
    else:
        return {}
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`").split("\n", 1)[-1]
    try:
        start, end = text.index("{"), text.rindex("}") + 1
        return json.loads(text[start:end])
    except ValueError:
        return {}


def _expected(item):
    """The row's expected outcome; Foundry rows carry it as a JSON string (flat rows), the repo as an object."""
    exp = (item or {}).get("expected") or {}
    if isinstance(exp, str):
        try:
            exp = json.loads(exp) or {}
        except ValueError:
            exp = {}
    return exp


def grade(sample: dict, item: dict) -> float:
    """1.0 when the transfer code matches (or, when no transfer is expected, when the agent transferred no one)."""
    transfer = _expected(item).get("transfer") or {}
    expected = (transfer.get("code") or "").strip().lower() or None
    got = _reply(sample, item).get("transfer_code")
    got = str(got).strip().lower() if got not in (None, "", "null") else None
    return 1.0 if got == expected else 0.0
