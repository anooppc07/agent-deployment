// Responses and Invocations agent: one agent, two protocols in one container.
//
//   - Responses (POST /responses): conversations. The host keeps the history.
//   - Invocations (POST /invocations): one-shot jobs with your own JSON. Nothing is remembered between calls. See invocations.go.
package main

import (
	_ "embed"
	"log/slog"
	"os"

	"agent/foundryhost"
)

//go:embed instructions.md
var instructions string

func build(newAgent foundryhost.NewAgent) *foundryhost.Host {
	answer := foundryhost.Converse(newAgent("agent", instructions))
	host := foundryhost.FromEnvironment(answer)
	host.Invocations = invocations(answer)
	return host
}

func run() error {
	credential, err := foundryhost.Credential()
	if err != nil {
		return err
	}
	models, err := foundryhost.Models(credential)
	if err != nil {
		return err
	}
	return build(models).Run()
}

func main() {
	if err := run(); err != nil {
		slog.Error("stopped", "error", err)
		os.Exit(1)
	}
}
