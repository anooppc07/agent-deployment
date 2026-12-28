package main

import (
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/microsoft/agent-framework-go/tool"

	"agent/fakemodel"
	"agent/foundryhost"
)

func TestDueDateCountsWorkingDays(t *testing.T) {
	for submitted, due := range map[string]string{
		"2026-01-08": "2026-01-13", // Thursday: Friday, Monday, Tuesday
		"2026-01-09": "2026-01-14", // Friday
		"2026-01-10": "2026-01-14", // Saturday: starts to count on Monday
		"2026-12-30": "2027-01-04", // over the new year
	} {
		if got := dueDate(dueDateInput{"Standard", submitted}); got != due {
			t.Errorf("%s: got %s, want %s", submitted, got, due)
		}
	}
	for _, in := range []dueDateInput{{"other", "2026-01-08"}, {"standard", ""}, {"standard", "2026-02-30"}, {"standard", "9999-12-31"}} {
		if got := dueDate(in); !strings.Contains(got, "must be") && !strings.Contains(got, "Unknown") {
			t.Errorf("%v: %s", in, got)
		}
	}
}

func TestToolTakesTheModelsArguments(t *testing.T) {
	got, err := requestDueDate().(tool.FuncTool).Call(t.Context(), `{"request_type":"standard","submitted_on":"2026-01-08"}`)
	if err != nil || got != "2026-01-13" {
		t.Error(got, err)
	}
}

func TestConversation(t *testing.T) {
	models := &fakemodel.Models{Reply: func(call fakemodel.Call) (string, error) {
		if call.Texts[len(call.Texts)-1] == "fail" {
			return "", errors.New("https://private-endpoint/")
		}
		return "REPLY", nil
	}}
	c := newCaller(t, &foundryhost.Host{Agent: build(models.NewAgent)})
	first := c.ask(`{"input":"one"}`)
	c.ask(`{"input":"two","previous_response_id":"` + first.ID + `"}`)
	if got := strings.Join(models.Calls()[1].Texts, "|"); got != "one|REPLY|two" {
		t.Error(got)
	}
	if blank := c.ask(`{"input":"  "}`); blank.text() != foundryhost.Rejected || len(models.Calls()) != 2 {
		t.Error(blank, len(models.Calls()))
	}
	if _, raw := c.post("/responses", `{"input":"fail"}`); strings.Contains(raw, "private") || !strings.Contains(raw, `"failed"`) {
		t.Error(raw)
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
