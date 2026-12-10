# Plan tests with mocked providers: the registry (model-meta-*) and other projects' limits (model-limit-*) are
# mocked as if read from APIM. No Azure access.
variables {
  project      = "models-demo"
  projects_dir = "tests/fixtures/repo-projects" # a snapshot of models-demo and platform-eval, not projects/: a project's
  # own change (a new model, new limits) mustn't break the platform's tests
  environment = "dev"
  # Fixture platform coordinates (in the pipeline: GitHub environment variables).
  apim_subscription_id    = "00000000-0000-0000-0000-000000000000"
  apim_resource_group     = "rg"
  apim_name               = "apim"
  foundry_subscription_id = "8c85e375-8177-4a9c-8389-441a77137e47"
  foundry_resource_group  = "rg-ai-gateway-sandbox"
  foundry_account         = "aif-sbx-agents-bbf0o"
}

# models-demo adopts its existing Foundry project (foundry.existing: true); mocked providers can't import, so the
# project's planned state is overridden.
override_resource {
  target = azapi_resource.foundry_project
}

mock_provider "azurerm" {
  mock_data "azurerm_api_management" {
    defaults = {
      id          = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.ApiManagement/service/apim"
      name        = "apim"
      gateway_url = "https://apim.azure-api.net"
    }
  }
}

# Default for every azapi_resource_list: the shared policy fragments are deployed. Each run overrides named_values.
mock_provider "azapi" {
  mock_data "azapi_resource" {
    defaults = { location = "eastus2" }
  }
  mock_data "azapi_resource_list" {
    defaults = {
      output = { value = [{ name = "model-api-caller" }, { name = "model-api-route" }, { name = "project-outbound" }, { name = "model-content-safety" }, { name = "tool-caller" }, { name = "tool-route" }] }
    }
  }
}

run "creates_the_foundry_project" {
  command = plan

  variables {
    project      = "cs-fixture" # tests/fixtures/projects/cs-fixture: foundry.project shared-foundry, not adopted
    projects_dir = "tests/fixtures/projects"
  }

  override_data {
    target = data.azapi_resource_list.named_values
    values = {
      output = {
        value = [
          { name = "tool-meta-models-demo-ms-learn", properties = { value = "{\"project\":\"models-demo\",\"name\":\"ms-learn\",\"endpoint\":\"https://apim.azure-api.net/tools/models-demo/ms-learn/mcp\",\"foundry_projects\":[\"models-demo\"],\"tools\":[{\"name\":\"microsoft_docs_search\",\"impact\":\"read\"}]}" } },
          { name = "agents-app-id", properties = { value = "11111111-2222-3333-4444-555555555555" } },
          { name = "model-meta-gpt-5-mini", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5-mini\",\"backend_id\":\"b\",\"deployment\":\"gpt-5-mini\",\"kill_switch\":\"ks\",\"model\":\"gpt-5-mini\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":250000}" } },
          { name = "model-meta-gpt-5-4-mini", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5.4-mini\",\"backend_id\":\"b4\",\"deployment\":\"gpt-5.4-mini\",\"kill_switch\":\"ks4\",\"model\":\"gpt-5.4-mini\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":20000}" } },
          { name = "model-meta-gpt-5-1", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5.1\",\"backend_id\":\"bj\",\"deployment\":\"gpt-5.1\",\"kill_switch\":\"ksj\",\"model\":\"gpt-5.1\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":150000,\"purpose\":\"judge\"}" } },
          { name = "model-meta-gpt-x", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-x\",\"backend_id\":\"bx\",\"deployment\":\"gpt-x\",\"kill_switch\":\"ksx\",\"model\":\"gpt-x\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":250000}" } },
        ]
      }
    }
  }

  assert {
    condition     = azapi_resource.foundry_project["shared-foundry"].parent_id == "/subscriptions/8c85e375-8177-4a9c-8389-441a77137e47/resourceGroups/rg-ai-gateway-sandbox/providers/Microsoft.CognitiveServices/accounts/aif-sbx-agents-bbf0o"
    error_message = "The Foundry project is created in the environment's agent account."
  }
  assert {
    condition     = azapi_resource.foundry_project["shared-foundry"].location == "eastus2" && azapi_resource.foundry_project["shared-foundry"].identity[0].type == "SystemAssigned"
    error_message = "The project sits in the account's region and has its own managed identity (it calls the gateway)."
  }
  assert {
    condition     = output.foundry_project_endpoint == "https://aif-sbx-agents-bbf0o.services.ai.azure.com/api/projects/shared-foundry"
    error_message = "The agent pipeline deploys to this endpoint."
  }
}

