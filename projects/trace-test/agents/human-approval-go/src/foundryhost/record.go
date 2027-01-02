package foundryhost

import (
	"cmp"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"iter"
	"log/slog"
	"net/http"
	"os"
	"slices"
	"sync"

	"github.com/microsoft/agent-framework-go/agent"
	"github.com/microsoft/agent-framework-go/message"
	"github.com/microsoft/agent-framework-go/provider/otelprovider"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/propagation"
	"go.opentelemetry.io/otel/trace"
)

const (
	recordName    = "agent.run"
	recordTracer  = "agent.records" // each span of this tracer is also sent as a custom event
	recordVersion = "1"             // raise it when you add, rename or remove a field
	mostToolCalls = 50              // listed by name in one record; tool_call_count has the real number
)

var traceContext propagation.TraceContext

// ForwardTrace sends the run's trace ID with a request, so that the call can be joined to the run.
func ForwardTrace(ctx context.Context, header http.Header) {
	traceContext.Inject(ctx, propagation.HeaderCarrier(header))
}

// TraceID is the trace of the current request.
func TraceID(ctx context.Context) string { return trace.SpanContextFromContext(ctx).TraceID().String() }

type runIDKey struct{}

type runIDs struct{ run, conversation string }

// withRunIDs names the request that the runs in ctx belong to.
func withRunIDs(ctx context.Context, run, conversation string) context.Context {
	return context.WithValue(ctx, runIDKey{}, runIDs{run, conversation})
}

type toolCall struct {
	Name    string `json:"name"`
	Outcome string `json:"outcome"`
}

// run collects one record: which agent version ran, which tools it chose, and how it ended. Never what was said.
type run struct {
	ids          runIDs
	step         string
	instructions string // a fingerprint, not the text
	usage        message.UsageDetails

	mutex sync.Mutex // tools may run at the same time
	tools []*toolCall
}

type runKey struct{}

// Observe records each run of an agent and traces its steps. The traces hold no message or tool text.
func Observe(instructions string) []agent.Middleware {
	sum := sha256.Sum256([]byte(instructions))
	record := agent.Hooks{
		Agent: func(next agent.RunFunc, ctx context.Context, messages []*message.Message, options ...agent.Option) iter.Seq2[*agent.ResponseUpdate, error] {
			return func(yield func(*agent.ResponseUpdate, error) bool) {
				current := &run{instructions: hex.EncodeToString(sum[:])[:12]}
				current.ids, _ = ctx.Value(runIDKey{}).(runIDs)
				if a, ok := agent.AgentFromContext(ctx); ok {
					current.step = a.Name()
				}
				ctx, span := current.start(ctx)
				err := errors.New("stopped early") // also what a panic leaves behind
				defer func() { current.end(ctx, span, outcomeOf(err), err) }()
				for update, problem := range next(context.WithValue(ctx, runKey{}, current), messages, options...) {
					if update != nil {
						current.usage.Add(update.Usage())
					}
					if !yield(update, problem) || problem != nil {
						err = cmp.Or(problem, err)
						return
					}
				}
				err = nil
			}
		},
		Function: func(next func(context.Context) (any, error), ctx context.Context, call *agent.FunctionInvocationContext) (any, error) {
			current, ok := ctx.Value(runKey{}).(*run)
			if !ok {
				return next(ctx)
			}
			made := &toolCall{call.Function.Name(), "error"}
			current.mutex.Lock()
			current.tools = append(current.tools, made)
			current.mutex.Unlock()
			result, err := next(ctx)
			if err == nil {
				current.mutex.Lock()
				made.Outcome = "ok"
				current.mutex.Unlock()
			}
			return result, err
		},
	}
	return []agent.Middleware{record, otelprovider.NewMiddleware(otelprovider.MiddlewareConfig{})}
}

func outcomeOf(err error) string {
	if err != nil {
		return "failed"
	}
	return "completed"
}

// recordRefused records a request that never reached the model.
func recordRefused(ctx context.Context) {
	refused := &run{}
	refused.ids, _ = ctx.Value(runIDKey{}).(runIDs)
	ctx, span := refused.start(ctx)
	refused.end(ctx, span, "refused", nil)
}

// start opens the span that holds all others of this run. It continues the caller's trace if the call brought one.
func (r *run) start(ctx context.Context) (context.Context, trace.Span) {
	return otel.Tracer(recordTracer).Start(ctx, recordName)
}

// RecordEvent sends a custom event of your own, such as a person's decision, with the IDs of the run. Never put text from a user in it.
func RecordEvent(ctx context.Context, name string, fields ...attribute.KeyValue) {
	ids, _ := ctx.Value(runIDKey{}).(runIDs)
	_, span := otel.Tracer(recordTracer).Start(ctx, name)
	span.SetAttributes(fields...)
	span.SetAttributes(
		attribute.String("schema_version", recordVersion),
		attribute.String("run_id", ids.run),
		attribute.String("conversation_id", ids.conversation),
		attribute.String("trace_id", span.SpanContext().TraceID().String()),
	)
	span.End()
}

// end writes the record as the attributes of the run's span. The exporter also sends them as the custom event agent.run.
func (r *run) end(ctx context.Context, span trace.Span, outcome string, err error) {
	r.mutex.Lock()
	tools := slices.Clone(r.tools)
	listed, _ := json.Marshal(append([]*toolCall{}, tools[:min(len(tools), mostToolCalls)]...))
	r.mutex.Unlock()
	errorType := ""
	if err != nil {
		errorType = fmt.Sprintf("%T", err) // the type only: an error's text can hold data
		span.SetStatus(codes.Error, "")
	}
	span.SetAttributes(
		attribute.String("schema_version", recordVersion),
		attribute.String("run_id", r.ids.run),
		attribute.String("conversation_id", r.ids.conversation),
		attribute.String("trace_id", span.SpanContext().TraceID().String()),
		attribute.String("step", r.step),
		attribute.String("instructions_version", r.instructions),
		attribute.String("model", os.Getenv("AZURE_AI_MODEL_DEPLOYMENT_NAME")),
		attribute.String("outcome", outcome),
		attribute.String("error_type", errorType),
		attribute.String("tool_calls", string(listed)),
		attribute.Int("tool_call_count", len(tools)),
		attribute.Int64("input_tokens", int64(r.usage.InputTokenCount)),
		attribute.Int64("output_tokens", int64(r.usage.OutputTokenCount)),
	)
	span.End()
	slog.InfoContext(ctx, "agent run", "run_id", r.ids.run, "outcome", outcome, "trace_id", span.SpanContext().TraceID().String())
}
