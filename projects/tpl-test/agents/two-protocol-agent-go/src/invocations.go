package main

import (
	"encoding/json"
	"fmt"
	"log/slog"
	"net/http"
	"strings"
	"unicode/utf8"

	"agent/foundryhost"
)

const maxCharacters = 20_000

// invocations is the Invocations protocol. You own the request and the reply; this is the contract callers see.
//
//	Request:  {"input": "text", "stream": false}
//	Reply:    {"output": "text"}
//	Stream:   server-sent events, each `data: {"type": "delta", "text": "..."}`, then `data: {"type": "done"}`,
//	          or `data: {"type": "error", "message": "..."}` if the model fails part way
//	Errors:   {"error": {"code": "...", "message": "..."}} with status 400 or 502
//
// KEEP the caller's text in the field `input`: the gateway's personal-data check reads that field, and does not see text you put in
// fields with other names or in a body that is not JSON.
func invocations(answer foundryhost.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, ok := foundryhost.ReadJSON(w, r)
		if !ok {
			return
		}
		text, stream, problem := parse(body)
		if problem != "" {
			foundryhost.WriteError(w, http.StatusBadRequest, "invalid_request", problem)
			return
		}
		turn := foundryhost.Turn{Text: text}
		if stream {
			events := foundryhost.NewEvents(w)
			_, err := answer(r.Context(), turn, func(text string) {
				if text != "" {
					events.Send("", map[string]string{"type": "delta", "text": text})
				}
			})
			if err != nil {
				slog.Error("invocation failed", "error", err)
				events.Send("", map[string]string{"type": "error", "message": foundryhost.ModelFailed})
				return
			}
			events.Send("", map[string]string{"type": "done"})
			return
		}
		var output strings.Builder
		if _, err := answer(r.Context(), turn, func(text string) { output.WriteString(text) }); err != nil {
			slog.Error("invocation failed", "error", err)
			foundryhost.WriteError(w, http.StatusBadGateway, "model_failed", foundryhost.ModelFailed)
			return
		}
		foundryhost.WriteJSON(w, http.StatusOK, map[string]string{"output": output.String()})
	})
}

func parse(body map[string]json.RawMessage) (text string, stream bool, problem string) {
	for name := range body {
		if name != "input" && name != "stream" {
			return "", false, "The body may only have the fields input and stream."
		}
	}
	if json.Unmarshal(body["input"], &text) != nil || strings.TrimSpace(text) == "" {
		return "", false, "input must be a non-empty string."
	}
	if utf8.RuneCountInString(text) > maxCharacters {
		return "", false, fmt.Sprintf("input must be at most %d characters.", maxCharacters)
	}
	if raw, ok := body["stream"]; ok && (json.Unmarshal(raw, &stream) != nil || string(raw) == "null") {
		return "", false, "stream must be true or false."
	}
	return text, stream, ""
}