run "builds_connection_and_policy_from_registry" {
  command = plan

  override_data {
    target = data.azapi_resource_list.named_values
    values = {
      output = {
        value = [
          { name = "tool-meta-models-demo-ms-learn", properties = { value = "{\"project\":\"models-demo\",\"name\":\"ms-learn\",\"endpoint\":\"https://apim.azure-api.net/tools/models-demo/ms-learn/mcp\",\"foundry_projects\":[\"models-demo\"],\"tools\":[{\"name\":\"microsoft_docs_search\",\"impact\":\"read\"}]}" } },
          { name = "agents-app-id", properties = { value = "11111111-2222-3333-4444-555555555555" } },
          { name = "model-meta-gpt-5-mini", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5-mini\",\"backend_id\":\"model-acct-gpt-5-mini\",\"deployment\":\"gpt-5-mini\",\"kill_switch\":\"ks-model-gpt-5-mini\",\"model\":\"gpt-5-mini\",\"version\":\"2026-03-17\",\"format\":\"OpenAI\",\"capacity_tpm\":250000}" } },
          { name = "model-meta-gpt-5-4-mini", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5.4-mini\",\"backend_id\":\"b4\",\"deployment\":\"gpt-5.4-mini\",\"kill_switch\":\"ks4\",\"model\":\"gpt-5.4-mini\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":20000}" } },
          { name = "model-meta-gpt-5-1", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5.1\",\"backend_id\":\"bj\",\"deployment\":\"gpt-5.1\",\"kill_switch\":\"ksj\",\"model\":\"gpt-5.1\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":150000,\"purpose\":\"judge\"}" } },
          { name = "model-limit-other-gpt-5-mini", properties = { value = "{\"project\":\"other\",\"model\":\"gpt-5-mini\",\"tokens_per_minute\":100000,\"tokens_per_day\":1000000}" } },
        ]
      }
    }
  }

  assert {
    condition     = azapi_resource.connection.body.properties.target == "https://apim.azure-api.net/models/models-demo"
    error_message = "Connection should target the project's model API."
  }
  assert {
    condition     = jsondecode(azapi_resource.connection.body.properties.metadata.models)[0].name == "gpt-5-mini"
    error_message = "Connection should list the allowed model."
  }
  assert {
    condition     = strcontains(azurerm_api_management_api_policy.models.xml_content, "name=\"model-tpm\" value=\"@(20000)\"")
    error_message = "Policy should carry the project's token limit."
  }
  assert {
    condition     = strcontains(azurerm_api_management_api_policy.models.xml_content, "name=\"model-backend\" value=\"model-acct-gpt-5-mini\"")
    error_message = "Policy should route to the backend from the registry."
  }
  assert {
    condition = alltrue([for id in ["model-api-caller", "model-api-route", "model-content-safety", "project-outbound"] :
    strcontains(azurerm_api_management_api_policy.models.xml_content, "fragment-id=\"${id}\"")])
    error_message = "Policy should include the shared fragments."
  }
  assert {
    condition     = !strcontains(regex("(?s)&quot;gpt-5-mini&quot;\\)\">.*?</when>", azurerm_api_management_api_policy.models.xml_content), "name=\"cs-")
    error_message = "models-demo sets no content_safety: gpt-5-mini's settings are left to the fragment's platform default."
  }
  assert {
    condition     = strcontains(regex("(?s)&quot;gpt-5.1&quot;\\)\">.*?</when>", azurerm_api_management_api_policy.models.xml_content), "name=\"cs-prompt-shields\" value=\"@(false)\"")
    error_message = "A judge model (registry purpose: judge) gets Prompt Shields off; nothing else changes."
  }
}

