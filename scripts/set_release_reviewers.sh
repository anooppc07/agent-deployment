#!/usr/bin/env bash
# Sets who approves agent and skill releases in an environment: the GitHub environment agent-<env>-release, in which
# agent-deploy's approve job runs (_agents.yml) after evaluation and before the gateway switches to new agent
# versions, and skills-release's approve job (_skills.yml) before candidate skill versions become the defaults. The
# environment holds no variables and no Azure sign-in; it exists only for its required reviewers.
# Run by a repository admin (gh auth login) when an environment is created or its approvers change. Replaces the
# reviewer list; run it before the first agent-deploy run in that environment, otherwise GitHub creates the
# environment without reviewers and releases go through unapproved.
#
#   scripts/set_release_reviewers.sh <env> <github user or org/team> ...
#   scripts/set_release_reviewers.sh dev alice my-org/agent-approvers
#
# Up to 6 reviewers (GitHub's limit); any one of them approves. The person who started the run may approve it.
set -euo pipefail
env_name=${1:?usage: set_release_reviewers.sh <env> <user or org/team> ...}; shift
[ $# -ge 1 ] || { echo "name at least one reviewer" >&2; exit 1; }
reviewers=()
for r in "$@"; do
  if [[ $r == */* ]]; then   # org/team
    id=$(gh api "orgs/${r%%/*}/teams/${r#*/}" --jq .id); reviewers+=("{\"type\":\"Team\",\"id\":$id}")
  else
    id=$(gh api "users/$r" --jq .id); reviewers+=("{\"type\":\"User\",\"id\":$id}")
  fi
done
body="{\"reviewers\":[$(IFS=,; echo "${reviewers[*]}")],\"prevent_self_review\":false}"
echo "$body" | gh api -X PUT "repos/{owner}/{repo}/environments/agent-$env_name-release" --input - --silent
echo "agent-$env_name-release: required reviewers $*"
