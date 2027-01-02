// Custom-code agent: instructions, a model and your own Go tool.
package main

import (
	_ "embed"
	"log/slog"
	"os"

	"agent/foundryhost"
)

//go:embed instructions.md
var instructions string

func build(newAgent foundryhost.NewAgent) foundryhost.Handler {
	return foundryhost.Converse(newAgent("agent", instructions, requestDueDate()))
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
	return foundryhost.FromEnvironment(build(models)).Run()
}

func main() {
	if err := run(); err != nil {
		slog.Error("stopped", "error", err)
		os.Exit(1)
	}
}