run "resolves_content_safety_per_model" {
  command = plan

  variables {
    project      = "cs-fixture" # tests/fixtures: project level self_harm: 3; model gpt-x adds violence: 2, hate: 1
    projects_dir = "tests/fixtures/projects"
  }

  override_data {
    target = data.azapi_resource_list.named_values
    values = {
      output = {
        value = [
          { name = "tool-meta-models-demo-ms-learn", properties = { value = "{\"project\":\"models-demo\",\"name\":\"ms-learn\",\"endpoint\":\"https://apim.azure-api.net/tools/models-demo/ms-learn/mcp\",\"foundry_projects\":[\"models-demo\"],\"tools\":[{\"name\":\"microsoft_docs_search\",\"impact\":\"read\"}]}" } },
          { name = "agents-app-id", properties = { value = "11111111-2222-3333-4444-555555555555" } },
          { name = "model-meta-gpt-5-mini", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5-mini\",\"backend_id\":\"b\",\"deployment\":\"gpt-5-mini\",\"kill_switch\":\"ks\",\"model\":\"gpt-5-mini\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":250000}" } },
          { name = "model-meta-gpt-5-4-mini", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5.4-mini\",\"backend_id\":\"b4\",\"deployment\":\"gpt-5.4-mini\",\"kill_switch\":\"ks4\",\"model\":\"gpt-5.4-mini\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":20000}" } },
          { name = "model-meta-gpt-5-1", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5.1\",\"backend_id\":\"bj\",\"deployment\":\"gpt-5.1\",\"kill_switch\":\"ksj\",\"model\":\"gpt-5.1\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":150000,\"purpose\":\"judge\"}" } },
          { name = "model-meta-gpt-x", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-x\",\"backend_id\":\"bx\",\"deployment\":\"gpt-x\",\"kill_switch\":\"ksx\",\"model\":\"gpt-x\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":250000}" } },
        ]
      }
    }
  }

  assert {
    condition     = length(regexall("name=\"cs-self-harm\" value=\"@\\(3\\)\"", azurerm_api_management_api_policy.models.xml_content)) == 2
    error_message = "The project-level self_harm: 3 should reach both models' branches."
  }
  assert {
    condition = (
      strcontains(regex("(?s)&quot;gpt-x&quot;\\)\">.*?</when>", azurerm_api_management_api_policy.models.xml_content), "<set-variable name=\"cs-violence\" value=\"@(2)\" />") &&
      strcontains(regex("(?s)&quot;gpt-x&quot;\\)\">.*?</when>", azurerm_api_management_api_policy.models.xml_content), "<set-variable name=\"cs-hate\" value=\"@(1)\" />")
    )
    error_message = "gpt-x's own settings (violence 2, hate 1) belong in gpt-x's branch."
  }
  assert {
    condition = (
      strcontains(regex("(?s)&quot;gpt-x&quot;\\)\">.*?</when>", azurerm_api_management_api_policy.models.xml_content), "<set-variable name=\"cs-check-answers\" value=\"@(true)\" />") &&
      !strcontains(regex("(?s)&quot;gpt-5-mini&quot;\\)\">.*?</when>", azurerm_api_management_api_policy.models.xml_content), "cs-check-answers")
    )
    error_message = "check_answers (opt-in) should be set for gpt-x only; gpt-5-mini keeps the default (off)."
  }
  assert {
    condition     = !strcontains(regex("(?s)&quot;gpt-5-mini&quot;\\)\">.*?</when>", azurerm_api_management_api_policy.models.xml_content), "cs-violence")
    error_message = "gpt-5-mini has no model-level settings: it gets only the project level."
  }
  assert {
    condition     = !strcontains(azurerm_api_management_api_policy.models.xml_content, "cs-sexual")
    error_message = "Settings neither the model nor the project passes are left to the fragment's platform default."
  }
  assert {
    condition     = endswith(azapi_resource.connection.parent_id, "/accounts/aif-sbx-agents-bbf0o/projects/shared-foundry")
    error_message = "The AI Gateway connection belongs in the Foundry project of foundry_project_endpoint (shared-foundry), not one named after the folder (cs-fixture)."
  }
  assert {
    condition     = strcontains(azurerm_api_management_api_policy.models.xml_content, "/accounts/aif-sbx-agents-bbf0o/projects/shared-foundry\" />") && azurerm_api_management_api.models.path == "models/cs-fixture"
    error_message = "The identity check uses the endpoint's Foundry project; the model API keeps the repo project's name."
  }
  assert {
    condition     = azurerm_api_management_named_value.status["gpt-x"].value == "evaluating" && azurerm_api_management_named_value.status["gpt-5-mini"].value == "available"
    error_message = "Each allowed model's project status is on the gateway (model-status-<project>-<model>): evaluating or available (default)."
  }
}

