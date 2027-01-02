package foundryhost

import (
	"cmp"
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"maps"
	"net/http"
	"runtime/debug"
	"strings"
	"time"
)

// responses serves the Responses protocol.
type responses struct {
	host    *Host
	store   *store
	records records
}

type request struct {
	user, conversation, previous string
	stream, keep, background     bool
	model                        string
	metadata                     json.RawMessage
	turn                         Turn
	callID                       string // the pause that turn.Answer replies to
}

// openPause is what the store keeps for a question that waits for a person.
type openPause struct {
	Conversation string          `json:"conversation"`
	Response     string          `json:"response"`
	History      []Message       `json:"history"`
	State        json.RawMessage `json:"state"`
}

type badRequest struct{ code, message string }

func (e badRequest) Error() string { return e.message }

func invalid(message string) error { return badRequest{"invalid_request", message} }

type inputItem struct {
	Type    string          `json:"type"`
	Role    string          `json:"role"`
	Content json.RawMessage `json:"content"`
	CallID  string          `json:"call_id"`
	Output  json.RawMessage `json:"output"`
}

func field[T any](body map[string]json.RawMessage, name string) (value T, err error) {
	if raw, ok := body[name]; ok && string(raw) != "null" {
		if json.Unmarshal(raw, &value) != nil {
			err = invalid(name + " has the wrong type.")
		}
	}
	return value, err
}

func parse(r *http.Request, body map[string]json.RawMessage) (*request, error) {
	user := cmp.Or(r.Header.Get(userHeader), "local") // Host.identified has refused a hosted request without a user
	req := &request{user: user, metadata: body["metadata"]}
	var errs [5]error
	var keep *bool
	req.stream, errs[0] = field[bool](body, "stream")
	req.previous, errs[1] = field[string](body, "previous_response_id")
	req.model, errs[2] = field[string](body, "model")
	req.background, errs[3] = field[bool](body, "background")
	keep, errs[4] = field[*bool](body, "store")
	if err := errors.Join(errs[:]...); err != nil {
		var first badRequest
		errors.As(err, &first)
		return nil, first
	}
	req.keep = keep == nil || *keep
	if req.background && !req.keep {
		return nil, invalid("background needs store: true.")
	}
	if raw, ok := body["conversation"]; ok && string(raw) != "null" { // an id, or {"id": ...}
		var object struct {
			ID string `json:"id"`
		}
		if json.Unmarshal(raw, &req.conversation) != nil && json.Unmarshal(raw, &object) != nil {
			return nil, invalid("conversation has the wrong type.")
		}
		req.conversation = cmp.Or(req.conversation, object.ID)
	}
	if req.conversation != "" && req.previous != "" {
		return nil, invalid("Send conversation or previous_response_id, not both.")
	}
	return req, req.parseInput(body["input"])
}

func (req *request) parseInput(raw json.RawMessage) error {
	if raw == nil || json.Unmarshal(raw, &req.turn.Text) == nil && string(raw) != "null" {
		return nil // a missing input is a blank one
	}
	var items []inputItem
	if string(raw) == "null" || json.Unmarshal(raw, &items) != nil {
		return invalid("input must be a string or a list of items.")
	}
	var messages []Message
	for _, item := range items {
		switch cmp.Or(item.Type, "message") {
		case "message":
			text, err := contentText(item.Content)
			if err != nil {
				return err
			}
			if item.Role != "user" && item.Role != "assistant" {
				return invalid("A message must have the role user or assistant.") // the agent's instructions are not the caller's to set
			}
			messages = append(messages, Message{item.Role, text})
		case "function_call_output":
			if req.callID != "" || item.CallID == "" {
				return invalid("Send one function_call_output with its call_id.")
			}
			var output string
			if json.Unmarshal(item.Output, &output) != nil {
				return invalid("The output of a function_call_output must be a string.")
			}
			req.callID, req.turn.Answer = item.CallID, &Answer{CallID: item.CallID, Output: output}
		default:
			return invalid("This agent accepts message and function_call_output items only.")
		}
	}
	if req.callID != "" && len(messages) > 0 {
		return invalid("Send an answer or a message, not both.")
	}
	if n := len(messages); n > 0 {
		if messages[n-1].Role != "user" {
			return invalid("The last message must have the role user.")
		}
		req.turn.History, req.turn.Text = messages[:n-1], messages[n-1].Text
	}
	return nil
}

