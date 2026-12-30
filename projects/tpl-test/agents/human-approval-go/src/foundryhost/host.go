// Package foundryhost runs a Go agent as a Microsoft Foundry hosted agent.
//
// Agent Framework for Go has no Foundry host of its own yet, so this package implements the container contract: it listens on port
// 8088, answers GET /readiness, serves the Responses protocol on POST /responses (JSON, server-sent events or background) and
// GET /responses/{id}, and optionally a second protocol on POST /invocations. It keeps each conversation in files under $HOME, which Foundry persists per session.
package foundryhost

import (
	"cmp"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"runtime/debug"
	"strings"
	"sync"
	"syscall"
	"time"

	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/propagation"
	"go.opentelemetry.io/otel/trace"
)

const (
	// Rejected answers a blank request. The model is never called for one.
	Rejected = "REJECTED: input must be a non-empty string"
	// ModelFailed is all a caller learns about a failure. The cause is in the agent's log.
	ModelFailed = "The model call failed. See the agent's logs."

	callIDHeader     = "x-agent-foundry-call-id"
	userHeader       = "x-agent-user-id"
	invocationHeader = "x-agent-invocation-id"
	maxBody          = 4 << 20
)

// Message is one earlier message of the conversation.
type Message struct {
	Role string `json:"role"` // user or assistant
	Text string `json:"text"`
}

// Turn is one request to the agent.
type Turn struct {
	Text    string    // what the user wrote; never blank, except when Answer is set
	History []Message // the conversation so far, oldest first
	Answer  *Answer   // set when the caller answers a Pause
}

// Pause ends a turn with a question for a person. The caller sees a function_call item named request_info.
type Pause struct {
	Request any // what the person sees
	State   any // what the agent needs to continue; stored, never sent to the caller
}

// Answer is the caller's reply to a Pause.
type Answer struct {
	CallID string          // the call_id of the Pause it answers
	Output string          // the caller's JSON
	State  json.RawMessage // the State of the Pause it answers
}

// BadAnswerError says that an Answer cannot be used. The caller gets a 400 with this text, and the pause stays open.
type BadAnswerError string

func (e BadAnswerError) Error() string { return string(e) }

// Handler is the agent. It calls say for each piece of the answer. Returning a Pause is optional.
type Handler func(ctx context.Context, turn Turn, say func(text string)) (*Pause, error)

// Host serves one agent.
type Host struct {
	Agent       Handler
	Invocations http.Handler // optional: serves POST /invocations
	StateDir    string       // default: $HOME/.agent-state
	Hosted      bool         // true in Foundry: a request without a user identity is refused
	SessionID   string       // set by Foundry

	running sync.WaitGroup // background turns
}

// FromEnvironment fills the settings that Foundry gives the container.
func FromEnvironment(agent Handler) *Host {
	return &Host{Agent: agent, Hosted: os.Getenv("FOUNDRY_HOSTING_ENVIRONMENT") != "", SessionID: os.Getenv("FOUNDRY_AGENT_SESSION_ID")}
}

type callIDKey struct{}

// ForwardCallID copies the platform's call id to a request to a Foundry service. Foundry needs it to know on whose behalf the agent
// calls.
func ForwardCallID(ctx context.Context, header http.Header) {
	if id, ok := ctx.Value(callIDKey{}).(string); ok && id != "" {
		header.Set(callIDHeader, id)
	}
}

// Handler returns the HTTP handler. Tests use it directly; Run serves it.
func (h *Host) Handler() (http.Handler, error) {
	dir := h.StateDir
	if dir == "" {
		home, err := os.UserHomeDir()
		if err != nil {
			return nil, fmt.Errorf("no home directory for the conversations: %w", err)
		}
		dir = filepath.Join(home, ".agent-state")
	}
	store, err := newStore(dir)
	if err != nil {
		return nil, err
	}
	mux := http.NewServeMux()
	mux.HandleFunc("GET /readiness", func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(http.StatusOK) })
	records, err := h.newRecords(store)
	if err != nil {
		return nil, err
	}
	protocol := &responses{host: h, store: store, records: records}
	mux.Handle("POST /responses", h.identified(protocol))
	mux.Handle("GET /responses/{id}", h.identified(http.HandlerFunc(protocol.read)))
	if h.Invocations != nil {
		mux.Handle("POST /invocations", h.identified(named(h.Invocations)))
	}
	return mux, nil
}

