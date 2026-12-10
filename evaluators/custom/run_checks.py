"""Custom evaluators (run by the pipeline) that check the call itself rather than the answer: its tokens, its latency,
and, from the call's telemetry, that it went through the AI gateway with Content Safety. Same shape as every custom
evaluator: __init__(threshold, **kwargs), measure(case, llm=None) -> score, then .score / .reason / .success.

case fields used here: usage, latency_ms (what Foundry recorded) and telemetry.spans() (the call's trace in App
Insights). See evaluators/README.md, "Writing evaluators"."""


class _Metric:
    def __init__(self, threshold: float = 1.0, **kwargs):
        self.threshold = threshold
        self.kwargs = kwargs
        self.score, self.reason, self.success = 0.0, "", False

    def _done(self, ok, reason):
        self.score, self.reason = (1.0 if ok else 0.0), reason
        self.success = self.score >= self.threshold
        return self.score


class TokenBudgetMetric(_Metric):
    """kwargs: max_total_tokens. Passes when the call (prompt + completion, all model turns) stays within it."""

    def measure(self, case, llm=None):
        usage, limit = case.get("usage") or {}, int(self.kwargs.get("max_total_tokens", 4000))
        total = int(usage.get("total_tokens") or 0)
        return self._done(0 < total <= limit, f"{total} tokens (prompt {usage.get('prompt_tokens')}, "
                                              f"completion {usage.get('completion_tokens')}); budget {limit}")


class LatencyBudgetMetric(_Metric):
    """kwargs: max_ms. Passes when the agent answered within it (as Foundry measured the call)."""

    def measure(self, case, llm=None):
        ms, limit = case.get("latency_ms"), float(self.kwargs.get("max_ms", 10000))
        if ms is None:
            return self._done(False, "no latency recorded")
        return self._done(float(ms) <= limit, f"{float(ms):.0f} ms; budget {limit:.0f} ms")


class GatewayPathMetric(_Metric):
    """From the call's telemetry: the agent's model calls reached the model through the AI gateway, and the gateway
    ran both Content Safety checks (Prompt Shields and text analysis) on every one of them. Needs telemetry
    (TELEMETRY_WORKSPACE_ID); without it the pipeline reports it as not measured (needs_telemetry)."""

    needs_telemetry = True

    def measure(self, case, llm=None):
        spans = case["telemetry"].spans()
        turns = [s for s in spans if str(s.get("name", "")).startswith("chat ")]     # one per agent turn, not per call
        gateway = [s for s in spans if str(s.get("role", "")).startswith("apim-") and s.get("type") == "AppRequests"
                   and "/models/" in str(s.get("name"))]
        shield = sum("/contentsafety/text:shieldPrompt" in str(s.get("name")) for s in spans)
        analyze = sum("/contentsafety/text:analyze" in str(s.get("name")) for s in spans)
        # 429: the gateway's token limit refused the request before Content Safety ran (the gateway doing its job;
        # the agent retries). Only the requests the gateway let through must carry both checks.
        throttled = [s for s in gateway if str(s.get("result_code")) == "429"]
        served = [s for s in gateway if str(s.get("result_code")) != "429"]
        # A classic ML model called as a tool (.../deployments/<model>/score): rows, not text, so the gateway runs no
        # Content Safety on it. It must still go through the gateway and succeed.
        scored = [s for s in served if str(s.get("name", "")).rstrip("/").endswith("/score")]
        checked = [s for s in served if s not in scored]
        problems = []
        if not spans:
            problems.append("no telemetry found for the call")
        elif turns and not gateway:
            problems.append("model calls without a gateway request")
        if checked and (shield < len(checked) or analyze < len(checked)):
            problems.append(f"{len(checked)} gateway model requests let through, Content Safety checks: "
                            f"{shield} shieldPrompt, {analyze} analyze")
        failed = [s for s in served if str(s.get("result_code")) not in ("200", "201")]
        if failed:
            problems.append(f"{len(failed)} gateway model request(s) failed")
        if gateway and not served:
            problems.append(f"all {len(gateway)} gateway model requests were refused by the token limit (429)")
        note = f"; {len(throttled)} more refused by the token limit (429) and retried" if throttled else ""
        return self._done(not problems, "; ".join(problems) or
                          f"{len(checked)} model call(s) through the gateway, each checked by Content Safety"
                          + (f", {len(scored)} classic ML model call(s) through the gateway" if scored else "") + note)
