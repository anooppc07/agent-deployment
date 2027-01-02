package foundryhost

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/Azure/azure-sdk-for-go/sdk/azcore"
	"github.com/Azure/azure-sdk-for-go/sdk/azcore/policy"
)

type fakeCredential struct{}

func (fakeCredential) GetToken(context.Context, policy.TokenRequestOptions) (azcore.AccessToken, error) {
	return azcore.AccessToken{Token: "test", ExpiresOn: time.Now().Add(time.Hour)}, nil
}

// The real model client must send the AI gateway's model name, and must not have the answer stored there.
func TestModelRequest(t *testing.T) {
	var body map[string]any
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewDecoder(r.Body).Decode(&body)
		w.WriteHeader(http.StatusBadRequest) // the request is all this test needs
	}))
	defer server.Close()
	before := http.DefaultTransport
	http.DefaultTransport = server.Client().Transport
	defer func() { http.DefaultTransport = before }()
	t.Setenv("FOUNDRY_PROJECT_ENDPOINT", server.URL+"/api/projects/test")
	t.Setenv("AZURE_AI_MODEL_DEPLOYMENT_NAME", "connection/model")

	newAgent, err := Models(fakeCredential{})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := Converse(newAgent("agent", "Be brief."))(t.Context(), Turn{Text: "Hello"}, func(string) {}); err == nil {
		t.Fatal("a refused model call must be an error")
	}
	if body["model"] != "connection/model" || body["store"] != false {
		t.Errorf("model %v, store %v", body["model"], body["store"])
	}
}
