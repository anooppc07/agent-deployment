// Human approval: the agent drafts, pauses, and gives out the result only after a person approves it.
package main

import (
	_ "embed"
	"log/slog"
	"os"

	"agent/foundryhost"
)

//go:embed instructions.md
var instructions string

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
