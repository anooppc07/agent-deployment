package main

import (
	"context"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/Azure/azure-sdk-for-go/sdk/azcore"
	"github.com/Azure/azure-sdk-for-go/sdk/azcore/policy"
	"github.com/microsoft/agent-framework-go/tool"
	"go.opentelemetry.io/otel/propagation"

	"agent/fakemodel"
)

type fakeCredential struct{ err error }

func (f fakeCredential) GetToken(_ context.Context, options policy.TokenRequestOptions) (azcore.AccessToken, error) {
	return azcore.AccessToken{Token: "token-for-" + options.Scopes[0], ExpiresOn: time.Now().Add(time.Hour)}, f.err
}

// standIn is a stand-in for the AI gateway. It records each request.
func standIn(t *testing.T, status int, reply string, wait time.Duration) (*gateway, *[]string) {
	t.Helper()
	var requests []string
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		requests = append(requests, r.URL.String()+" "+r.Header.Get("Authorization")+" "+string(body))
		time.Sleep(wait)
		w.WriteHeader(status)
		_, _ = io.WriteString(w, reply)
	}))
	t.Cleanup(server.Close)
	callable, err := parseCallableAgents(" team/helper , team/worker:hosted,")
	if err != nil {
		t.Fatal(err)
	}
	return &gateway{url: server.URL + "/", scope: "app/.default", credential: fakeCredential{}, callable: callable, timeout: time.Second, maxCharacters: 13}, &requests
}

const answer = `{"output":[{"type":"reasoning"},{"type":"message","content":[{"type":"output_text","text":"HELPER-ANSWER"}]}]}`

func TestPromptAndHostedAgentsAreCalledAtTheirOwnPaths(t *testing.T) {
	g, requests := standIn(t, 200, answer, 0)
	for _, name := range []string{"team/helper", "team/worker"} {
		if got := g.ask(t.Context(), askInput{name, "q"}); got != "HELPER-ANSWER" {
			t.Error(got)
		}
	}
	want := `/ai/team/helper/openai/v1/responses Bearer token-for-app/.default {"input":"q"}` + "\n" +
		`/ai/team/worker/endpoint/protocols/openai/responses?api-version=v1 Bearer token-for-app/.default {"input":"q"}`
	if got := strings.Join(*requests, "\n"); got != want {
		t.Error(got)
	}
}

func TestAnAgentThatIsNotListedIsNeverCalled(t *testing.T) {
	g, requests := standIn(t, 200, answer, 0)
	for _, name := range []string{"team/other", "team/worker:hosted", "TEAM/HELPER", "", "team/helper/../other"} {
		if got := g.ask(t.Context(), askInput{name, "q"}); !strings.HasPrefix(got, "Not allowed") {
			t.Error(name, got)
		}
	}
	if got := g.ask(t.Context(), askInput{"team/helper", " "}); !strings.Contains(got, "empty") || len(*requests) != 0 {
		t.Error(got, *requests)
	}
}

func TestProblemsAreReportedInWordsWithoutTheToken(t *testing.T) {
	refused, _ := standIn(t, 403, `{"error":{"code":"AGENT_NOT_ALLOWED","message":"role missing"}}`, 0)
	slow, _ := standIn(t, 200, answer, 300*time.Millisecond)
	slow.timeout = 50 * time.Millisecond
	long, _ := standIn(t, 200, strings.Replace(answer, "HELPER", "THE-HELPER", 1), 0)
	noRole, _ := standIn(t, 200, answer, 0)
	noRole.credential = fakeCredential{errors.New("AADSTS501051")}
	garbled, _ := standIn(t, 200, `<html>`, 0)
	for want, g := range map[string]*gateway{"403 AGENT_NOT_ALLOWED role missing": refused, "timed out": slow, "cut at 13": long, "no role": noRole, "not readable": garbled} {
		if got := g.ask(t.Context(), askInput{"team/helper", "q"}); !strings.Contains(got, want) || strings.Contains(got, "token-for") {
			t.Errorf("%s: %s", want, got)
		}
	}
}

func TestSettings(t *testing.T) {
	for _, bad := range []string{"helper", "team/helper:prompt", "Team/helper", "team/a/b"} {
		if _, err := parseCallableAgents(bad); err == nil {
			t.Error(bad)
		}
	}
	if none, err := parseCallableAgents(""); err != nil || (&gateway{callable: none}).instructions("BASE") != "BASE" {
		t.Error(none, err)
	}
	t.Setenv("ASK_AGENT_TIMEOUT_SECONDS", "soon")
	if _, err := number("ASK_AGENT_TIMEOUT_SECONDS", 60); err == nil {
		t.Error("a wrong number was accepted")
	}
}

func TestTheToolTakesTheModelsArgumentsAndTheAgentStarts(t *testing.T) {
	g, _ := standIn(t, 200, answer, 0)
	got, err := g.askAgent().(tool.FuncTool).Call(t.Context(), `{"agent":"team/helper","question":"q"}`)
	if err != nil || got != "HELPER-ANSWER" {
		t.Error(got, err)
	}
	if build((&fakemodel.Models{}).NewAgent, g) == nil {
		t.Error("no agent")
	}
}

func TestTheOtherAgentsRunContinuesThisTrace(t *testing.T) {
	const id = "4bf92f3577b34da6a3ce929d0e0e4736"
	var received string
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		received = r.Header.Get("traceparent")
		_, _ = io.WriteString(w, answer)
	}))
	defer server.Close()
	g, _ := standIn(t, 200, answer, 0)
	g.url = server.URL
	ctx := propagation.TraceContext{}.Extract(t.Context(), propagation.MapCarrier{"traceparent": "00-" + id + "-00f067aa0ba902b7-01"})
	if _, err := g.askAgent().(tool.FuncTool).Call(ctx, `{"agent":"team/helper","question":"q"}`); err != nil || !strings.Contains(received, id) {
		t.Error(received, err)
	}
}
