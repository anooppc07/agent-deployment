package main

import (
	"encoding/json"
	"errors"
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

func TestTheReviewerSeesTheDraftAndTheCallerSeesOnlyTheFinalAnswer(t *testing.T) {
	models := &fakemodel.Models{Reply: func(call fakemodel.Call) (string, error) { return "FROM-" + call.Agent, nil }}
	c := newCaller(t, &foundryhost.Host{Agent: build(models.NewAgent)})
	first := c.ask(`{"input":"one"}`)
	second := c.ask(`{"input":"two","previous_response_id":"` + first.ID + `"}`)
	if first.text() != "FROM-reviewer" || second.text() != "FROM-reviewer" {
		t.Error(first.text(), second.text())
	}
	var seen []string
	for _, call := range models.Calls() {
		seen = append(seen, call.Agent+":"+strings.Join(call.Texts, "|"))
	}
	want := "drafter:one / reviewer:one|FROM-drafter / drafter:one|FROM-reviewer|two / reviewer:one|FROM-reviewer|two|FROM-drafter"
	if got := strings.Join(seen, " / "); got != want {
		t.Errorf("got  %s\nwant %s", got, want)
	}
}

func TestAnErrorInEitherAgentDoesNotLeak(t *testing.T) {
	for _, broken := range []string{"drafter", "reviewer"} {
		models := &fakemodel.Models{Reply: func(call fakemodel.Call) (string, error) {
			if call.Agent == broken {
				return "", errors.New("https://private-endpoint/")
			}
			return "fine", nil
		}}
		_, raw := newCaller(t, &foundryhost.Host{Agent: build(models.NewAgent)}).post("/responses", `{"input":"x"}`)
		if strings.Contains(raw, "private") || !strings.Contains(raw, `"failed"`) {
			t.Error(broken, raw)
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

func TestBothAgentsLeaveARecordWithTheSameRunID(t *testing.T) {
	recorder, before := tracetest.NewSpanRecorder(), otel.GetTracerProvider()
	otel.SetTracerProvider(sdktrace.NewTracerProvider(sdktrace.WithSpanProcessor(recorder)))
	defer otel.SetTracerProvider(before)
	models := &fakemodel.Models{Reply: func(fakemodel.Call) (string, error) { return "fine", nil }}
	response := newCaller(t, &foundryhost.Host{Agent: build(models.NewAgent)}).ask(`{"input":"one"}`)
	var steps []string
	traces := map[string]bool{}
	for _, span := range recorder.Ended() {
		if span.Name() != "agent.run" {
			continue
		}
		fields := map[string]string{}
		for _, a := range span.Attributes() {
			fields[string(a.Key)] = a.Value.Emit()
		}
		steps, traces[fields["trace_id"]] = append(steps, fields["step"]+" "+fields["outcome"]), true
		if fields["run_id"] != response.ID {
			t.Error(fields)
		}
	}
	if got := strings.Join(steps, ", "); got != "drafter completed, reviewer completed" || len(traces) != 1 {
		t.Error(got, traces)
	}
}
