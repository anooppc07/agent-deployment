package foundryhost

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"

	"github.com/microsoft/agent-framework-go/tool/functool"
	"go.opentelemetry.io/otel"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
	"go.opentelemetry.io/otel/trace"
)

func recordSpans(t *testing.T) *tracetest.SpanRecorder {
	recorder := tracetest.NewSpanRecorder()
	before := otel.GetTracerProvider()
	otel.SetTracerProvider(sdktrace.NewTracerProvider(sdktrace.WithSampler(sdktrace.AlwaysSample()), sdktrace.WithSpanProcessor(recorder)))
	t.Cleanup(func() { otel.SetTracerProvider(before) })
	return recorder
}

func recorded(recorder *tracetest.SpanRecorder) (all []map[string]string) {
	for _, span := range recorder.Ended() {
		if span.Name() == recordName {
			fields := map[string]string{"span_trace": span.SpanContext().TraceID().String()}
			for _, a := range span.Attributes() {
				fields[string(a.Key)] = a.Value.Emit()
			}
			all = append(all, fields)
		}
	}
	return all
}

// modelServer is a stand-in for the model: it calls the tool once, then answers. It fails when the question is "fail".
func modelServer(t *testing.T) (NewAgent, func() []string) {
	t.Helper()
	var mutex sync.Mutex
	var traces []string
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		data, _ := io.ReadAll(r.Body)
		mutex.Lock()
		traces = append(traces, r.Header.Get("traceparent"))
		mutex.Unlock()
		if strings.Contains(string(data), "fail") {
			w.WriteHeader(http.StatusBadRequest)
			return
		}
		item := object{"type": "function_call", "id": "fc_1", "call_id": "c1", "name": "lookup", "arguments": `{"what":"SECRET-ARGUMENT"}`, "status": "completed"}
		if strings.Contains(string(data), "function_call_output") {
			item = object{"type": "message", "id": "m_1", "role": "assistant", "status": "completed",
				"content": []object{{"type": "output_text", "text": "SECRET-ANSWER", "annotations": []object{}}}}
		}
		w.Header().Set("Content-Type", "text/event-stream")
		done := object{"id": "resp_1", "object": "response", "status": "completed", "model": "m", "output": []object{item},
			"usage": object{"input_tokens": 5, "output_tokens": 2, "total_tokens": 7}}
		for i, event := range []object{{"type": "response.output_item.added", "output_index": 0, "item": item},
			{"type": "response.output_item.done", "output_index": 0, "item": item}, {"type": "response.completed", "response": done}} {
			event["sequence_number"] = i
			body, _ := json.Marshal(event)
			fmt.Fprintf(w, "event: %s\ndata: %s\n\n", event["type"], body)
		}
	}))
	t.Cleanup(server.Close)
	before := http.DefaultTransport
	http.DefaultTransport = server.Client().Transport
	t.Cleanup(func() { http.DefaultTransport = before })
	t.Setenv("FOUNDRY_PROJECT_ENDPOINT", server.URL+"/api/projects/test")
	t.Setenv("AZURE_AI_MODEL_DEPLOYMENT_NAME", "connection/model")
	newAgent, err := Models(fakeCredential{})
	if err != nil {
		t.Fatal(err)
	}
	return newAgent, func() []string { mutex.Lock(); defer mutex.Unlock(); return traces }
}

type lookupInput struct {
	What string `json:"what"`
}

