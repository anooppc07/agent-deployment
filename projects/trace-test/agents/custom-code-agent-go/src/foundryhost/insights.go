package foundryhost

import (
	"cmp"
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"strings"
	"time"

	"github.com/Azure/azure-sdk-for-go/sdk/azcore/policy"
	"github.com/Azure/azure-sdk-for-go/sdk/azcore/runtime"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/codes"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/trace"
)

// startTraces sends the traces to the Application Insights that is connected to the Foundry project. Without one, the traces only
// give each run its ID. Microsoft has no Application Insights exporter for Go, so insights below is our own.
func startTraces() (stop func(context.Context) error, err error) {
	options := []sdktrace.TracerProviderOption{sdktrace.WithSampler(sdktrace.AlwaysSample())} // no run may be missing
	if connection := os.Getenv("APPLICATIONINSIGHTS_CONNECTION_STRING"); connection != "" {
		exporter, err := newInsights(connection, strings.EqualFold(os.Getenv("APPLICATIONINSIGHTS_AUTH_MODE"), "entra"), nil)
		if err != nil {
			return nil, err
		}
		options = append(options, sdktrace.WithBatcher(exporter, sdktrace.WithBatchTimeout(time.Second)))
	} else {
		slog.Warn("no Application Insights is connected: traces and run records are not kept")
	}
	provider := sdktrace.NewTracerProvider(options...)
	otel.SetTracerProvider(provider)
	return provider.Shutdown, nil
}

// insights writes spans to Application Insights, in the form that Microsoft's own exporters use.
type insights struct {
	url, key string
	pipeline runtime.Pipeline // retries
	identity map[string]string
}

func newInsights(connection string, signIn bool, transport policy.Transporter) (*insights, error) {
	settings := map[string]string{}
	for part := range strings.SplitSeq(connection, ";") {
		name, value, _ := strings.Cut(part, "=")
		settings[strings.ToLower(strings.TrimSpace(name))] = strings.TrimSpace(value)
	}
	key, endpoint := settings["instrumentationkey"], settings["ingestionendpoint"]
	if key == "" || !strings.HasPrefix(endpoint, "https://") {
		return nil, errors.New("APPLICATIONINSIGHTS_CONNECTION_STRING has no InstrumentationKey or no https IngestionEndpoint")
	}
	var policies []policy.Policy
	if signIn {
		credential, err := Credential()
		if err != nil {
			return nil, err
		}
		scope := cmp.Or(settings["aadaudience"], "https://monitor.azure.com") + "/.default"
		policies = append(policies, runtime.NewBearerTokenPolicy(credential, []string{scope}, nil))
	}
	name, version := os.Getenv("FOUNDRY_AGENT_NAME"), os.Getenv("FOUNDRY_AGENT_VERSION")
	return &insights{
		url: strings.TrimRight(endpoint, "/") + "/v2.1/track", key: key,
		pipeline: runtime.NewPipeline("foundryhost", "v1", runtime.PipelineOptions{PerRetry: policies}, &policy.ClientOptions{Transport: transport}),
		identity: map[string]string{
			"microsoft.foundry":            "True",
			"microsoft.foundry.project.id": os.Getenv("FOUNDRY_PROJECT_ARM_ID"),
			"gen_ai.agent.name":            name,
			"gen_ai.agent.version":         version,
			"gen_ai.agent.id":              cmp.Or(os.Getenv("FOUNDRY_AGENT_INSTANCE_CLIENT_ID"), name+":"+version),
		},
	}, nil
}

type envelope struct {
	Name string            `json:"name"`
	Time string            `json:"time"`
	Key  string            `json:"iKey"`
	Tags map[string]string `json:"tags"`
	Data object            `json:"data"`
}

// ExportSpans sends the span of a request as a request, and every other span as a dependency. A span's events and error text are left
// out, because they can hold data. A span of recordTracer is also sent as a custom event, such as agent.run: that is the run record.
func (i *insights) ExportSpans(ctx context.Context, spans []sdktrace.ReadOnlySpan) error {
	var all []envelope
	for _, span := range spans {
		properties := map[string]string{}
		for _, a := range span.Attributes() {
			properties[string(a.Key)] = a.Value.Emit()
		}
		for name, value := range i.identity { // the deployed agent, not a step inside it
			properties[name] = value
		}
		id, took := span.SpanContext().SpanID().String(), span.EndTime().Sub(span.StartTime())
		tags := map[string]string{"ai.operation.id": span.SpanContext().TraceID().String(), "ai.cloud.role": i.identity["gen_ai.agent.name"]}
		if span.Parent().SpanID().IsValid() {
			tags["ai.operation.parentId"] = span.Parent().SpanID().String()
		}
		if conversation := properties["conversation_id"]; conversation != "" {
			properties["gen_ai.conversation.id"] = conversation
		}
		kind := "InProc"
		if span.SpanKind() == trace.SpanKindClient {
			kind = "N/A"
		}
		data := object{"ver": 2, "name": span.Name(), "id": id, "duration": duration(took), "success": span.Status().Code != codes.Error,
			"properties": properties}
		if span.SpanKind() == trace.SpanKindServer {
			data["responseCode"] = "0"
			all = append(all, envelope{"Microsoft.ApplicationInsights.Request", timestamp(span.StartTime()), i.key, tags,
				object{"baseType": "RequestData", "baseData": data}})
			continue
		}
		data["resultCode"], data["type"] = "0", kind
		all = append(all, envelope{"Microsoft.ApplicationInsights.RemoteDependency", timestamp(span.StartTime()), i.key, tags,
			object{"baseType": "RemoteDependencyData", "baseData": data}})
		if span.InstrumentationScope().Name != recordTracer {
			continue
		}
		record := map[string]string{"duration_ms": fmt.Sprint(took.Milliseconds())}
		for name, value := range properties {
			record[name] = value
		}
		inside := map[string]string{"ai.operation.id": tags["ai.operation.id"], "ai.operation.parentId": id, "ai.cloud.role": tags["ai.cloud.role"]}
		all = append(all, envelope{"Microsoft.ApplicationInsights.Event", timestamp(span.EndTime()), i.key, inside, object{
			"baseType": "EventData", "baseData": object{"ver": 2, "name": span.Name(), "properties": record}}})
	}
	if err := i.send(ctx, all); err != nil {
		slog.Error("traces not sent", "items", len(all), "error", err)
	}
	return nil // logged above
}

// Shutdown has nothing to close.
func (i *insights) Shutdown(context.Context) error { return nil }

func (i *insights) send(ctx context.Context, all []envelope) error {
	request, err := runtime.NewRequest(ctx, http.MethodPost, i.url)
	if err != nil {
		return err
	}
	if err := runtime.MarshalAsJSON(request, all); err != nil {
		return err
	}
	response, err := i.pipeline.Do(request)
	if err != nil {
		return err
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK { // 206: only some were accepted
		return runtime.NewResponseError(response)
	}
	return nil
}

func timestamp(t time.Time) string { return t.UTC().Format("2006-01-02T15:04:05.000000Z") }

func duration(d time.Duration) string {
	ms := d.Milliseconds()
	return fmt.Sprintf("%d.%02d:%02d:%02d.%03d", ms/86400000, ms/3600000%24, ms/60000%60, ms/1000%60, ms%1000)
}