// identified refuses a hosted request without a user, limits the body, passes on the call id, and turns a panic into an error.
func (h *Host) identified(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		defer func() {
			if p := recover(); p != nil {
				slog.Error("request panicked", "panic", p, "stack", string(debug.Stack()))
				WriteError(w, http.StatusInternalServerError, "server_error", ModelFailed)
			}
		}()
		if h.SessionID != "" {
			w.Header().Set("x-agent-session-id", h.SessionID)
		}
		if h.Hosted && r.Header.Get(userHeader) == "" {
			WriteError(w, http.StatusBadRequest, "missing_user", "The request has no user identity.")
			return
		}
		r.Body = http.MaxBytesReader(w, r.Body, maxBody)
		ctx := traceContext.Extract(r.Context(), propagation.HeaderCarrier(r.Header)) // the run continues the caller's trace
		if r.Method == http.MethodPost {
			var span trace.Span
			ctx, span = otel.Tracer("agent.records").Start(ctx, r.Method+" "+r.URL.Path, trace.WithSpanKind(trace.SpanKindServer))
			defer span.End()
		}
		next.ServeHTTP(w, r.WithContext(context.WithValue(ctx, callIDKey{}, r.Header.Get(callIDHeader))))
	})
}

// named gives an invocation its ID. The caller receives it in a header.
func named(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		id := cmp.Or(r.Header.Get(invocationHeader), newID("inv", ""))
		w.Header().Set(invocationHeader, id)
		next.ServeHTTP(w, r.WithContext(withRunIDs(r.Context(), id, "")))
	})
}

// Run serves the agent until the platform stops the container, then lets running requests finish.
func (h *Host) Run() error {
	handler, err := h.Handler()
	if err != nil {
		return err
	}
	stopTraces, err := startTraces()
	if err != nil {
		return err
	}
	port := os.Getenv("PORT")
	if port == "" {
		port = "8088"
	}
	server := &http.Server{Addr: ":" + port, Handler: handler, ReadHeaderTimeout: 10 * time.Second}
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGTERM, os.Interrupt)
	defer stop()
	failed := make(chan error, 1)
	go func() { failed <- server.ListenAndServe() }()
	slog.Info("listening", "port", port)
	select {
	case err := <-failed:
		return err
	case <-ctx.Done():
		grace, cancel := context.WithTimeout(context.Background(), 25*time.Second)
		defer cancel()
		err := server.Shutdown(grace)
		done := make(chan struct{})
		go func() { h.running.Wait(); close(done) }()
		select {
		case <-done:
		case <-grace.Done():
			slog.Warn("stopped with background turns still running")
		}
		last, cancelLast := context.WithTimeout(context.Background(), 4*time.Second)
		defer cancelLast()
		return errors.Join(err, stopTraces(last))
	}
}

// WriteJSON writes one JSON reply.
func WriteJSON(w http.ResponseWriter, status int, body any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	if err := json.NewEncoder(w).Encode(body); err != nil {
		slog.Warn("reply not sent", "error", err)
	}
}

// WriteError writes the error shape that both protocols use. Never put the text of an internal error in message.
func WriteError(w http.ResponseWriter, status int, code, message string) {
	source := "user"
	if status >= 500 {
		source = "upstream"
	}
	w.Header().Set("x-platform-error-source", source)
	WriteJSON(w, status, map[string]any{"error": map[string]any{"code": code, "message": message}})
}

// ReadJSON reads a JSON body. It answers a bad one itself and then returns false.
func ReadJSON(w http.ResponseWriter, r *http.Request) (map[string]json.RawMessage, bool) {
	data, err := io.ReadAll(r.Body)
	var tooLarge *http.MaxBytesError
	if errors.As(err, &tooLarge) {
		WriteError(w, http.StatusRequestEntityTooLarge, "too_large", "The request is too large.")
		return nil, false
	}
	var body map[string]json.RawMessage
	if err != nil || json.Unmarshal(data, &body) != nil || body == nil {
		WriteError(w, http.StatusBadRequest, "invalid_json", "The body must be a JSON object.")
		return nil, false
	}
	return body, true
}

// Events writes server-sent events. It is for one goroutine at a time.
type Events struct {
	w       http.ResponseWriter
	control *http.ResponseController
}

// NewEvents starts an event stream.
func NewEvents(w http.ResponseWriter) *Events {
	w.Header().Set("Content-Type", "text/event-stream")
	w.Header().Set("Cache-Control", "no-cache")
	w.WriteHeader(http.StatusOK)
	return &Events{w: w, control: http.NewResponseController(w)}
}

// Send writes one event. A blank name leaves out the event line. A caller that has gone away cancels the request's context, so a
// failed write needs no handling here.
func (e *Events) Send(name string, data any) {
	body, err := json.Marshal(data)
	if err != nil {
		slog.Error("event not sent", "error", err)
		return
	}
	var event strings.Builder
	if name != "" {
		event.WriteString("event: " + name + "\n")
	}
	event.WriteString("data: " + string(body) + "\n\n")
	_, _ = io.WriteString(e.w, event.String())
	_ = e.control.Flush()
}
