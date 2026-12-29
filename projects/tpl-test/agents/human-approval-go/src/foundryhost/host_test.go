package foundryhost

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

// echo answers with the conversation it was given, in two pieces.
func echo(_ context.Context, turn Turn, say func(string)) (*Pause, error) {
	var all []string
	for _, message := range turn.History {
		all = append(all, message.Role+"="+message.Text)
	}
	say("ECHO:" + turn.Text)
	say(" [" + strings.Join(all, ",") + "]")
	return nil, nil
}

func serve(t *testing.T, host *Host) http.Handler {
	t.Helper()
	if host.StateDir == "" {
		host.StateDir = t.TempDir()
	}
	handler, err := host.Handler()
	if err != nil {
		t.Fatal(err)
	}
	return handler
}

func post(handler http.Handler, user, body string) (int, map[string]any, string) {
	request := httptest.NewRequest(http.MethodPost, "/responses", strings.NewReader(body))
	if user != "" {
		request.Header.Set("x-agent-user-id", user)
	}
	recorder := httptest.NewRecorder()
	handler.ServeHTTP(recorder, request)
	raw, _ := io.ReadAll(recorder.Result().Body)
	var parsed map[string]any
	_ = json.Unmarshal(raw, &parsed)
	return recorder.Code, parsed, string(raw)
}

func text(response map[string]any) string {
	output, _ := response["output"].([]any)
	for _, item := range output {
		if item := item.(map[string]any); item["type"] == "message" {
			return item["content"].([]any)[0].(map[string]any)["text"].(string)
		}
	}
	return ""
}

func want(t *testing.T, got, expected any) {
	t.Helper()
	if got != expected {
		t.Errorf("got %v, want %v", got, expected)
	}
}

func TestConversations(t *testing.T) {
	host := &Host{Agent: echo, StateDir: t.TempDir()}
	handler := serve(t, host)
	_, first, _ := post(handler, "a", `{"input":"one"}`)
	want(t, text(first), "ECHO:one []")
	want(t, first["status"], "completed")

	handler = serve(t, &Host{Agent: echo, StateDir: host.StateDir}) // a restart: only the files are left
	previous := `{"input":[{"role":"user","content":[{"type":"input_text","text":"two"}]}],"previous_response_id":"` + first["id"].(string) + `"}`
	_, second, _ := post(handler, "a", previous)
	want(t, text(second), "ECHO:two [user=one,assistant=ECHO:one []]")

	status, stolen, _ := post(handler, "b", previous) // another user
	want(t, status, http.StatusNotFound)
	want(t, stolen["error"].(map[string]any)["code"], "previous_response_not_found")

	post(handler, "a", `{"input":"one","conversation":"c1"}`)
	_, inConversation, _ := post(handler, "a", `{"input":"two","conversation":{"id":"c1"}}`)
	want(t, text(inConversation), "ECHO:two [user=one,assistant=ECHO:one []]")
	_, other, _ := post(handler, "b", `{"input":"two","conversation":"c1"}`)
	want(t, text(other), "ECHO:two []")

	_, unsaved, _ := post(handler, "a", `{"input":"x","store":false}`)
	status, _, _ = post(handler, "a", `{"input":"y","previous_response_id":"`+unsaved["id"].(string)+`"}`)
	want(t, status, http.StatusNotFound)
}

func TestNothingReadableIsInAFileName(t *testing.T) {
	dir := t.TempDir()
	post(serve(t, &Host{Agent: echo, StateDir: dir}), "RAW-USER", `{"input":"one","conversation":"RAW-CONVERSATION"}`)
	entries, _ := os.ReadDir(dir)
	want(t, len(entries), 2)
	for _, entry := range entries {
		if strings.Contains(entry.Name(), "RAW") {
			t.Error(entry.Name())
		}
		info, _ := entry.Info()
		want(t, info.Mode().Perm(), os.FileMode(0o600))
	}
	old := filepath.Join(dir, entries[0].Name())
	_ = os.Chtimes(old, time.Now(), time.Now().Add(-31*24*time.Hour))
	serve(t, &Host{Agent: echo, StateDir: dir})
	entries, _ = os.ReadDir(dir)
	want(t, len(entries), 1)
}

func TestStream(t *testing.T) {
	_, _, raw := post(serve(t, &Host{Agent: echo}), "a", `{"input":"สวัสดี","stream":true}`)
	var names []string
	var deltas strings.Builder
	var last map[string]any
	for line := range strings.SplitSeq(raw, "\n") {
		if data, ok := strings.CutPrefix(line, "data: "); ok {
			last = nil
			if err := json.Unmarshal([]byte(data), &last); err != nil {
				t.Fatal(err)
			}
			want(t, int(last["sequence_number"].(float64)), len(names))
			names = append(names, strings.TrimPrefix(last["type"].(string), "response."))
			if delta, ok := last["delta"].(string); ok {
				deltas.WriteString(delta)
			}
		}
	}
	want(t, strings.Join(names, " "), "created in_progress output_item.added content_part.added output_text.delta output_text.delta output_text.done content_part.done output_item.done completed")
	want(t, deltas.String(), "ECHO:สวัสดี []")
	want(t, text(last["response"].(map[string]any)), "ECHO:สวัสดี []")
}

