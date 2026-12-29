package foundryhost

import (
	"cmp"
	"encoding/json"
	"errors"
	"io"
	"os"
	"strings"
	"sync"
	"time"
)

type object = map[string]any

// reply builds one response, and streams it when events is set.
type reply struct {
	id       string
	response object
	text     strings.Builder
	message  string // the id of the message item, once there is text
	output   []object
	events   *Events

	mutex    sync.Mutex // guards events and sequence: keepAlive writes too
	sequence int
}

func newReply(id string, req *request, session string) *reply {
	response := object{
		"id": id, "response_id": id, "agent_reference": agentReference(), "object": "response", "created_at": time.Now().Unix(), "status": "in_progress", "model": req.model, "output": []object{},
		"error": nil, "incomplete_details": nil, "instructions": nil, "metadata": object{}, "parallel_tool_calls": false, "tools": []object{},
		"tool_choice": "auto", "temperature": nil, "top_p": nil, "previous_response_id": nil, "store": req.keep,
	}
	if req.background {
		response["background"] = true
	}
	if req.metadata != nil {
		response["metadata"] = req.metadata
	}
	if req.previous != "" {
		response["previous_response_id"] = req.previous
	}
	if req.conversation != "" {
		response["conversation"] = object{"id": req.conversation}
	}
	if session != "" {
		response["agent_session_id"] = session
	}
	return &reply{id: id, response: response}
}

// agentReference names the agent and its version, as Foundry gives them to the container.
func agentReference() object {
	reference := object{"type": "agent_reference", "name": cmp.Or(os.Getenv("FOUNDRY_AGENT_NAME"), "local")}
	if version := os.Getenv("FOUNDRY_AGENT_VERSION"); version != "" {
		reference["version"] = version
	}
	return reference
}

func (o *reply) send(name string, data object) {
	if o.events == nil {
		return
	}
	o.mutex.Lock()
	defer o.mutex.Unlock()
	data["type"], data["sequence_number"] = name, o.sequence
	o.sequence++
	o.events.Send(name, data)
}

func (o *reply) start() {
	o.send("response.created", object{"response": o.response})
	o.send("response.in_progress", object{"response": o.response})
}

// keepAlive sends a comment while the model is silent, so that no proxy closes the stream.
func (o *reply) keepAlive(every time.Duration) (stop func()) {
	done, ended := make(chan struct{}), make(chan struct{})
	go func() {
		defer close(ended)
		ticker := time.NewTicker(every)
		defer ticker.Stop()
		for {
			select {
			case <-done:
				return
			case <-ticker.C:
				o.mutex.Lock()
				_, _ = io.WriteString(o.events.w, ": keep-alive\n\n")
				_ = o.events.control.Flush()
				o.mutex.Unlock()
			}
		}
	}()
	return func() { close(done); <-ended }
}

func (o *reply) item(status string) object {
	content := []object{}
	if status == "completed" {
		content = append(content, o.part())
	}
	return object{"id": o.message, "response_id": o.id, "type": "message", "role": "assistant", "status": status, "content": content}
}

func (o *reply) part() object {
	return object{"type": "output_text", "text": o.text.String(), "annotations": []object{}, "logprobs": []object{}}
}

// say adds text to the answer.
func (o *reply) say(text string) {
	if text == "" {
		return
	}
	if o.message == "" {
		o.message = newID("msg", o.id)
		o.send("response.output_item.added", object{"output_index": 0, "item": o.item("in_progress")})
		o.send("response.content_part.added", object{"item_id": o.message, "output_index": 0, "content_index": 0, "part": o.part()})
	}
	o.text.WriteString(text)
	o.send("response.output_text.delta", object{"item_id": o.message, "output_index": 0, "content_index": 0, "delta": text, "logprobs": []object{}})
}

func (o *reply) closeMessage() {
	if o.message == "" || len(o.output) > 0 {
		return
	}
	o.send("response.output_text.done", object{"item_id": o.message, "output_index": 0, "content_index": 0, "text": o.text.String(), "logprobs": []object{}})
	o.send("response.content_part.done", object{"item_id": o.message, "output_index": 0, "content_index": 0, "part": o.part()})
	o.output = append(o.output, o.item("completed"))
	o.send("response.output_item.done", object{"output_index": 0, "item": o.output[0]})
}

// ask adds the question for a person, in the same shape as Agent Framework for Python.
func (o *reply) ask(callID string, request any) error {
	arguments, err := json.Marshal(object{"request_id": callID, "request": request})
	if err != nil {
		return err
	}
	o.closeMessage()
	index := len(o.output)
	item := object{"id": newID("fc", o.id), "type": "function_call", "name": "request_info", "response_id": o.id, "call_id": callID, "arguments": "", "status": "in_progress"}
	o.send("response.output_item.added", object{"output_index": index, "item": item})
	o.send("response.function_call_arguments.delta", object{"item_id": item["id"], "output_index": index, "delta": string(arguments)})
	o.send("response.function_call_arguments.done", object{"item_id": item["id"], "output_index": index, "name": "request_info", "arguments": string(arguments)})
	done := object{"id": item["id"], "type": "function_call", "name": "request_info", "response_id": o.id, "call_id": callID, "arguments": string(arguments), "status": "completed"}
	o.output = append(o.output, done)
	o.send("response.output_item.done", object{"output_index": index, "item": done})
	return nil
}

// finish ends the response. An error reaches the caller as one general line.
func (o *reply) finish(err error) object {
	if err != nil {
		o.response["status"], o.response["output"] = "failed", []object{}
		o.response["error"] = object{"code": "server_error", "message": ModelFailed}
		var bad BadAnswerError
		if errors.As(err, &bad) { // only in the background: otherwise the caller got a 400
			o.response["error"] = object{"code": "invalid_answer", "message": bad.Error()}
		}
		o.send("response.failed", object{"response": o.response})
		return o.response
	}
	o.closeMessage()
	if o.output != nil {
		o.response["output"] = o.output
	}
	o.response["status"], o.response["completed_at"] = "completed", time.Now().Unix()
	o.send("response.completed", object{"response": o.response})
	return o.response
}