func contentText(raw json.RawMessage) (string, error) {
	var text string
	if json.Unmarshal(raw, &text) == nil {
		return text, nil
	}
	var parts []struct {
		Type string `json:"type"`
		Text string `json:"text"`
	}
	if json.Unmarshal(raw, &parts) != nil {
		return "", invalid("The content of a message must be a string or a list of text parts.")
	}
	var all strings.Builder
	for _, part := range parts {
		switch part.Type {
		case "input_text", "output_text", "text":
			all.WriteString(part.Text)
		default:
			return "", invalid("This agent accepts text only.")
		}
	}
	return all.String(), nil
}

func (s *responses) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	body, ok := ReadJSON(w, r)
	if !ok {
		return
	}
	req, err := parse(r, body)
	var pause *openPause
	unlock := func() {}
	if err == nil {
		if req.conversation != "" || req.previous != "" || req.callID != "" {
			unlock = s.store.lock(req.user) // one request at a time in a running conversation
		}
		pause, err = s.recall(req)
	}
	if err != nil {
		unlock()
		writeRequestError(w, err)
		return
	}

	id := r.Header.Get("x-agent-response-id") // Foundry may choose the id
	if id == "" {
		id = newID("caresp", cmp.Or(req.previous, req.conversation))
	}
	r = r.WithContext(withRunIDs(r.Context(), id, req.conversation))
	out := newReply(id, req, s.host.SessionID)
	if req.background {
		s.background(w, r, req, out, pause, unlock)
		return
	}
	defer unlock()
	begin := func() (stop func()) {
		out.events = NewEvents(w)
		out.start()
		return out.keepAlive(15 * time.Second)
	}
	// A new message streams as the model writes. An answer to a pause may be refused, and a refusal needs an HTTP status, so its
	// reply is held back until the agent has accepted it.
	live := req.stream && pause == nil
	var held strings.Builder
	say := func(text string) { held.WriteString(text) }
	if live {
		defer begin()()
		say = out.say
	}
	question, err := s.run(r.Context(), req, say)
	var bad BadAnswerError
	if errors.As(err, &bad) && !live {
		WriteError(w, http.StatusBadRequest, "invalid_answer", bad.Error())
		return
	}
	if req.stream && !live {
		defer begin()()
	}
	out.say(held.String())
	final := s.finish(req, out, question, pause, err)
	if !req.stream {
		WriteJSON(w, http.StatusOK, final)
	}
}

// finish stores the turn and ends the reply.
func (s *responses) finish(req *request, out *reply, question *Pause, answered *openPause, err error) object {
	if err == nil {
		err = s.remember(req, out, question, answered)
	}
	if err != nil {
		slog.Error("turn failed", "response", out.id, "error", err)
	}
	return out.finish(err)
}

// background answers at once and lets the turn go on without the caller, who reads the result with GET /responses/{id}. With stream: true
// the caller can also follow it live.
func (s *responses) background(w http.ResponseWriter, r *http.Request, req *request, out *reply, pause *openPause, unlock func()) {
	if err := s.records.create(r.Context(), req.user, out.response, []object{req.inputItem(out.id)}); err != nil {
		unlock()
		slog.Error("background response not created", "response", out.id, "error", err)
		WriteError(w, http.StatusInternalServerError, "server_error", "The background response could not be created.")
		return
	}
	turn := func() {
		defer unlock()
		ctx, cancel := context.WithTimeout(context.WithoutCancel(r.Context()), backgroundLimit)
		defer cancel()
		question, err := s.run(ctx, req, out.say)
		final := s.finish(req, out, question, pause, err)
		save, cancelSave := context.WithTimeout(context.WithoutCancel(r.Context()), time.Minute)
		defer cancelSave()
		if err := s.records.update(save, req.user, final); err != nil {
			slog.Error("background response not saved", "response", out.id, "error", err)
		}
	}
	s.host.running.Add(1)
	if req.stream {
		defer s.host.running.Done()
		out.events = NewEvents(w)
		out.start()
		defer out.keepAlive(15 * time.Second)()
		turn()
		return
	}
	accepted := maps.Clone(out.response) // the turn changes the original
	go func() {
		defer s.host.running.Done()
		turn()
	}()
	WriteJSON(w, http.StatusOK, accepted)
}

// read serves GET /responses/{id} for a background response.
func (s *responses) read(w http.ResponseWriter, r *http.Request) {
	response, found, err := s.records.load(r.Context(), cmp.Or(r.Header.Get(userHeader), "local"), r.PathValue("id"))
	switch {
	case err != nil:
		slog.Error("background response not read", "error", err)
		WriteError(w, http.StatusInternalServerError, "server_error", "The response could not be read.")
	case !found:
		WriteError(w, http.StatusNotFound, "response_not_found", "No background response with this id.")
	default:
		WriteJSON(w, http.StatusOK, response)
	}
}

