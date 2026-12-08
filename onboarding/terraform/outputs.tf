output "foundry_project_endpoint" {
  description = "The use case's Foundry project: where the agent pipeline deploys its agents."
  value       = local.project_endpoint
}

output "connection" {
  description = "Agents in this project use \"<connection>/<model>\"."
  value       = local.connection
}

output "models" {
  description = "Models this project can use, with its limits."
  value = { for n, m in local.models : n => {
    use_as = m.api == "score" ? "agent tool (agent.yaml tools: - model: ${n})" : "${local.connection}/${n}"
    limits = m.api == "score" ? "${m.calls_per_minute} calls/min, ${m.calls_per_day} calls/day" : "${m.tokens_per_minute} TPM, ${m.tokens_per_day} tokens/day"
  } }
}

output "endpoint" {
  description = "The project's model API on the gateway (called by Foundry with the project's identity)."
  value       = "${data.azurerm_api_management.this.gateway_url}/models/${var.project}"
}

output "tools" {
  description = "Tools this project's agents may use (project.yaml tools.use), with their Foundry connection and gateway endpoint."
  value       = { for k, c in local.tool_connections : k => { connection = c.name, endpoint = c.url } }
}

output "tool_access" {
  description = "How agents' tool calls are authorized in this environment."
  value       = length(local.tools_use) == 0 ? "no tools" : local.agents_app_id != "" ? "each agent's identity, role on the gateway's agent app" : "the project's identity: no agent app in this environment yet (ai-gateway scripts/setup_agents_app.py, GitHub variable AGENTS_APP_ID, gateway-policy-deployment)"
}