run "rejects_two_projects_naming_one_foundry_project" {
  command = plan

  variables {
    project      = "owner-b" # tests/fixtures/conflict: owner-a and owner-b both name Foundry project shared
    projects_dir = "tests/fixtures/conflict"
  }

  override_data {
    target = data.azapi_resource_list.named_values
    values = {
      output = {
        value = [
          { name = "tool-meta-models-demo-ms-learn", properties = { value = "{\"project\":\"models-demo\",\"name\":\"ms-learn\",\"endpoint\":\"https://apim.azure-api.net/tools/models-demo/ms-learn/mcp\",\"foundry_projects\":[\"models-demo\"],\"tools\":[{\"name\":\"microsoft_docs_search\",\"impact\":\"read\"}]}" } },
          { name = "agents-app-id", properties = { value = "11111111-2222-3333-4444-555555555555" } },
          { name = "model-meta-gpt-5-mini", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5-mini\",\"backend_id\":\"b\",\"deployment\":\"gpt-5-mini\",\"kill_switch\":\"ks\",\"model\":\"gpt-5-mini\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":250000}" } },
          { name = "model-meta-gpt-5-4-mini", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5.4-mini\",\"backend_id\":\"b4\",\"deployment\":\"gpt-5.4-mini\",\"kill_switch\":\"ks4\",\"model\":\"gpt-5.4-mini\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":20000}" } },
          { name = "model-meta-gpt-5-1", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5.1\",\"backend_id\":\"bj\",\"deployment\":\"gpt-5.1\",\"kill_switch\":\"ksj\",\"model\":\"gpt-5.1\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":150000,\"purpose\":\"judge\"}" } },
        ]
      }
    }
  }

  expect_failures = [terraform_data.validated]
}

run "rejects_when_shared_fragments_are_missing" {
  command = plan

  override_data {
    target = data.azapi_resource_list.policy_fragments
    values = { output = { value = [{ name = "project-outbound" }] } }
  }
  override_data {
    target = data.azapi_resource_list.named_values
    values = {
      output = {
        value = [
          { name = "tool-meta-models-demo-ms-learn", properties = { value = "{\"project\":\"models-demo\",\"name\":\"ms-learn\",\"endpoint\":\"https://apim.azure-api.net/tools/models-demo/ms-learn/mcp\",\"foundry_projects\":[\"models-demo\"],\"tools\":[{\"name\":\"microsoft_docs_search\",\"impact\":\"read\"}]}" } },
          { name = "agents-app-id", properties = { value = "11111111-2222-3333-4444-555555555555" } },
          { name = "model-meta-gpt-5-mini", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5-mini\",\"backend_id\":\"b\",\"deployment\":\"gpt-5-mini\",\"kill_switch\":\"ks\",\"model\":\"gpt-5-mini\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":250000}" } },
          { name = "model-meta-gpt-5-4-mini", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5.4-mini\",\"backend_id\":\"b4\",\"deployment\":\"gpt-5.4-mini\",\"kill_switch\":\"ks4\",\"model\":\"gpt-5.4-mini\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":20000}" } },
          { name = "model-meta-gpt-5-1", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5.1\",\"backend_id\":\"bj\",\"deployment\":\"gpt-5.1\",\"kill_switch\":\"ksj\",\"model\":\"gpt-5.1\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":150000,\"purpose\":\"judge\"}" } },
        ]
      }
    }
  }

  expect_failures = [terraform_data.validated]
}

run "rejects_a_model_not_registered" {
  command = plan

  override_data {
    target = data.azapi_resource_list.named_values
    values = { output = { value = [] } }
  }

  expect_failures = [terraform_data.validated, terraform_data.tools_validated] # an empty registry has no tools either
}