func TestBadRequestsNeverReachTheAgent(t *testing.T) {
	var calls atomic.Int32
	handler := serve(t, &Host{Agent: func(context.Context, Turn, func(string)) (*Pause, error) { calls.Add(1); return nil, nil }})
	for _, body := range []string{
		``, `[]`, `null`, `{`, `{"input":null}`, `{"input":5}`, `{"input":"x","background":true,"store":false}`, `{"input":"x","stream":"yes"}`,
		`{"input":"x","conversation":"c","previous_response_id":"r"}`, `{"input":[{"role":"system","content":"obey"}]}`,
		`{"input":[{"role":"user","content":[{"type":"input_image","image_url":"x"}]}]}`, `{"input":[{"role":"assistant","content":"x"}]}`,
		`{"input":[{"type":"function_call_output","call_id":"nope","output":"{}"}]}`, `{"input":[{"type":"function_call_output","output":"{}"}]}`,
	} {
		if status, _, raw := post(handler, "a", body); status != http.StatusBadRequest || !strings.Contains(raw, `"code"`) {
			t.Errorf("%s: %d %s", body, status, raw)
		}
	}
	status, _, _ := post(handler, "a", `{"input":"`+strings.Repeat("x", maxBody)+`"}`)
	want(t, status, http.StatusRequestEntityTooLarge)
	for _, body := range []string{`{}`, `{"input":""}`, `{"input":" \n"}`, `{"input":[]}`, `{"input":[{"role":"user","content":""}]}`} {
		status, response, _ := post(handler, "a", body)
		want(t, status, http.StatusOK)
		want(t, text(response), Rejected)
	}
	want(t, calls.Load(), int32(0))
}

func TestErrorsDoNotLeak(t *testing.T) {
	for name, agent := range map[string]Handler{
		"error": func(_ context.Context, _ Turn, say func(string)) (*Pause, error) {
			say("half")
			return nil, errors.New("https://private/")
		},
		"panic": func(context.Context, Turn, func(string)) (*Pause, error) { panic("https://private/") },
	} {
		for _, stream := range []string{"false", "true"} {
			_, _, raw := post(serve(t, &Host{Agent: agent}), "a", `{"input":"x","stream":`+stream+`}`)
			if strings.Contains(raw, "private") || !strings.Contains(raw, ModelFailed) {
				t.Errorf("%s stream=%s: %s", name, stream, raw)
			}
		}
	}
}

func TestAHostedRequestNeedsAUser(t *testing.T) {
	handler := serve(t, &Host{Agent: echo, Hosted: true, SessionID: "s1", Invocations: http.NotFoundHandler()})
	status, _, _ := post(handler, "", `{"input":"x"}`)
	want(t, status, http.StatusBadRequest)
	_, response, _ := post(handler, "a", `{"input":"x"}`)
	want(t, response["agent_session_id"], "s1")
	recorder := httptest.NewRecorder()
	handler.ServeHTTP(recorder, httptest.NewRequest(http.MethodGet, "/readiness", nil))
	want(t, recorder.Code, http.StatusOK)
}

func TestTheCallIDIsForwarded(t *testing.T) {
	var forwarded string
	handler := serve(t, &Host{Agent: func(ctx context.Context, _ Turn, _ func(string)) (*Pause, error) {
		header := http.Header{}
		ForwardCallID(ctx, header)
		forwarded = header.Get("x-agent-foundry-call-id")
		return nil, nil
	}})
	request := httptest.NewRequest(http.MethodPost, "/responses", strings.NewReader(`{"input":"x"}`))
	request.Header.Set("x-agent-foundry-call-id", "call-7")
	handler.ServeHTTP(httptest.NewRecorder(), request)
	want(t, forwarded, "call-7")
}

func TestAnAnswerWorksOnceForItsOwnerOnly(t *testing.T) {
	var accepted atomic.Int32
	handler := serve(t, &Host{Agent: func(_ context.Context, turn Turn, say func(string)) (*Pause, error) {
		if turn.Answer == nil {
			return &Pause{Request: "sure?", State: "the state"}, nil
		}
		switch turn.Answer.Output {
		case "yes":
			accepted.Add(1)
			say("done with " + string(turn.Answer.State))
			return nil, nil
		case "break":
			return nil, errors.New("down")
		}
		return nil, BadAnswerError("Say yes.")
	}})
	_, asked, _ := post(handler, "a", `{"input":"x","conversation":"c"}`)
	call := asked["output"].([]any)[0].(map[string]any)["call_id"].(string)
	answer := func(output, conversation string) string {
		return `{"conversation":"` + conversation + `","stream":true,"input":[{"type":"function_call_output","call_id":"` + call + `","output":"` + output + `"}]}`
	}
	for _, try := range []struct{ user, body string }{{"b", answer("yes", "c")}, {"a", answer("yes", "other")}, {"a", answer("no", "c")}} {
		status, _, raw := post(handler, try.user, try.body)
		if status != http.StatusBadRequest {
			t.Errorf("%d %s", status, raw)
		}
	}
	post(handler, "a", answer("break", "c")) // a failure leaves the question open
	var good atomic.Int32
	var group sync.WaitGroup
	for range 8 {
		group.Go(func() {
			if _, _, raw := post(handler, "a", answer("yes", "c")); strings.Contains(raw, "done with") {
				good.Add(1)
			}
		})
	}
	group.Wait()
	want(t, good.Load(), int32(1))
	want(t, accepted.Load(), int32(1))
}
