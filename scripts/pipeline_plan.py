"""What one pipeline must deploy, per environment, for its workflow's matrices.

  pipeline_plan.py <tools|onboarding|agents|skills> [--all] [--base <sha>]

Prints key=value lines for $GITHUB_OUTPUT: dev, uat, prd, each a JSON list for strategy.matrix.include, and any
(true when something is to be deployed). An entry is {"project": <p>} (onboarding, agents) or {"project": <p>,
"tool": <t>} (tools), and appears under an environment only if the platform offers it (repository variable
PLATFORM_ENVIRONMENTS, default dev) and the project's project.yaml environments, when set, doesn't leave it out.

What counts as changed since <base> (--all, or no usable base: everything):
  tools       projects/<p>/tools/<t>/**; everything when tool-deploy/ or scripts/tool_smoke.py changed
  onboarding  projects/<p>/project.yaml; everything when onboarding/ changed
  agents      projects/<p>/** outside tools/, skills/ and toolboxes/; everything when templates/ changed; also
              skills/ and toolboxes/ when a prompt agent of <p> lists a toolbox (its skill versions are fixed per
              agent version, so a skill release needs a new agent version)
  skills      projects/<p>/skills/** and projects/<p>/toolboxes/** (projects that have either); everything when
              scripts/skills_pipeline.py changed
"""
import glob
import json
import os
import subprocess
import sys

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENVIRONMENTS = ("dev", "uat", "prd")
# The stages the platform offers (repository variable PLATFORM_ENVIRONMENTS); a project's environments only restricts.
OFFERED = [e.strip() for e in os.environ.get("PLATFORM_ENVIRONMENTS", "dev").split(",") if e.strip()] or ["dev"]
SHARED = {"tools": ("tool-deploy/", "scripts/tool_smoke.py"), "onboarding": ("onboarding/",), "agents": ("templates/",),
          "skills": ("scripts/skills_pipeline.py",)}
OWN_PIPELINE = ("tools", "skills", "toolboxes")   # project folders released by their own pipelines, not agent-deploy


def projects():
    out = {}
    for f in sorted(glob.glob(os.path.join(ROOT, "projects", "*", "project.yaml"))):
        with open(f, encoding="utf-8") as fh:
            listed = (yaml.safe_load(fh) or {}).get("environments")
            out[os.path.basename(os.path.dirname(f))] = [e for e in OFFERED if e in listed] if listed else list(OFFERED)
    return out


def changed(base):
    if not base or set(base) == {"0"}:
        return None
    r = subprocess.run(["git", "diff", "--name-only", base, "HEAD"], capture_output=True, text=True, cwd=ROOT)
    return None if r.returncode else [x for x in r.stdout.splitlines() if x]


def pins_skills(project):
    """True when a prompt agent of the project lists a toolbox (Foundry fixes its skill versions per agent version)."""
    for f in glob.glob(f"projects/{project}/agents/*/agent.yaml", root_dir=ROOT):
        with open(os.path.join(ROOT, f), encoding="utf-8") as fh:
            a = yaml.safe_load(fh) or {}
        if a.get("toolboxes") and a.get("kind", "prompt") == "prompt":
            return True
    return False


def entries(kind, files, envs):
    everything = files is None or any(f.startswith(SHARED[kind]) for f in files)
    if kind == "tools":
        tools = sorted({(f.split("/")[1], f.split("/")[3]) for f in glob.glob("projects/*/tools/*/tool.yaml", root_dir=ROOT)})
        if not everything:
            touched = {(f.split("/")[1], f.split("/")[3]) for f in files
                       if f.startswith("projects/") and len(f.split("/")) > 4 and f.split("/")[2] == "tools"}
            tools = [t for t in tools if t in touched]
        return [{"project": p, "tool": t} for p, t in tools if p in envs]
    if kind == "onboarding":
        names = [p for p in envs if everything or f"projects/{p}/project.yaml" in files]
    elif kind == "skills":
        has = {p for p in envs if glob.glob(f"projects/{p}/skills/*/SKILL.md", root_dir=ROOT)
               or glob.glob(f"projects/{p}/toolboxes/*.yaml", root_dir=ROOT)}
        names = [p for p in envs if p in has and (everything or any(
            f.startswith((f"projects/{p}/skills/", f"projects/{p}/toolboxes/")) for f in files))]
    else:
        names = [p for p in envs if everything or any(
            f.startswith(f"projects/{p}/") and (f.split("/")[2] not in OWN_PIPELINE
                                                 or (f.split("/")[2] in ("skills", "toolboxes") and pins_skills(p)))
            for f in files)]
        # A project without agents (for example the platform evaluation project) has nothing to release.
        names = [p for p in names if glob.glob(f"projects/{p}/agents/*/agent.yaml", root_dir=ROOT)]
    return [{"project": p} for p in names]


def main(argv):
    kind = argv[0]
    base = argv[argv.index("--base") + 1] if "--base" in argv and argv.index("--base") + 1 < len(argv) else ""
    envs = projects()
    items = entries(kind, None if "--all" in argv else changed(base), envs)
    for e in ENVIRONMENTS:
        print(f"{e}={json.dumps([i for i in items if e in envs[i['project']]])}")
    print(f"any={str(bool(items)).lower()}")


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in ("tools", "onboarding", "agents", "skills"):
        sys.exit(__doc__)
    main(sys.argv[1:])