run "rejects_over_capacity" {
  command = plan

  override_data {
    target = data.azapi_resource_list.named_values
    values = {
      output = {
        value = [
          { name = "tool-meta-models-demo-ms-learn", properties = { value = "{\"project\":\"models-demo\",\"name\":\"ms-learn\",\"endpoint\":\"https://apim.azure-api.net/tools/models-demo/ms-learn/mcp\",\"foundry_projects\":[\"models-demo\"],\"tools\":[{\"name\":\"microsoft_docs_search\",\"impact\":\"read\"}]}" } },
          { name = "agents-app-id", properties = { value = "11111111-2222-3333-4444-555555555555" } },
          { name = "model-meta-gpt-5-mini", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5-mini\",\"backend_id\":\"b\",\"deployment\":\"gpt-5-mini\",\"kill_switch\":\"ks\",\"model\":\"gpt-5-mini\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":250000}" } },
          { name = "model-meta-gpt-5-4-mini", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5.4-mini\",\"backend_id\":\"b4\",\"deployment\":\"gpt-5.4-mini\",\"kill_switch\":\"ks4\",\"model\":\"gpt-5.4-mini\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":20000}" } },
          { name = "model-meta-gpt-5-1", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5.1\",\"backend_id\":\"bj\",\"deployment\":\"gpt-5.1\",\"kill_switch\":\"ksj\",\"model\":\"gpt-5.1\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":150000,\"purpose\":\"judge\"}" } },
          { name = "model-limit-other-gpt-5-mini", properties = { value = "{\"project\":\"other\",\"model\":\"gpt-5-mini\",\"tokens_per_minute\":240000,\"tokens_per_day\":1000000}" } },
        ]
      }
    }
  }

  expect_failures = [terraform_data.validated]
}


run "rejects_a_model_still_onboarded" {
  command = plan

  # gpt-5.4-mini is onboarded (being evaluated by the platform, approval 2 still to come): it can't be adopted yet.
  override_data {
    target = data.azapi_resource_list.named_values
    values = {
      output = {
        value = [
          { name = "tool-meta-models-demo-ms-learn", properties = { value = "{\"project\":\"models-demo\",\"name\":\"ms-learn\",\"endpoint\":\"https://apim.azure-api.net/tools/models-demo/ms-learn/mcp\",\"foundry_projects\":[\"models-demo\"],\"tools\":[{\"name\":\"microsoft_docs_search\",\"impact\":\"read\"}]}" } },
          { name = "agents-app-id", properties = { value = "11111111-2222-3333-4444-555555555555" } },
          { name = "model-meta-gpt-5-mini", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5-mini\",\"backend_id\":\"b\",\"deployment\":\"gpt-5-mini\",\"kill_switch\":\"ks\",\"model\":\"gpt-5-mini\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":250000}" } },
          { name = "model-meta-gpt-5-4-mini", properties = { value = "{\"lifecycle\":\"onboarded\",\"name\":\"gpt-5.4-mini\",\"backend_id\":\"b4\",\"deployment\":\"gpt-5.4-mini\",\"kill_switch\":\"ks4\",\"model\":\"gpt-5.4-mini\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":200000}" } },
          { name = "model-meta-gpt-5-1", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5.1\",\"backend_id\":\"bj\",\"deployment\":\"gpt-5.1\",\"kill_switch\":\"ksj\",\"model\":\"gpt-5.1\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":150000,\"purpose\":\"judge\"}" } },
        ]
      }
    }
  }

  expect_failures = [terraform_data.validated]
}