// inputItem is what the caller sent, as Foundry stores it with a background response.
func (req *request) inputItem(responseID string) object {
	if req.turn.Answer != nil {
		return object{"id": newID("fco", responseID), "type": "function_call_output", "call_id": req.callID, "output": req.turn.Answer.Output, "status": "completed"}
	}
	return object{"id": newID("msg", responseID), "type": "message", "role": "user", "status": "completed",
		"content": []object{{"type": "input_text", "text": req.turn.Text}}}
}

func writeRequestError(w http.ResponseWriter, err error) {
	var bad badRequest
	if !errors.As(err, &bad) {
		slog.Error("conversation not read", "error", err)
		WriteError(w, http.StatusInternalServerError, "server_error", "The conversation could not be read.")
		return
	}
	status := http.StatusBadRequest
	if strings.HasSuffix(bad.code, "_not_found") {
		status = http.StatusNotFound
	}
	WriteError(w, status, bad.code, bad.message)
}

func (s *responses) run(ctx context.Context, req *request, say func(string)) (question *Pause, err error) {
	defer func() { // a panic in the agent ends the turn, not the conversation
		if p := recover(); p != nil {
			question, err = nil, fmt.Errorf("the agent panicked: %v\n%s", p, debug.Stack())
		}
	}()
	if req.turn.Answer == nil && strings.TrimSpace(req.turn.Text) == "" {
		say(Rejected)
		recordRefused(ctx)
		return nil, nil
	}
	return s.host.Agent(ctx, req.turn, say)
}

// recall adds what the store knows: the conversation so far, or the pause that this request answers.
func (s *responses) recall(req *request) (*openPause, error) {
	if req.callID != "" {
		var pause openPause
		found, err := s.store.load("pause", req.user, req.callID, &pause)
		if err != nil {
			return nil, err
		}
		if !found || req.conversation != pause.Conversation || (req.previous != "" && req.previous != pause.Response) {
			return nil, badRequest{"no_open_request", "No open request with this call_id waits for an answer in this conversation."}
		}
		req.turn.History, req.turn.Answer.State = pause.History, pause.State
		return &pause, nil
	}
	if key := cmp.Or(req.conversation, req.previous); key != "" {
		var stored []Message
		found, err := s.store.load("history", req.user, key, &stored)
		if err != nil {
			return nil, err
		}
		if !found && req.previous != "" {
			return nil, badRequest{"previous_response_not_found", "No earlier response with this id. It may be older than 30 days."}
		}
		req.turn.History = append(stored, req.turn.History...)
	}
	return nil, nil
}

// remember stores the turn. The answered pause is removed first: an answer works once, whatever happens next.
func (s *responses) remember(req *request, out *reply, question *Pause, answered *openPause) error {
	if answered != nil {
		if err := s.store.remove("pause", req.user, req.callID); err != nil {
			return err
		}
	}
	if !req.keep {
		if question != nil {
			return errors.New("a turn that waits for a person needs store: true")
		}
		return nil
	}
	history := req.turn.History
	if text := out.text.String(); text != Rejected {
		if req.turn.Answer == nil {
			history = append(history, Message{"user", req.turn.Text})
		}
		history = append(history, Message{"assistant", text})
	}
	history = history[max(0, len(history)-maxMessages):]
	if question != nil {
		state, err := json.Marshal(question.State)
		if err != nil {
			return err
		}
		callID := newID("call", out.id)
		if err := s.store.save("pause", req.user, callID, openPause{req.conversation, out.id, history, state}); err != nil {
			return err
		}
		if err := out.ask(callID, question.Request); err != nil {
			return err
		}
	}
	if req.conversation != "" {
		if err := s.store.save("history", req.user, req.conversation, history); err != nil {
			return err
		}
	}
	return s.store.save("history", req.user, out.id, history)
}

// newID returns an id in Foundry's format: prefix, 18 characters that related ids share, 32 random characters.
func newID(prefix, related string) string {
	shared := ""
	if _, rest, ok := strings.Cut(related, "_"); ok && len(rest) == 50 {
		shared = rest[:18]
	}
	if shared == "" {
		shared = random(8) + "00"
	}
	return prefix + "_" + shared + random(16)
}

func random(bytes int) string {
	data := make([]byte, bytes)
	_, _ = rand.Read(data) // never fails
	return hex.EncodeToString(data)
}
