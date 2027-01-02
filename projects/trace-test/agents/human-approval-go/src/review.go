package main

import (
	"context"
	"encoding/json"
	"fmt"
	"log/slog"
	"strings"
	"time"

	"github.com/microsoft/agent-framework-go/agent"
	"github.com/microsoft/agent-framework-go/message"
	"go.opentelemetry.io/otel/attribute"

	"agent/foundryhost"
)

const (
	maxRevisions = 5 // a reviewer cannot loop the model for ever: the 6th "revise" is a rejection
	rejected     = "REJECTED: no draft was published."
)

// job is what the agent remembers while a draft waits for a person.
type job struct {
	Task  string   `json:"task"`
	Past  []revise `json:"past"` // each earlier draft with the feedback on it
	Draft string   `json:"draft"`
}

type revise struct {
	Draft    string `json:"draft"`
	Feedback string `json:"feedback"`
}

// reviewRequest is what the reviewer sees.
type reviewRequest struct {
	Draft string `json:"draft"`
	Round int    `json:"round"`
}

// decision is what the reviewer sends back. Feedback is used only for revise.
type decision struct {
	Action   string `json:"action"` // approve, revise or reject
	Feedback string `json:"feedback"`
}

// logDecision keeps one record per decision: a log line, and the custom event agent.decision in Application Insights.
// Never the task, the draft or the feedback. It cannot say who decided: see the README.
func logDecision(ctx context.Context, callID, action, outcome string, round int) {
	trace := foundryhost.TraceID(ctx)
	slog.Info("review decision", "at", time.Now().UTC().Format(time.RFC3339), "call_id", callID, "action", action, "outcome", outcome, "round", round, "trace_id", trace)
	foundryhost.RecordEvent(ctx, "agent.decision", attribute.String("call_id", callID), attribute.String("action", action),
		attribute.String("outcome", outcome), attribute.Int("round", round))
}

// build: draft -> pause for review -> approve | revise | reject.
func build(newAgent foundryhost.NewAgent) foundryhost.Handler {
	drafter := newAgent("drafter", instructions)
	return func(ctx context.Context, turn foundryhost.Turn, say func(string)) (*foundryhost.Pause, error) {
		if turn.Answer == nil {
			return draft(ctx, drafter, job{Task: turn.Text}, say)
		}
		var current job
		if err := json.Unmarshal(turn.Answer.State, &current); err != nil {
			return nil, fmt.Errorf("the stored draft is not readable: %w", err)
		}
		var answer decision
		if json.Unmarshal([]byte(turn.Answer.Output), &answer) != nil {
			return nil, foundryhost.BadAnswerError(`output must be JSON such as {"action": "approve"}.`)
		}
		callID, round := turn.Answer.CallID, len(current.Past)+1
		switch answer.Action {
		case "approve":
			logDecision(ctx, callID, answer.Action, "approved", round)
			say(current.Draft)
			return nil, nil
		case "reject":
			logDecision(ctx, callID, answer.Action, "rejected", round)
			say(rejected)
			return nil, nil
		case "revise":
			if strings.TrimSpace(answer.Feedback) == "" || len(current.Past) >= maxRevisions {
				logDecision(ctx, callID, answer.Action, "rejected", round)
				say(rejected)
				return nil, nil
			}
			logDecision(ctx, callID, answer.Action, "revision_requested", round)
			current.Past = append(current.Past, revise{current.Draft, answer.Feedback})
			return draft(ctx, drafter, current, say)
		}
		return nil, foundryhost.BadAnswerError("action must be approve, revise or reject.")
	}
}

// draft writes the next draft and stops. The caller gets a short PREVIEW message, and the draft itself in the pending request.
func draft(ctx context.Context, drafter *agent.Agent, current job, say func(string)) (*foundryhost.Pause, error) {
	messages := []*message.Message{message.NewText("Task: " + current.Task)}
	for _, past := range current.Past {
		earlier := message.NewText(past.Draft)
		earlier.Role = message.RoleAssistant
		messages = append(messages, earlier, message.NewText("Revision feedback: "+past.Feedback))
	}
	response, err := drafter.Run(ctx, messages).Collect()
	if err != nil {
		return nil, err
	}
	current.Draft = response.String()
	round := len(current.Past) + 1
	say(fmt.Sprintf("PREVIEW: a draft is ready for your review (round %d). Answer the pending request_info.", round))
	return &foundryhost.Pause{Request: reviewRequest{current.Draft, round}, State: current}, nil
}
