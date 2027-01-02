package foundryhost

import (
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
)

// What Application Insights receives: both envelopes of a run, the agent's identity, a retry, and no error text.
func TestInsights(t *testing.T) {
	t.Setenv("FOUNDRY_AGENT_NAME", "my-agent")
	t.Setenv("FOUNDRY_AGENT_VERSION", "3")
	busy, sent := true, []map[string]any{}
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		want(t, r.URL.Path, "/v2.1/track")
		if busy { // the first try fails
			busy = false
			w.Header().Set("retry-after-ms", "1")
			w.WriteHeader(http.StatusServiceUnavailable)
			return
		}
		data, _ := io.ReadAll(r.Body)
		if strings.Contains(string(data), "SECRET") {
			t.Errorf("text was sent: %s", data)
		}
		if err := json.Unmarshal(data, &sent); err != nil {
			t.Error(err)
		}
	}))
	defer server.Close()
	exporter, err := newInsights("InstrumentationKey=key;IngestionEndpoint="+server.URL+"/;LiveEndpoint=x", false, server.Client())
	if err != nil {
		t.Fatal(err)
	}
	provider := sdktrace.NewTracerProvider(sdktrace.WithBatcher(exporter))
	_, span := provider.Tracer(recordTracer).Start(t.Context(), recordName)
	span.SetAttributes(attribute.String("run_id", "r1"), attribute.String("gen_ai.agent.name", "a step"))
	span.RecordError(errors.New("SECRET"))
	span.SetStatus(codes.Error, "SECRET")
	span.End()
	_, other := provider.Tracer("another").Start(t.Context(), "a step") // not a record: no event
	other.End()
	if err := provider.Shutdown(t.Context()); err != nil {
		t.Fatal(err)
	}
	if len(sent) != 3 {
		t.Fatalf("%d items", len(sent))
	}
	for i, kind := range []string{"RemoteDependencyData", "EventData"} {
		data := sent[i]["data"].(map[string]any)
		base := data["baseData"].(map[string]any)
		properties := base["properties"].(map[string]any)
		want(t, data["baseType"], kind)
		want(t, base["name"], "agent.run")
		want(t, properties["run_id"], "r1")
		want(t, properties["gen_ai.agent.name"], "my-agent")
		want(t, properties["gen_ai.agent.id"], "my-agent:3")
		want(t, sent[i]["iKey"], "key")
		want(t, sent[i]["tags"].(map[string]any)["ai.operation.id"], span.SpanContext().TraceID().String())
	}
	want(t, duration(25*time.Hour+61*time.Second+5*time.Millisecond), "1.01:01:01.005")
	if _, err := newInsights("InstrumentationKey=key;IngestionEndpoint=http://x", false, nil); err == nil {
		t.Error("an address without TLS was accepted")
	}
}
