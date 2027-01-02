// Package fakemodel is a hand-written stand-in for the model, for tests: no Azure, no cost. It is not part of the agent.
package fakemodel

import (
	"context"
	"iter"
	"sync"

	"github.com/microsoft/agent-framework-go/agent"
	"github.com/microsoft/agent-framework-go/message"
	"github.com/microsoft/agent-framework-go/tool"

	"agent/foundryhost"
)

// Call is one call that a fake model received.
type Call struct {
	Agent string
	Texts []string // the text of each message, oldest first
}

// Models answers with Reply and records every call.
type Models struct {
	Reply func(call Call) (string, error)

	mutex sync.Mutex
	calls []Call
}

// Calls returns what was recorded.
func (m *Models) Calls() []Call {
	m.mutex.Lock()
	defer m.mutex.Unlock()
	return append([]Call(nil), m.calls...)
}

// NewAgent has the type foundryhost.NewAgent.
func (m *Models) NewAgent(name, instructions string, tools ...tool.Tool) *agent.Agent {
	run := func(_ context.Context, messages []*message.Message, _ ...agent.Option) iter.Seq2[*agent.ResponseUpdate, error] {
		return func(yield func(*agent.ResponseUpdate, error) bool) {
			call := Call{Agent: name}
			for _, m := range messages {
				text := ""
				for _, content := range m.Contents {
					if t, ok := content.(*message.TextContent); ok {
						text += t.Text
					}
				}
				call.Texts = append(call.Texts, text)
			}
			m.mutex.Lock()
			m.calls = append(m.calls, call)
			m.mutex.Unlock()
			reply, err := m.Reply(call)
			if err != nil {
				yield(nil, err)
				return
			}
			yield(&agent.ResponseUpdate{Role: message.RoleAssistant, AuthorName: name, Contents: message.Contents{&message.TextContent{Text: reply}}}, nil)
		}
	}
	return agent.New(agent.ProviderConfig{ProviderName: "fake", Run: run}, agent.Config{Name: name, Tools: tools, Middlewares: foundryhost.Observe(instructions)})
}
