package foundryhost

import (
	"context"
	"errors"
	"net/http"
	"os"

	"github.com/Azure/azure-sdk-for-go/sdk/azcore"
	"github.com/Azure/azure-sdk-for-go/sdk/azidentity"
	"github.com/microsoft/agent-framework-go/agent"
	"github.com/microsoft/agent-framework-go/message"
	"github.com/microsoft/agent-framework-go/provider/foundryprovider"
	"github.com/microsoft/agent-framework-go/tool"
	"github.com/openai/openai-go/v3/option"
)

// NewAgent builds an Agent Framework agent on a model. The real one comes from Models; tests pass a fake.
type NewAgent func(name, instructions string, tools ...tool.Tool) *agent.Agent

// Models returns a NewAgent for the project's model. The model is "<connection>/<model>", so every call goes through the AI gateway.
func Models(credential azcore.TokenCredential) (NewAgent, error) {
	endpoint, model := os.Getenv("FOUNDRY_PROJECT_ENDPOINT"), os.Getenv("AZURE_AI_MODEL_DEPLOYMENT_NAME")
	if endpoint == "" {
		return nil, errors.New("FOUNDRY_PROJECT_ENDPOINT is not set (Foundry sets it in the hosted container)")
	}
	if model == "" {
		return nil, errors.New("AZURE_AI_MODEL_DEPLOYMENT_NAME is not set (the pipeline sets it from agent.yaml `model`)")
	}
	return func(name, instructions string, tools ...tool.Tool) *agent.Agent {
		return foundryprovider.NewAgent(endpoint, credential, foundryprovider.ModelDeployment(model), foundryprovider.AgentConfig{
			Config:             agent.Config{Name: name, Tools: tools, Middlewares: Observe(instructions)},
			Instructions:       instructions,
			DisableStoreOutput: true, // the host keeps the conversation, so the model service does not store it
			OpenAIOptions: []option.RequestOption{option.WithMiddleware(func(r *http.Request, next option.MiddlewareNext) (*http.Response, error) {
				ForwardCallID(r.Context(), r.Header)
				ForwardTrace(r.Context(), r.Header)
				return next(r)
			})},
		})
	}, nil
}

// Credential is the agent's own identity in Foundry, and your `az login` on your machine.
func Credential() (azcore.TokenCredential, error) { return azidentity.NewDefaultAzureCredential(nil) }

// Messages is the conversation, with the new message last, as Agent Framework messages.
func (t Turn) Messages() []*message.Message {
	var messages []*message.Message
	for _, earlier := range t.History {
		m := message.NewText(earlier.Text)
		m.Role = message.Role(earlier.Role)
		messages = append(messages, m)
	}
	return append(messages, message.NewText(t.Text))
}

// Converse is the plain Handler: the model answers the conversation.
func Converse(a *agent.Agent) Handler {
	return func(ctx context.Context, turn Turn, say func(string)) (*Pause, error) {
		for update, err := range a.Run(ctx, turn.Messages(), agent.Stream(true)) {
			if err != nil {
				return nil, err
			}
			say(update.String())
		}
		return nil, nil
	}
}
