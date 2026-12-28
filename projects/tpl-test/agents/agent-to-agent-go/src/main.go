// Agent-to-agent: answers its own questions and asks other agents for the rest, through the AI gateway.
package main

import (
	_ "embed"
	"fmt"
	"log/slog"
	"os"
	"strconv"
	"time"

	"agent/foundryhost"
)

//go:embed instructions.md
var instructions string

func build(newAgent foundryhost.NewAgent, gateway *gateway) foundryhost.Handler {
	return foundryhost.Converse(newAgent("agent", gateway.instructions(instructions), gateway.askAgent()))
}

func run() error {
	callable, err := parseCallableAgents(os.Getenv("CALLABLE_AGENTS")) // a typo stops the agent at start
	if err != nil {
		return err
	}
	seconds, err := number("ASK_AGENT_TIMEOUT_SECONDS", 60)
	if err != nil {
		return err
	}
	characters, err := number("ASK_AGENT_MAX_ANSWER_CHARS", 8000)
	if err != nil {
		return err
	}
	credential, err := foundryhost.Credential()
	if err != nil {
		return err
	}
	models, err := foundryhost.Models(credential)
	if err != nil {
		return err
	}
	return foundryhost.FromEnvironment(build(models, &gateway{
		url: os.Getenv("AI_GATEWAY_URL"), scope: os.Getenv("AI_GATEWAY_AGENTS_SCOPE"), credential: credential,
		callable: callable, timeout: time.Duration(seconds) * time.Second, maxCharacters: characters,
	})).Run()
}

func number(name string, standard int) (int, error) {
	text := os.Getenv(name)
	if text == "" {
		return standard, nil
	}
	value, err := strconv.Atoi(text)
	if err != nil || value < 1 {
		return 0, fmt.Errorf("%s must be a whole number above zero", name)
	}
	return value, nil
}

func main() {
	if err := run(); err != nil {
		slog.Error("stopped", "error", err)
		os.Exit(1)
	}
}