run "connects_a_tool_from_the_registry" {
  command = plan

  variables {
    project      = "tool-user" # project.yaml tools.use: [kb-owner/kb-search], a tool of a project in another repository
    projects_dir = "tests/fixtures/projects"
  }

  override_data {
    target = data.azapi_resource_list.named_values
    values = {
      output = {
        value = [
          { name = "model-meta-gpt-5-mini", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5-mini\",\"backend_id\":\"b\",\"deployment\":\"gpt-5-mini\",\"kill_switch\":\"ks\",\"model\":\"gpt-5-mini\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":250000}" } },
          { name = "model-meta-gpt-5-4-mini", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5.4-mini\",\"backend_id\":\"b4\",\"deployment\":\"gpt-5.4-mini\",\"kill_switch\":\"ks4\",\"model\":\"gpt-5.4-mini\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":20000}" } },
          { name = "model-meta-gpt-5-1", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5.1\",\"backend_id\":\"bj\",\"deployment\":\"gpt-5.1\",\"kill_switch\":\"ksj\",\"model\":\"gpt-5.1\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":150000,\"purpose\":\"judge\"}" } },
          { name = "tool-meta-kb-owner-kb-search", properties = { value = "{\"project\":\"kb-owner\",\"name\":\"kb-search\",\"endpoint\":\"https://apim.azure-api.net/tools/kb-owner/kb-search/mcp\",\"foundry_projects\":[\"kb-foundry\",\"tool-user\"],\"tools\":[{\"name\":\"kb_search\",\"impact\":\"read\"}]}" } },
          { name = "agents-app-id", properties = { value = "11111111-2222-3333-4444-555555555555" } },
        ]
      }
    }
  }

  assert {
    condition     = azapi_resource.tool_connection["kb-owner/kb-search"].name == "tool-user-kb-owner-kb-search" && azapi_resource.tool_connection["kb-owner/kb-search"].body.properties.target == "https://apim.azure-api.net/tools/kb-owner/kb-search/mcp"
    error_message = "A tool of another project gets a connection named <project>-<owner>-<tool>, to the endpoint in the registry."
  }
  assert {
    condition     = azapi_resource.tool_connection["kb-owner/kb-search"].body.properties.category == "RemoteTool" && azapi_resource.tool_connection["kb-owner/kb-search"].body.properties.authType == "AgenticIdentityToken" && azapi_resource.tool_connection["kb-owner/kb-search"].body.properties.audience == "api://11111111-2222-3333-4444-555555555555"
    error_message = "Agents reach the tool through a RemoteTool connection with their own agent identity, for the gateway's agent app."
  }
}

run "rejects_a_tool_not_shared_with_the_project" {
  command = plan

  variables {
    project      = "tool-user" # project.yaml tools.use: [kb-owner/kb-search], a tool of a project in another repository
    projects_dir = "tests/fixtures/projects"
  }

  override_data {
    target = data.azapi_resource_list.named_values
    values = {
      output = {
        value = [
          { name = "model-meta-gpt-5-mini", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5-mini\",\"backend_id\":\"b\",\"deployment\":\"gpt-5-mini\",\"kill_switch\":\"ks\",\"model\":\"gpt-5-mini\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":250000}" } },
          { name = "model-meta-gpt-5-4-mini", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5.4-mini\",\"backend_id\":\"b4\",\"deployment\":\"gpt-5.4-mini\",\"kill_switch\":\"ks4\",\"model\":\"gpt-5.4-mini\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":20000}" } },
          { name = "model-meta-gpt-5-1", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5.1\",\"backend_id\":\"bj\",\"deployment\":\"gpt-5.1\",\"kill_switch\":\"ksj\",\"model\":\"gpt-5.1\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":150000,\"purpose\":\"judge\"}" } },
          { name = "tool-meta-kb-owner-kb-search", properties = { value = "{\"project\":\"kb-owner\",\"name\":\"kb-search\",\"endpoint\":\"https://apim.azure-api.net/tools/kb-owner/kb-search/mcp\",\"foundry_projects\":[\"kb-foundry\"],\"tools\":[{\"name\":\"kb_search\",\"impact\":\"read\"}]}" } },
          { name = "agents-app-id", properties = { value = "11111111-2222-3333-4444-555555555555" } },
        ]
      }
    }
  }

  expect_failures = [terraform_data.tools_validated]
}

run "rejects_a_tool_not_published" {
  command = plan

  variables {
    project      = "tool-user" # project.yaml tools.use: [kb-owner/kb-search], a tool of a project in another repository
    projects_dir = "tests/fixtures/projects"
  }

  override_data {
    target = data.azapi_resource_list.named_values
    values = {
      output = {
        value = [
          { name = "model-meta-gpt-5-mini", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5-mini\",\"backend_id\":\"b\",\"deployment\":\"gpt-5-mini\",\"kill_switch\":\"ks\",\"model\":\"gpt-5-mini\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":250000}" } },
          { name = "model-meta-gpt-5-4-mini", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5.4-mini\",\"backend_id\":\"b4\",\"deployment\":\"gpt-5.4-mini\",\"kill_switch\":\"ks4\",\"model\":\"gpt-5.4-mini\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":20000}" } },
          { name = "model-meta-gpt-5-1", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5.1\",\"backend_id\":\"bj\",\"deployment\":\"gpt-5.1\",\"kill_switch\":\"ksj\",\"model\":\"gpt-5.1\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":150000,\"purpose\":\"judge\"}" } },
        ]
      }
    }
  }

  expect_failures = [terraform_data.tools_validated]
}