func TestARunLeavesOneRecordInTheCallersTrace(t *testing.T) {
	for _, broken := range []bool{false, true} {
		recorder := recordSpans(t)
		newAgent, traces := modelServer(t)
		lookup := functool.MustNew(functool.Config{Name: "lookup", Description: "Looks something up."},
			func(context.Context, lookupInput) (string, error) {
				if broken {
					return "", errors.New("SECRET-ERROR")
				}
				return "SECRET-RESULT", nil
			})
		handler := serve(t, &Host{Agent: Converse(newAgent("agent", "Be brief.", lookup))})
		const traceID = "4bf92f3577b34da6a3ce929d0e0e4736"
		request := httptest.NewRequest(http.MethodPost, "/responses", strings.NewReader(`{"input":"SECRET-QUESTION"}`))
		request.Header.Set("traceparent", "00-"+traceID+"-00f067aa0ba902b7-00") // the caller does not keep its own trace: ours is kept
		reply := httptest.NewRecorder()
		handler.ServeHTTP(reply, request)
		var response map[string]any
		_ = json.Unmarshal(reply.Body.Bytes(), &response)

		all := recorded(recorder)
		if len(all) != 1 {
			t.Fatalf("%d records: %s", len(all), reply.Body)
		}
		outcome := map[bool]string{false: "ok", true: "error"}[broken]
		for name, expected := range map[string]string{"run_id": response["id"].(string), "trace_id": traceID, "span_trace": traceID, "step": "agent",
			"model": "connection/model", "outcome": "completed", "error_type": "", "tool_calls": `[{"name":"lookup","outcome":"` + outcome + `"}]`,
			"tool_call_count": "1", "input_tokens": "10", "output_tokens": "4"} {
			if all[0][name] != expected {
				t.Errorf("%s: got %q, want %q", name, all[0][name], expected)
			}
		}
		if len(all[0]["instructions_version"]) != 12 {
			t.Error(all[0]["instructions_version"])
		}
		kinds := map[string]bool{}
		for _, span := range recorder.Ended() {
			kinds[strings.Fields(span.Name())[0]] = true
			want(t, span.SpanContext().TraceID().String(), traceID)
			if strings.Contains(fmt.Sprint(span.Attributes()), "SECRET") {
				t.Errorf("%s holds text: %v", span.Name(), span.Attributes())
			}
		}
		for _, kind := range []string{"POST", "agent.run", "invoke_agent", "chat", "execute_tool"} {
			if !kinds[kind] {
				t.Errorf("no %s span: %v", kind, kinds)
			}
		}
		if got := traces(); len(got) != 2 || !strings.Contains(got[0], traceID) || !strings.Contains(got[1], traceID) {
			t.Errorf("the model calls carried %v", got)
		}
	}
}

func TestFailedAndRefusedRunsAreRecorded(t *testing.T) {
	recorder := recordSpans(t)
	newAgent, _ := modelServer(t)
	host := &Host{Agent: Converse(newAgent("agent", "Be brief."))}
	handler := serve(t, host)
	post(handler, "a", `{"input":"fail"}`)
	post(handler, "a", `{"input":"  "}`)
	post(handler, "a", `{"input":"fail","background":true}`)
	host.running.Wait()
	all := recorded(recorder)
	if len(all) != 3 {
		t.Fatal(all)
	}
	want(t, all[0]["outcome"], "failed")
	if all[0]["error_type"] == "" || strings.Contains(fmt.Sprint(all[0]), "https://") {
		t.Error(all[0])
	}
	want(t, all[1]["outcome"], "refused")
	want(t, all[2]["outcome"], "failed")
	if all[0]["trace_id"] == all[1]["trace_id"] || all[0]["trace_id"] == (trace.TraceID{}).String() {
		t.Error("each request needs its own trace")
	}
}

func TestAnInvocationHasARunID(t *testing.T) {
	var ids runIDs
	handler := serve(t, &Host{Agent: echo, Invocations: http.HandlerFunc(func(_ http.ResponseWriter, r *http.Request) {
		ids, _ = r.Context().Value(runIDKey{}).(runIDs)
	})})
	recorder := httptest.NewRecorder()
	handler.ServeHTTP(recorder, httptest.NewRequest(http.MethodPost, "/invocations", strings.NewReader(`{}`)))
	if ids.run == "" || ids.run != recorder.Header().Get(invocationHeader) {
		t.Errorf("%q, %q", ids.run, recorder.Header().Get(invocationHeader))
	}
}
