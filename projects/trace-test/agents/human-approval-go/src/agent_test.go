package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"go.opentelemetry.io/otel"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"

	"agent/fakemodel"
	"agent/foundryhost"
)

func numbered() *fakemodel.Models {
	return &fakemodel.Models{Reply: func(call fakemodel.Call) (string, error) {
		if strings.Contains(call.Texts[len(call.Texts)-1], "fail") {
			return "", errors.New("https://private-endpoint/")
		}
		return fmt.Sprintf("DRAFT-%d", (len(call.Texts)+1)/2), nil
	}}
}

// pending returns the review that waits for a person.
func pending(t *testing.T, r response) (callID string, request reviewRequest) {
	t.Helper()
	for _, item := range r.Output {
		if item.Type == "function_call" {
			var arguments struct{ Request reviewRequest }
			if err := json.Unmarshal([]byte(item.Arguments), &arguments); err != nil {
				t.Fatal(err)
			}
			return item.CallID, arguments.Request
		}
	}
	t.Fatalf("no pending review: %+v", r)
	return "", request
}

func decide(callID, output string) string {
	body, _ := json.Marshal(map[string]any{"conversation": map[string]string{"id": "c1"},
		"input": []any{map[string]string{"type": "function_call_output", "call_id": callID, "output": output}}})
	return string(body)
}

const task = `{"input":"Write a notice","conversation":{"id":"c1"}}`

func TestApproveGivesOutTheDraftOnce(t *testing.T) {
	c := newCaller(t, &foundryhost.Host{Agent: build(numbered().NewAgent)})
	first := c.ask(task)
	callID, request := pending(t, first)
	if request != (reviewRequest{"DRAFT-1", 1}) || !strings.HasPrefix(first.text(), "PREVIEW") || strings.Contains(first.text(), "DRAFT") {
		t.Error(request, first.text())
	}
	for _, bad := range []string{"approve", "{}", `{"action":"publish"}`, `[]`} {
		if status, _ := c.post("/responses", decide(callID, bad)); status != http.StatusBadRequest {
			t.Error(bad, status)
		}
	}
	if got := c.ask(decide(callID, `{"action":"approve"}`)).text(); got != "DRAFT-1" {
		t.Error(got)
	}
	if status, _ := c.post("/responses", decide(callID, `{"action":"approve"}`)); status != http.StatusBadRequest {
		t.Error("the same decision worked twice")
	}
}

func TestReviseAndReject(t *testing.T) {
	models := numbered()
	c := newCaller(t, &foundryhost.Host{Agent: build(models.NewAgent)})
	callID, _ := pending(t, c.ask(task))
	if status, raw := c.post("/responses", decide(callID, `{"action":"revise","feedback":"fail"}`)); status != http.StatusOK || strings.Contains(raw, "private") || !strings.Contains(raw, `"failed"`) {
		t.Error(status, raw) // the model was down: the review stays open
	}
	callID, request := pending(t, c.ask(decide(callID, `{"action":"revise","feedback":"shorter"}`)))
	if request != (reviewRequest{"DRAFT-2", 2}) {
		t.Error(request)
	}
	calls := models.Calls()
	if got := strings.Join(calls[len(calls)-1].Texts, "|"); got != "Task: Write a notice|DRAFT-1|Revision feedback: shorter" {
		t.Error(got)
	}
	if got := c.ask(decide(callID, `{"action":"reject"}`)); got.text() != rejected || len(got.Output) != 1 {
		t.Error(got)
	}
}

func TestTheSixthRevisionIsARejection(t *testing.T) {
	c := newCaller(t, &foundryhost.Host{Agent: build(numbered().NewAgent)})
	reply := c.ask(task)
	for range maxRevisions {
		callID, _ := pending(t, reply)
		reply = c.ask(decide(callID, `{"action":"revise","feedback":"again"}`))
	}
	callID, _ := pending(t, reply)
	if got := c.ask(decide(callID, `{"action":"revise","feedback":"again"}`)).text(); got != rejected {
		t.Error(got)
	}
}

