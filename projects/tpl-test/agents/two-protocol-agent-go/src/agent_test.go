package main

import (
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"agent/fakemodel"
	"agent/foundryhost"
)

func echo() *fakemodel.Models {
	return &fakemodel.Models{Reply: func(call fakemodel.Call) (string, error) {
		if strings.Contains(call.Texts[len(call.Texts)-1], "fail") {
			return "", errors.New("https://private-endpoint/")
		}
		return "ECHO:" + strings.Join(call.Texts, "|"), nil
	}}
}

func TestResponsesRemembersAndInvocationsDoesNot(t *testing.T) {
	c := newCaller(t, build(echo().NewAgent))
	first := c.ask(`{"input":"one"}`)
	if second := c.ask(`{"input":"two","previous_response_id":"` + first.ID + `"}`); second.text() != "ECHO:one|ECHO:one|two" {
		t.Error(second.text())
	}
	for range 2 {
		if status, raw := c.post("/invocations", `{"input":"job"}`); status != http.StatusOK || strings.TrimSpace(raw) != `{"output":"ECHO:job"}` {
			t.Error(status, raw)
		}
	}
}

func TestInvocationsCanStream(t *testing.T) {
	c := newCaller(t, build(echo().NewAgent))
	if _, raw := c.post("/invocations", `{"input":"สวัสดี","stream":true}`); raw != "data: {\"text\":\"ECHO:สวัสดี\",\"type\":\"delta\"}\n\ndata: {\"type\":\"done\"}\n\n" {
		t.Error(raw)
	}
	if _, raw := c.post("/invocations", `{"input":"fail","stream":true}`); strings.Contains(raw, "private") || !strings.Contains(raw, `"error"`) {
		t.Error(raw)
	}
	if status, raw := c.post("/invocations", `{"input":"fail"}`); status != http.StatusBadGateway || strings.Contains(raw, "private") {
		t.Error(status, raw)
	}
}

func TestABadInvocationNeverReachesTheModel(t *testing.T) {
	models := echo()
	c := newCaller(t, build(models.NewAgent))
	long, _ := json.Marshal(map[string]string{"input": strings.Repeat("ก", maxCharacters+1)})
	for _, body := range []string{``, `not json`, `[]`, `null`, `{}`, `{"input":""}`, `{"input":" "}`, `{"input":1}`, `{"input":null}`,
		`{"input":"a","stream":"yes"}`, `{"input":"a","text":"hidden from the data check"}`, string(long)} {
		if status, raw := c.post("/invocations", body); status != http.StatusBadRequest || !strings.Contains(raw, `"code"`) {
			t.Errorf("%.60s: %d %s", body, status, raw)
		}
	}
	if len(models.Calls()) != 0 {
		t.Error(models.Calls())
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
