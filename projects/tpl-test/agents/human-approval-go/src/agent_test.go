package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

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
