"""The Invocations protocol. You own the request and the reply; this is the contract callers see.

Request:  {"input": "text", "stream": false}
Reply:    {"output": "text"}
Stream:   server-sent events, each `data: {"type": "delta", "text": "..."}`, then `data: {"type": "done"}`,
          or `data: {"type": "error", "message": "..."}` if the model fails part way
Errors:   {"error": {"code": "...", "message": "..."}} with status 400 or 502

KEEP the caller's text in the field `input`: the gateway's personal-data check reads that field, and does not see text you put
in fields with other names or in a body that is not JSON.
"""
import json

from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse

from guards import MODEL_FAILED

MAX_CHARS = 20_000


def _error(status: int, code: str, message: str) -> Response:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


def _event(**data) -> str:
    return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"


def make_handler(agent):
    async def invoke(request: Request) -> Response:
        try:
            body = await request.json()
        except ValueError:
            return _error(400, "invalid_json", "The body must be JSON.")
        if not isinstance(body, dict) or set(body) - {"input", "stream"}:
            return _error(400, "invalid_request", "The body may only have the fields input and stream.")
        text, stream = body.get("input"), body.get("stream", False)
        if not isinstance(text, str) or not text.strip():
            return _error(400, "invalid_request", "input must be a non-empty string.")
        if len(text) > MAX_CHARS:
            return _error(400, "invalid_request", f"input must be at most {MAX_CHARS} characters.")
        if not isinstance(stream, bool):
            return _error(400, "invalid_request", "stream must be true or false.")

        if stream:
            async def events():
                try:
                    async for update in agent.run(text, stream=True):
                        # The model's stream ends by repeating the whole text, marked "replace": do not send that again.
                        text_added = "".join(c.text for c in update.contents if c.type == "text" and c.merge_mode != "replace")
                        if text_added:
                            yield _event(type="delta", text=text_added)
                    yield _event(type="done")
                except Exception:       # SafeAgent has logged the cause
                    yield _event(type="error", message=MODEL_FAILED)
            return StreamingResponse(events(), media_type="text/event-stream")

        try:
            return JSONResponse({"output": (await agent.run(text)).text})
        except Exception:               # SafeAgent has logged the cause
            return _error(502, "model_failed", MODEL_FAILED)
    return invoke
