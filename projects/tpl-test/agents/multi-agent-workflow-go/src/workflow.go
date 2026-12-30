package main

import (
	"context"
	"errors"

	"github.com/microsoft/agent-framework-go/message"
	"github.com/microsoft/agent-framework-go/workflow"
	"github.com/microsoft/agent-framework-go/workflow/agentworkflow"
	"github.com/microsoft/agent-framework-go/workflow/inproc"

	"agent/foundryhost"
)

// Both agents get the same rules and facts, so the reviewer can check the draft and refuse on its own.
const (
	drafterRole = "\nYour role\n- You write the draft answer to the user's message. A reviewer checks it next.\n"
	reviewRole  = "\nYour role\n- You check the draft above against the approved facts and the rules, and correct it. Reply with the final " +
		"answer to the user only. Do not mention the draft or the review.\n"
)

// build: drafter -> reviewer. The caller sees only the reviewer's text. Every request gets a new workflow, so nothing is shared.
func build(newAgent foundryhost.NewAgent) foundryhost.Handler {
	return func(ctx context.Context, turn foundryhost.Turn, say func(string)) (_ *foundryhost.Pause, err error) {
		flow, err := agentworkflow.NewSequentialWorkflowBuilder(
			newAgent("drafter", instructions+drafterRole),
			newAgent("reviewer", instructions+reviewRole),
		).WithName("draft-and-review").Build()
		if err != nil {
			return nil, err
		}
		// Lockstep keeps the request's context: its run ID, its trace and its cancellation reach both agents.
		run, err := inproc.Lockstep.RunStreaming(ctx, flow, turn.Messages())
		if err != nil {
			return nil, err
		}
		defer func() { err = errors.Join(err, run.Close(context.WithoutCancel(ctx))) }()
		emitEvents := true
		if _, err := run.TrySendMessage(ctx, workflow.TurnToken{EmitEvents: &emitEvents}); err != nil {
			return nil, err
		}
		var final []*message.Message
		for event, err := range run.WatchStream(ctx) {
			if err != nil {
				return nil, err
			}
			switch e := event.(type) {
			case workflow.ErrorEvent:
				return nil, e.Error
			case workflow.ExecutorFailedEvent:
				return nil, e.Error
			case workflow.OutputEvent:
				if messages, ok := e.Output.([]*message.Message); ok {
					final = messages
				}
			}
		}
		if len(final) == 0 {
			return nil, errors.New("the workflow ended without an answer")
		}
		say(final[len(final)-1].String()) // the reviewer speaks last
		return nil, nil
	}
}
