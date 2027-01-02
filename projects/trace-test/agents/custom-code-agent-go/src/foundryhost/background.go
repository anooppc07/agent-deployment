package foundryhost

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/url"
	"os"
	"strings"
	"time"

	"github.com/Azure/azure-sdk-for-go/sdk/azcore"
	"github.com/Azure/azure-sdk-for-go/sdk/azcore/policy"
	"github.com/Azure/azure-sdk-for-go/sdk/azcore/runtime"
	"github.com/Azure/azure-sdk-for-go/sdk/azcore/streaming"
)

// backgroundLimit ends a background turn that hangs.
const backgroundLimit = 15 * time.Minute

// records keeps the responses of background requests, which the caller reads later with GET /responses/{id}. Foundry's evaluation calls
// an agent this way.
type records interface {
	create(ctx context.Context, user string, response object, input []object) error
	update(ctx context.Context, user string, response object) error
	load(ctx context.Context, user, id string) (response json.RawMessage, found bool, err error)
}

// newRecords uses Foundry's own storage in Foundry, because the later GET may reach another container, and files on your machine.
func (h *Host) newRecords(files *store) (records, error) {
	endpoint := os.Getenv("FOUNDRY_PROJECT_ENDPOINT")
	if !h.Hosted || endpoint == "" {
		return fileRecords{files}, nil
	}
	credential, err := Credential()
	if err != nil {
		return nil, err
	}
	return newFoundryRecords(endpoint, credential, nil), nil
}

type fileRecords struct{ store *store }

func (f fileRecords) create(ctx context.Context, user string, response object, _ []object) error {
	return f.update(ctx, user, response)
}

func (f fileRecords) update(_ context.Context, user string, response object) error {
	return f.store.save("response", user, response["id"].(string), response)
}

func (f fileRecords) load(_ context.Context, user, id string) (response json.RawMessage, found bool, err error) {
	found, err = f.store.load("response", user, id, &response)
	return response, found, err
}

// foundryRecords uses the storage that Microsoft's own hosts use. Foundry finds the user through the call id, not through a parameter.
type foundryRecords struct {
	url      string
	pipeline runtime.Pipeline // signs in as the agent, and retries
}

func newFoundryRecords(endpoint string, credential azcore.TokenCredential, transport policy.Transporter) foundryRecords {
	signIn := runtime.NewBearerTokenPolicy(credential, []string{"https://ai.azure.com/.default"}, nil)
	return foundryRecords{
		url: strings.TrimRight(endpoint, "/") + "/storage/responses",
		pipeline: runtime.NewPipeline("foundryhost", "v1", runtime.PipelineOptions{PerRetry: []policy.Policy{signIn}},
			&policy.ClientOptions{Transport: transport}),
	}
}

func (f foundryRecords) create(ctx context.Context, _ string, response object, input []object) error {
	_, err := f.send(ctx, http.MethodPost, "", object{"response": withoutNulls(response), "input_items": input, "history_item_ids": []string{}},
		http.StatusConflict) // a retry of a request that did arrive
	return err
}

func (f foundryRecords) update(ctx context.Context, _ string, response object) error {
	_, err := f.send(ctx, http.MethodPost, response["id"].(string), withoutNulls(response))
	return err
}

func (f foundryRecords) load(ctx context.Context, _, id string) (json.RawMessage, bool, error) {
	data, err := f.send(ctx, http.MethodGet, id, nil)
	var refused *azcore.ResponseError
	if errors.As(err, &refused) && (refused.StatusCode == http.StatusNotFound || refused.StatusCode == http.StatusBadRequest) {
		return nil, false, nil // 400: not an id of this service
	}
	return data, err == nil, err
}

func (f foundryRecords) send(ctx context.Context, method, id string, body any, alsoGood ...int) ([]byte, error) {
	address := f.url
	if id != "" {
		address += "/" + url.PathEscape(id)
	}
	request, err := runtime.NewRequest(ctx, method, address+"?api-version=v1")
	if err != nil {
		return nil, err
	}
	ForwardCallID(ctx, request.Raw().Header)
	if body != nil {
		data, err := json.Marshal(body)
		if err != nil {
			return nil, err
		}
		if err := request.SetBody(streaming.NopCloser(bytes.NewReader(data)), "application/json; charset=utf-8"); err != nil {
			return nil, err
		}
	}
	response, err := f.pipeline.Do(request)
	if err != nil {
		return nil, err
	}
	defer response.Body.Close()
	if !runtime.HasStatusCode(response, append(alsoGood, http.StatusOK, http.StatusCreated, http.StatusNoContent)...) {
		return nil, runtime.NewResponseError(response)
	}
	return io.ReadAll(response.Body)
}

func withoutNulls(response object) object {
	kept := object{}
	for name, value := range response {
		if value != nil {
			kept[name] = value
		}
	}
	return kept
}
