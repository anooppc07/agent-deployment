## Validation against the registry in APIM (fails the plan before anything changes)

resource "terraform_data" "validated" {
  input = keys(local.models)

  lifecycle {
    precondition {
      condition     = contains(local.project_environments, var.environment)
      error_message = "projects/${var.project}/project.yaml environments (${join(", ", local.project_environments)}) doesn't list ${var.environment}."
    }
    precondition {
      condition     = length(setsubtract(local.needed_fragments, local.deployed_fragments)) == 0
      error_message = "Shared policy fragment(s) missing on the gateway: ${join(", ", setsubtract(local.needed_fragments, local.deployed_fragments))}. Run the ai-gateway repository's gateway-policy-deployment workflow for this environment first."
    }
    precondition {
      condition     = can(regex("^[a-z0-9][a-z0-9-]{1,62}$", local.foundry_project))
      error_message = "projects/${var.project}/project.yaml: foundry.project must be 2-63 lowercase letters, digits and hyphens."
    }
    precondition {
      condition     = length(local.other_connection_users) == 0
      error_message = "models.connection '${local.connection}' is also used by ${join(", ", local.other_connection_users)} in environment ${var.environment}: Foundry connection names are unique per agent account. Give this project its own, e.g. ${var.project}-models."
    }
    precondition {
      condition     = length(local.other_project_owners) == 0
      error_message = "Foundry project '${local.foundry_project}' is also named by ${join(", ", local.other_project_owners)}: each project has its own Foundry project."
    }
    precondition {
      condition     = alltrue(flatten([for scope, cs in local.content_safety_scopes : [for k in keys(cs) : contains(keys(local.content_safety_defaults), k)]]))
      error_message = "content_safety (project or model level) accepts only: ${join(", ", keys(local.content_safety_defaults))}."
    }
    precondition {
      condition = alltrue(flatten([
        for scope, cs in local.content_safety_scopes : [
          for k, v in cs : k == "prompt_shields" ? v == "true" : k == "check_answers" ? contains(["true", "false"], v) : (
            can(tonumber(v)) && floor(tonumber(v)) == tonumber(v) && tonumber(v) >= 0 && tonumber(v) <= lookup(local.content_safety_defaults, k, -1)
          ) if contains(keys(local.content_safety_defaults), k)
        ]
      ]))
      error_message = "content_safety (project or model level) can only be stricter than the platform: each category a whole number from 0 to 4 (default 4; lower blocks more), prompt_shields true; check_answers true or false (default false)."
    }
    precondition {
      condition     = length(local.allowed) > 0
      error_message = "projects/${var.project}/project.yaml lists no models (models.allowed)."
    }
    precondition {
      condition     = alltrue([for n in keys(local.allowed) : contains(keys(local.registry), n)])
      error_message = "Not registered on the gateway: ${join(", ", [for n in keys(local.allowed) : n if !contains(keys(local.registry), n)])}. Registered: ${join(", ", keys(local.registry))}."
    }
    precondition {
      condition     = alltrue([for n in keys(local.allowed) : try(local.registry[n].lifecycle, "") != "retired"])
      error_message = "Retired on the gateway, remove from models.allowed: ${join(", ", [for n in keys(local.allowed) : "${n} (replaced by ${try(local.registry[n].governance.lifecycle.retirement.replacement, "?")})" if try(local.registry[n].lifecycle, "") == "retired"])}."
    }
    precondition {
      # A project adopts only a model approved for use (approval 2: validated), or one still in use while it retires.
      # An onboarded model is still being evaluated by the platform and can't be added yet.
      condition     = alltrue([for n in keys(local.allowed) : !contains(keys(local.registry), n) || contains(["validated", "retiring", "retired"], try(local.registry[n].lifecycle, ""))])
      error_message = "Not approved for use yet (the platform's evaluation and approval 2 make a model validated): ${join(", ", [for n in keys(local.allowed) : "${n} (${try(local.registry[n].lifecycle, "no lifecycle")})" if contains(keys(local.registry), n) && !contains(["validated", "retiring", "retired"], try(local.registry[n].lifecycle, ""))])}."
    }
    precondition {
      condition     = alltrue([for n, st in local.model_status : contains(["available", "evaluating"], st)])
      error_message = "models.allowed[].status must be available (default) or evaluating."
    }
    precondition {
      condition     = alltrue([for n, st in local.model_status : st != "evaluating" || contains(local.score_models, n) || try(local.allowed[n].tokens_per_minute, 0) <= local.evaluating_tpm_cap])
      error_message = "A model with status evaluating gets at most ${local.evaluating_tpm_cap} tokens per minute: it's for the project's evaluation only."
    }
    precondition {
      condition     = alltrue([for n, m in local.allowed : contains(local.score_models, n) || (try(m.tokens_per_minute, 0) > 0 && try(m.tokens_per_day, 0) >= try(m.tokens_per_minute, 0))])
      error_message = "Each allowed chat or embedding model needs tokens_per_minute > 0 and tokens_per_day >= tokens_per_minute."
    }
    precondition {
      # A classic ML model (api score) has no tokens: its limits are calls.
      condition     = alltrue([for n in local.score_models : try(local.allowed[n].calls_per_minute, 0) > 0 && try(local.allowed[n].calls_per_day, 0) >= try(local.allowed[n].calls_per_minute, 0)])
      error_message = "Each allowed classic ML model (api score) needs calls_per_minute > 0 and calls_per_day >= calls_per_minute (no tokens): ${join(", ", local.score_models)}."
    }
    precondition {
      condition = alltrue([
        for n in local.score_models : local.calls_allocated_by_others[n] + try(local.allowed[n].calls_per_minute, 0) <= try(local.registry[n].capacity_cpm, 0)
      ])
      error_message = "Not enough capacity: ${join("; ", [for n in local.score_models : "${n} asks ${try(local.allowed[n].calls_per_minute, 0)} calls per minute, free ${try(local.registry[n].capacity_cpm, 0) - local.calls_allocated_by_others[n]}"])}."
    }
    precondition {
      condition = alltrue([
        for n, m in local.allowed : !contains(keys(local.registry), n) || contains(local.score_models, n) ||
        local.allocated_by_others[n] + try(m.tokens_per_minute, 0) <= try(local.registry[n].capacity_tpm, 0)
      ])
      error_message = "Not enough capacity: ${join("; ", [for n, m in local.allowed : "${n} asks ${try(m.tokens_per_minute, 0)} TPM, free ${try(local.registry[n].capacity_tpm, 0) - local.allocated_by_others[n]}" if contains(keys(local.registry), n) && !contains(local.score_models, n)])}."
    }
  }
}

