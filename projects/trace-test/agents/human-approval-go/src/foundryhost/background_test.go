package foundryhost

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"testing/synctest"
)

func get(handler http.Handler, user, id string) (int, map[string]any) {
	request := httptest.NewRequest(http.MethodGet, "/responses/"+id, nil)
	request.Header.Set("x-agent-user-id", user)
	recorder := httptest.NewRecorder()
	handler.ServeHTTP(recorder, request)
	var parsed map[string]any
	_ = json.Unmarshal(recorder.Body.Bytes(), &parsed)
	return recorder.Code, parsed
}

func TestBackground(t *testing.T) {
	release := make(chan struct{})
	host := &Host{Agent: func(ctx context.Context, turn Turn, say func(string)) (*Pause, error) {
		<-release
		if err := ctx.Err(); err != nil { // the caller's request ended long ago
			return nil, err
		}
		return echo(ctx, turn, say)
	}}
	handler := serve(t, host)
	ctx, cancel := context.WithCancel(t.Context())
	request := httptest.NewRequestWithContext(ctx, http.MethodPost, "/responses", strings.NewReader(`{"input":"one","background":true}`))
	request.Header.Set("x-agent-user-id", "a")
	recorder := httptest.NewRecorder()
	handler.ServeHTTP(recorder, request)
	cancel()
	var accepted map[string]any
	_ = json.Unmarshal(recorder.Body.Bytes(), &accepted)
	id := accepted["id"].(string)
	want(t, accepted["status"], "in_progress")
	want(t, accepted["background"], true)
	_, running := get(handler, "a", id)
	want(t, running["status"], "in_progress")

	close(release)
	host.running.Wait()
	_, done := get(handler, "a", id)
	want(t, done["status"], "completed")
	want(t, text(done), "ECHO:one []")
	_, next, _ := post(handler, "a", `{"input":"two","previous_response_id":"`+id+`"}`) // the conversation goes on from it
	want(t, text(next), "ECHO:two [user=one,assistant=ECHO:one []]")

	status, stolen := get(handler, "b", id) // another user
	want(t, status, http.StatusNotFound)
	want(t, stolen["error"].(map[string]any)["code"], "response_not_found")
}

func TestBackgroundInAConversationStreamAndFailure(t *testing.T) {
	host := &Host{Agent: func(ctx context.Context, turn Turn, say func(string)) (*Pause, error) {
		if turn.Text == "fail" {
			panic("https://private/")
		}
		return echo(ctx, turn, say)
	}}
	handler := serve(t, host)
	for _, input := range []string{"one", "two"} { // the second waits for the first
		post(handler, "a", `{"input":"`+input+`","conversation":"c","background":true}`)
	}
	_, third, _ := post(handler, "a", `{"input":"three","conversation":"c"}`)
	if !strings.Contains(text(third), "user=one") || !strings.Contains(text(third), "user=two") {
		t.Error(text(third))
	}

	_, _, raw := post(handler, "a", `{"input":"live","background":true,"stream":true}`)
	if !strings.Contains(raw, "response.completed") || !strings.Contains(raw, "ECHO:live") {
		t.Error(raw)
	}

	_, failing, _ := post(handler, "a", `{"input":"fail","background":true}`)
	host.running.Wait()
	_, failed := get(handler, "a", failing["id"].(string))
	want(t, failed["status"], "failed")
	want(t, failed["error"].(map[string]any)["message"], ModelFailed)
}

func TestABackgroundTurnIsStoppedInTheEnd(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		host := &Host{Agent: func(ctx context.Context, _ Turn, _ func(string)) (*Pause, error) { <-ctx.Done(); return nil, ctx.Err() }}
		handler := serve(t, host)
		_, hanging, _ := post(handler, "a", `{"input":"x","background":true}`)
		host.running.Wait()
		_, stopped := get(handler, "a", hanging["id"].(string))
		want(t, stopped["status"], "failed")
	})
}

// Foundry's storage: the addresses, the call id, the sign-in and the shape that Microsoft's own hosts send.
func TestFoundryRecords(t *testing.T) {
	var mutex sync.Mutex
	stored := map[string]json.RawMessage{}
	busy := true
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		mutex.Lock()
		defer mutex.Unlock()
		if r.Header.Get("Authorization") != "Bearer test" || r.Header.Get(callIDHeader) != "call-7" || r.URL.Query().Get("api-version") != "v1" {
			t.Errorf("%s %v", r.URL, r.Header)
		}
		data, _ := io.ReadAll(r.Body)
		id := strings.TrimPrefix(strings.TrimPrefix(r.URL.Path, "/api/projects/test/storage/responses"), "/")
		switch {
		case r.Method == http.MethodGet && stored[id] == nil:
			w.WriteHeader(http.StatusNotFound)
		case r.Method == http.MethodGet:
			_, _ = w.Write(stored[id])
		case busy: // the first try fails
			busy = false
			w.Header().Set("retry-after-ms", "1")
			w.WriteHeader(http.StatusServiceUnavailable)
		case id == "":
			var body struct {
				Response   map[string]any    `json:"response"`
				InputItems []map[string]any  `json:"input_items"`
				History    []json.RawMessage `json:"history_item_ids"`
			}
			if json.Unmarshal(data, &body) != nil || body.History == nil || len(body.InputItems) != 1 || body.Response["status"] != "in_progress" ||
				body.Response["response_id"] != body.Response["id"] || strings.Contains(string(data), "null") {
				t.Errorf("%s", data)
			}
			stored[body.Response["id"].(string)], _ = json.Marshal(body.Response)
		default:
			stored[id] = data
		}
	}))
	defer server.Close()

	files, err := newStore(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	host := &Host{Agent: echo}
	protocol := &responses{host: host, store: files, records: newFoundryRecords(server.URL+"/api/projects/test/", fakeCredential{}, server.Client())}
	mux := http.NewServeMux()
	mux.Handle("POST /responses", host.identified(protocol))
	mux.Handle("GET /responses/{id}", host.identified(http.HandlerFunc(protocol.read)))
	call := func(method, path, body string) (int, map[string]any) {
		request := httptest.NewRequest(method, path, strings.NewReader(body))
		request.Header.Set(callIDHeader, "call-7")
		recorder := httptest.NewRecorder()
		mux.ServeHTTP(recorder, request)
		var parsed map[string]any
		_ = json.Unmarshal(recorder.Body.Bytes(), &parsed)
		return recorder.Code, parsed
	}
	_, accepted := call(http.MethodPost, "/responses", `{"input":"one","background":true}`)
	host.running.Wait()
	_, done := call(http.MethodGet, "/responses/"+accepted["id"].(string), "")
	want(t, done["status"], "completed")
	want(t, text(done), "ECHO:one []")
	status, _ := call(http.MethodGet, "/responses/unknown", "")
	want(t, status, http.StatusNotFound)
}