func TestEachDecisionIsLoggedWithoutText(t *testing.T) {
	var log bytes.Buffer
	before := slog.Default()
	slog.SetDefault(slog.New(slog.NewTextHandler(&log, nil)))
	t.Cleanup(func() { slog.SetDefault(before) })
	spans := tracetest.NewSpanRecorder()
	otel.SetTracerProvider(sdktrace.NewTracerProvider(sdktrace.WithSpanProcessor(spans)))
	c := newCaller(t, &foundryhost.Host{Agent: build(numbered().NewAgent)})

	first, _ := pending(t, c.ask(task))
	c.post("/responses", decide(first, `{"action":"publish"}`)) // refused: not a decision
	second, _ := pending(t, c.ask(decide(first, `{"action":"revise","feedback":"secret feedback"}`)))
	c.ask(decide(second, `{"action":"approve"}`))
	c.post("/responses", decide(second, `{"action":"approve"}`)) // used already
	third, _ := pending(t, c.ask(task))
	c.ask(decide(third, `{"action":"reject"}`))
	fourth, _ := pending(t, c.ask(task))
	c.ask(decide(fourth, `{"action":"revise","feedback":" "}`))

	var lines, traces []string
	for line := range strings.Lines(log.String()) {
		if strings.Contains(line, "review decision") { // the other lines are the run records
			line, id, _ := strings.Cut(strings.TrimSpace(line), " trace_id=")
			lines, traces = append(lines, line), append(traces, id)
		}
	}
	want := []string{
		"call_id=" + first + " action=revise outcome=revision_requested round=1",
		"call_id=" + second + " action=approve outcome=approved round=2",
		"call_id=" + third + " action=reject outcome=rejected round=1",
		"call_id=" + fourth + " action=revise outcome=rejected round=1",
	}
	if len(lines) != len(want) {
		t.Fatal(log.String())
	}
	for i := range want {
		if !strings.Contains(lines[i], "review decision") || !strings.Contains(lines[i], " at=") || !strings.HasSuffix(lines[i], want[i]) {
			t.Error(lines[i])
		}
	}
	if len(traces[0]) != 32 || traces[0] == strings.Repeat("0", 32) || traces[0] == traces[1] {
		t.Error("each decision needs the ID of its own trace:", traces)
	}
	events, runs := 0, map[string]bool{}
	for _, span := range spans.Ended() {
		if span.Name() != "agent.decision" { // sent to Application Insights under this name
			continue
		}
		fields := map[string]string{}
		for _, a := range span.Attributes() {
			fields[string(a.Key)] = a.Value.Emit()
		}
		if !strings.HasSuffix(want[events], "call_id="+fields["call_id"]+" action="+fields["action"]+" outcome="+fields["outcome"]+" round="+fields["round"]) ||
			fields["trace_id"] != traces[events] || fields["run_id"] == "" {
			t.Error(fields)
		}
		runs[fields["run_id"]] = true
		events++
	}
	if events != len(want) || len(runs) != len(want) {
		t.Errorf("%d events in %d runs", events, len(runs))
	}
	for _, text := range []string{"DRAFT", "secret", "notice"} {
		if strings.Contains(log.String(), text) {
			t.Error("the log holds text:", text)
		}
	}
}

type caller struct {
	t       *testing.T
	handler http.Handler
}

func newCaller(t *testing.T, host *foundryhost.Host) caller {
	t.Helper()
	host.StateDir = t.TempDir()
	handler, err := host.Handler()
	if err != nil {
		t.Fatal(err)
	}
	return caller{t, handler}
}

func (c caller) post(path, body string) (status int, raw string) {
	recorder := httptest.NewRecorder()
	c.handler.ServeHTTP(recorder, httptest.NewRequest(http.MethodPost, path, strings.NewReader(body)))
	return recorder.Code, recorder.Body.String()
}

type response struct {
	ID     string `json:"id"`
	Status string `json:"status"`
	Output []struct {
		Type      string `json:"type"`
		CallID    string `json:"call_id"`
		Arguments string `json:"arguments"`
		Content   []struct {
			Text string `json:"text"`
		} `json:"content"`
	} `json:"output"`
}

func (c caller) ask(body string) response {
	c.t.Helper()
	status, raw := c.post("/responses", body)
	var parsed response
	if err := json.Unmarshal([]byte(raw), &parsed); err != nil || status != http.StatusOK {
		c.t.Fatalf("HTTP %d: %s", status, raw)
	}
	return parsed
}

func (r response) text() string {
	for _, item := range r.Output {
		if item.Type == "message" {
			return item.Content[0].Text
		}
	}
	return ""
}