## The use case's Foundry project, in the environment's agent account (no model deployments there: its agents reach
## models through the AI Gateway connection below). foundry.existing: true adopts a project made earlier.

resource "azapi_resource" "foundry_project" {
  for_each  = toset([local.foundry_project])
  type      = "Microsoft.CognitiveServices/accounts/projects@2025-06-01"
  name      = each.key
  parent_id = local.account_id
  location  = data.azapi_resource.agents_account.location
  identity {
    type = "SystemAssigned"
  }
  body = {
    properties = {
      displayName = local.project.display_name
      description = "Use case ${var.project}: agents that use platform models through the AI gateway"
    }
  }

  depends_on = [terraform_data.validated]
}

import {
  for_each = local.foundry_existing ? toset([local.foundry_project]) : toset([])
  to       = azapi_resource.foundry_project[each.key]
  id       = "${local.account_id}/projects/${each.key}"
}

## The project's model API: https://<apim>/models/<project>/deployments/<model>/chat/completions
## Only this project's Foundry identity may call it (token claim xms_mirid); limits per model in the policy.

resource "azurerm_api_management_api" "models" {
  name                  = "models-${var.project}"
  display_name          = "Models - ${var.project}"
  path                  = "models/${var.project}"
  protocols             = ["https"]
  revision              = "1"
  subscription_required = false
  api_management_name   = data.azurerm_api_management.this.name
  resource_group_name   = data.azurerm_api_management.this.resource_group_name

  # API reference in the Developer Portal: description (the project's models and limits) and the operation.
  import {
    content_format = "openapi+json"
    content_value  = jsonencode(local.openapi)
  }

  depends_on = [terraform_data.validated]
}

resource "azurerm_api_management_api_policy" "models" {
  api_name            = azurerm_api_management_api.models.name
  api_management_name = data.azurerm_api_management.this.name
  resource_group_name = data.azurerm_api_management.this.resource_group_name
  xml_content = templatefile("${path.module}/policies/project-models-api.xml.tftpl", {
    project       = var.project
    project_mirid = local.project_mirid
    models        = values(local.models)
  })
}