run "connects_its_own_tool" {
  command = plan

  override_data {
    target = data.azapi_resource_list.named_values
    values = {
      output = {
        value = [
          { name = "tool-meta-models-demo-ms-learn", properties = { value = "{\"project\":\"models-demo\",\"name\":\"ms-learn\",\"endpoint\":\"https://apim.azure-api.net/tools/models-demo/ms-learn/mcp\",\"foundry_projects\":[\"models-demo\"],\"tools\":[{\"name\":\"microsoft_docs_search\",\"impact\":\"read\"}]}" } },
          { name = "agents-app-id", properties = { value = "11111111-2222-3333-4444-555555555555" } },
          { name = "model-meta-gpt-5-mini", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5-mini\",\"backend_id\":\"b\",\"deployment\":\"gpt-5-mini\",\"kill_switch\":\"ks\",\"model\":\"gpt-5-mini\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":250000}" } },
          { name = "model-meta-gpt-5-4-mini", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5.4-mini\",\"backend_id\":\"b4\",\"deployment\":\"gpt-5.4-mini\",\"kill_switch\":\"ks4\",\"model\":\"gpt-5.4-mini\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":20000}" } },
          { name = "model-meta-gpt-5-1", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5.1\",\"backend_id\":\"bj\",\"deployment\":\"gpt-5.1\",\"kill_switch\":\"ksj\",\"model\":\"gpt-5.1\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":150000,\"purpose\":\"judge\"}" } },
        ]
      }
    }
  }

  assert {
    condition     = azapi_resource.tool_connection["models-demo/ms-learn"].name == "models-demo-ms-learn"
    error_message = "A project's own tool keeps the connection name <project>-<tool>."
  }
}

run "routes_a_classic_ml_model_as_a_tool" {
  command = plan

  variables {
    project      = "score-fixture" # tests/fixtures: gpt-5-mini (chat) and income-clf-v2 (api score, calls)
    projects_dir = "tests/fixtures/projects"
  }

  override_data {
    target = data.azapi_resource_list.named_values
    values = {
      output = {
        value = [
          { name = "agents-app-id", properties = { value = "11111111-2222-3333-4444-555555555555" } },
          { name = "model-meta-gpt-5-mini", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5-mini\",\"backend_id\":\"b\",\"deployment\":\"gpt-5-mini\",\"kill_switch\":\"ks\",\"model\":\"gpt-5-mini\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":250000}" } },
          { name = "model-meta-income-clf-v2", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"income-clf-v2\",\"api\":\"score\",\"backend_id\":\"connected-income-clf-v2\",\"deployment\":null,\"kill_switch\":\"ks-model-income-clf-v2\",\"model\":\"azureml:income-classifier:2\",\"version\":\"2\",\"format\":\"MLflow\",\"capacity_tpm\":1000,\"capacity_cpm\":1000}" } },
          { name = "model-limit-other-income-clf-v2", properties = { value = "{\"project\":\"other\",\"model\":\"income-clf-v2\",\"calls_per_minute\":900,\"calls_per_day\":1000}" } },
        ]
      }
    }
  }

  assert {
    condition     = strcontains(regex("(?s)&quot;income-clf-v2&quot;\\)\">.*?</when>", azurerm_api_management_api_policy.models.xml_content), "<set-variable name=\"model-cpm\" value=\"@(60)\" />")
    error_message = "A score model's branch sets its calls per minute (model-cpm)."
  }
  assert {
    condition     = strcontains(regex("(?s)&quot;income-clf-v2&quot;\\)\">.*?</when>", azurerm_api_management_api_policy.models.xml_content), "<quota-by-key calls=\"2000\" renewal-period=\"86400\" counter-key=\"score-fixture|income-clf-v2\" />")
    error_message = "A score model's daily calls are a fixed quota-by-key in the project's policy."
  }
  assert {
    condition     = strcontains(regex("(?s)&quot;income-clf-v2&quot;\\)\">.*?</when>", azurerm_api_management_api_policy.models.xml_content), "<set-variable name=\"model-api\" value=\"score\" />")
    error_message = "A score model's branch sets model-api score, so the gateway routes it to /score."
  }
  assert {
    condition     = [for m in jsondecode(azapi_resource.connection.body.properties.metadata.models) : m.name] == ["gpt-5-mini"]
    error_message = "A score model can't be an agent's model: the model connection lists only gpt-5-mini."
  }
  assert {
    condition     = azapi_resource.score_connection["score-models-score"].body.properties.category == "OpenAPI" && azapi_resource.score_connection["score-models-score"].body.properties.authType == "ProjectManagedIdentity"
    error_message = "Agents call a score model through an OpenAPI connection with the project's managed identity."
  }
  assert {
    condition     = azapi_resource.score_connection["score-models-score"].body.properties.target == "https://apim.azure-api.net/models/score-fixture"
    error_message = "The OpenAPI connection targets the project's model API."
  }
}

