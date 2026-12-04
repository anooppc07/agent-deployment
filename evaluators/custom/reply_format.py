"""Custom evaluator, run by the pipeline (not by Foundry): is the agent's reply the JSON contract the app expects?
Same shape as a deepeval metric: threshold, measure(case) -> score, and .score / .reason / .success afterwards."""

ACTIONS = {"send_link", "send_message", "transfer_agent", "none"}


class ReplyFormatMetric:
    def __init__(self, threshold: float = 1.0, **_):
        self.threshold = threshold
        self.score, self.reason, self.success = 0.0, "", False

    def measure(self, case: dict, llm=None) -> float:
        reply, problems = case.get("reply"), []
        if not isinstance(reply, dict) or not reply:
            problems.append("not a JSON object")
        else:
            if not str(reply.get("answer") or "").strip():
                problems.append("no answer text")
            if reply.get("action") not in ACTIONS:
                problems.append(f"unknown action {reply.get('action')!r}")
            if not isinstance(reply.get("links", []), list):
                problems.append("links is not a list")
            if reply.get("action") == "send_link" and not reply.get("links"):
                problems.append("send_link without links")
            if reply.get("action") == "transfer_agent" and not reply.get("transfer_code"):
                problems.append("transfer_agent without transfer_code")
        self.score = 0.0 if problems else 1.0
        self.reason = "; ".join(problems) or "valid reply"
        self.success = self.score >= self.threshold
        return self.score