resource "azurerm_api_management_product_api" "models" {
  product_id          = local.env.gateway.models_product
  api_name            = azurerm_api_management_api.models.name
  api_management_name = data.azurerm_api_management.this.name
  resource_group_name = data.azurerm_api_management.this.resource_group_name
}

## The project's allocation per model, read by the other projects' capacity check

resource "azurerm_api_management_named_value" "limit" {
  for_each = local.models

  name                = "model-limit-${var.project}-${replace(each.key, ".", "-")}"
  display_name        = "model-limit-${var.project}-${replace(each.key, ".", "-")}"
  api_management_name = data.azurerm_api_management.this.name
  resource_group_name = data.azurerm_api_management.this.resource_group_name
  value = jsonencode({
    project           = var.project
    model             = each.key
    tokens_per_minute = each.value.tokens_per_minute
    tokens_per_day    = each.value.tokens_per_day
    calls_per_minute  = each.value.calls_per_minute
    calls_per_day     = each.value.calls_per_day
  })
  secret = false
  tags   = ["model-limit"]
}

## AI Gateway connection in the project: its agents use "<connection>/<model>"

# The project's status for each allowed model (P1): evaluating or available. The agent pipeline reads it before pinning an
# agent version on a model (pin lock); only this stack writes it, from project.yaml.
resource "azurerm_api_management_named_value" "status" {
  for_each = local.models

  name                = "model-status-${var.project}-${replace(each.key, ".", "-")}"
  display_name        = "model-status-${var.project}-${replace(each.key, ".", "-")}"
  api_management_name = data.azurerm_api_management.this.name
  resource_group_name = data.azurerm_api_management.this.resource_group_name
  value               = local.model_status[each.key]
  secret              = false
  tags                = ["model-status"]
}

resource "azapi_resource" "connection" {
  type                      = "Microsoft.CognitiveServices/accounts/projects/connections@2025-04-01-preview"
  name                      = local.connection
  parent_id                 = local.project_id
  schema_validation_enabled = false

  body = {
    properties = {
      category      = "ApiManagement"
      target        = "${data.azurerm_api_management.this.gateway_url}/models/${var.project}"
      authType      = "ProjectManagedIdentity"
      audience      = "https://cognitiveservices.azure.com"
      isSharedToAll = false
      credentials   = {}
      metadata = {
        deploymentInPath    = "true"
        inferenceAPIVersion = var.inference_api_version
        # Static model list (no discovery calls): only the models this project is allowed to use.
        # A classic ML model (api score) can't be an agent's model: agents call it as an OpenAPI tool (below).
        models = jsonencode([for m in values(local.models) : {
          name       = m.name
          properties = { model = { name = m.model, version = m.version, format = m.format } }
        } if m.api != "score"])
      }
    }
  }

  depends_on = [azurerm_api_management_api_policy.models, azapi_resource.foundry_project]
}

## Classic ML models as agent tools: an OpenAPI connection to the project's model API, with the project's managed
## identity (same identity and audience as the model connection, so the gateway's caller check is the same). An agent
## lists the model in agent.yaml tools (- model: <name>); the agent pipeline attaches the model's score operation as an
## OpenAPI tool through this connection.

resource "azapi_resource" "score_connection" {
  for_each                  = length(local.score_models) > 0 ? toset(["${local.connection}-score"]) : toset([])
  type                      = "Microsoft.CognitiveServices/accounts/projects/connections@2025-06-01"
  name                      = each.key
  parent_id                 = local.project_id
  schema_validation_enabled = false

  body = {
    properties = {
      category      = "OpenAPI"
      authType      = "ProjectManagedIdentity"
      target        = "${data.azurerm_api_management.this.gateway_url}/models/${var.project}"
      audience      = "https://cognitiveservices.azure.com"
      isSharedToAll = false
      metadata      = { type = "openapi" }
    }
  }

  depends_on = [azurerm_api_management_api_policy.models, azapi_resource.foundry_project]
}

# The chat operation now comes from the imported OpenAPI spec: forget the earlier separate operation resource
# without deleting it (the import keeps the same operation ID).
removed {
  from = azurerm_api_management_api_operation.chat
  lifecycle {
    destroy = false
  }
}