run "rejects_a_score_model_over_capacity" {
  command = plan

  variables {
    project      = "score-fixture"
    projects_dir = "tests/fixtures/projects"
  }

  override_data {
    target = data.azapi_resource_list.named_values
    values = {
      output = {
        value = [
          { name = "agents-app-id", properties = { value = "11111111-2222-3333-4444-555555555555" } },
          { name = "model-meta-gpt-5-mini", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5-mini\",\"backend_id\":\"b\",\"deployment\":\"gpt-5-mini\",\"kill_switch\":\"ks\",\"model\":\"gpt-5-mini\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":250000}" } },
          { name = "model-meta-income-clf-v2", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"income-clf-v2\",\"api\":\"score\",\"backend_id\":\"c\",\"kill_switch\":\"ks2\",\"model\":\"azureml:income-classifier:2\",\"version\":\"2\",\"format\":\"MLflow\",\"capacity_tpm\":1000,\"capacity_cpm\":1000}" } },
          { name = "model-limit-other-income-clf-v2", properties = { value = "{\"project\":\"other\",\"model\":\"income-clf-v2\",\"calls_per_minute\":980,\"calls_per_day\":1000}" } },
        ]
      }
    }
  }

  expect_failures = [terraform_data.validated]
}

run "connects_a_tool_with_the_project_identity_until_the_agent_app_exists" {
  command = plan

  variables {
    project      = "tool-user"
    projects_dir = "tests/fixtures/projects"
  }

  override_data {
    target = data.azapi_resource_list.named_values
    values = {
      output = {
        value = [
          { name = "model-meta-gpt-5-mini", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5-mini\",\"backend_id\":\"b\",\"deployment\":\"gpt-5-mini\",\"kill_switch\":\"ks\",\"model\":\"gpt-5-mini\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":250000}" } },
          { name = "model-meta-gpt-5-4-mini", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5.4-mini\",\"backend_id\":\"b4\",\"deployment\":\"gpt-5.4-mini\",\"kill_switch\":\"ks4\",\"model\":\"gpt-5.4-mini\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":20000}" } },
          { name = "model-meta-gpt-5-1", properties = { value = "{\"lifecycle\":\"validated\",\"name\":\"gpt-5.1\",\"backend_id\":\"bj\",\"deployment\":\"gpt-5.1\",\"kill_switch\":\"ksj\",\"model\":\"gpt-5.1\",\"version\":\"v\",\"format\":\"OpenAI\",\"capacity_tpm\":150000,\"purpose\":\"judge\"}" } },
          { name = "tool-meta-kb-owner-kb-search", properties = { value = "{\"project\":\"kb-owner\",\"name\":\"kb-search\",\"endpoint\":\"https://apim.azure-api.net/tools/kb-owner/kb-search/mcp\",\"foundry_projects\":[\"kb-foundry\",\"tool-user\"],\"tools\":[{\"name\":\"kb_search\",\"impact\":\"read\"}]}" } },
          { name = "agents-app-id", properties = { value = "not-configured" } },
        ]
      }
    }
  }

  assert {
    condition     = azapi_resource.tool_connection["kb-owner/kb-search"].body.properties.authType == "ProjectManagedIdentity" && azapi_resource.tool_connection["kb-owner/kb-search"].body.properties.audience == "https://cognitiveservices.azure.com"
    error_message = "Without an agent app (agents-app-id not-configured), a tool is connected with the project's identity, as before the agent app."
  }
}
