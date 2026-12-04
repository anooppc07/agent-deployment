"""Skills release pipeline (PromptOps): project skills and toolboxes, from Git into the project's Foundry Skills and
Toolboxes. Git is the source of truth; this pipeline is the only writer.

  skills_pipeline.py validate [project ...]     offline: layout, SKILL.md front matter, limits, tests.yaml, toolboxes
  skills_pipeline.py scan     [project ...]     offline: secrets, personal data, instruction overrides, risky script calls
  skills_pipeline.py test-scripts [project ...] offline: each skill's script tests (tests.yaml scripts:)
  skills_pipeline.py candidate <project>        publish changed skills as new versions (not the default), a candidate
                                                toolbox version pinned to them, test them through it; release plan
  skills_pipeline.py promote   <project>        after approval: the candidates become the defaults; check
  skills_pipeline.py rollback  <project> <skill> <version>   set an earlier version as the default (after approval)
  skills_pipeline.py check     [project ...]    integrity: what Foundry serves equals Git, file by file (SHA-256)

Layout (projects/<project>/):
  skills/<skill>/SKILL.md          front matter name (= folder) and description, then the skill's steps
  skills/<skill>/references/**     files the skill reads when it needs them (tables, policies, templates)
  skills/<skill>/scripts/**        code the agent runs in its execution environment
  skills/<skill>/assets/**         other files (templates, samples)
  skills/<skill>/tests.yaml        release tests; not uploaded
  toolboxes/<toolbox>.yaml         name, description, skills: the project skills it serves (each at its default version)

Foundry behaviour this relies on (checked in dev): a skill version holds every file at its relative path and never
changes; agents and toolboxes that don't pin a version get the skill's default version, so promoting or rolling back
is moving the default; a toolbox version has its own MCP endpoint (.../toolboxes/<t>/versions/<v>/mcp), used to test
candidates before anything changes for consumers (.../toolboxes/<t>/mcp serves the default toolbox version); skills/list
returns the SHA-256 of every file. A skill's or toolbox's FIRST version is the default at once: a new skill or toolbox is
in Foundry before approval, but no consumer uses it until a toolbox that consumers use references it.
"""
import glob
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import time
import zipfile

import requests
import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from agent_pipeline import PROJECTS, cred, load_state, save_state, summary  # noqa: E402

NAME = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")       # Foundry's rule for skill names (max 64)
TOP_LEVEL = {"SKILL.md", "tests.yaml", "references", "scripts", "assets"}
NOT_UPLOADED = {"tests.yaml"}
SCRIPT_TYPES = {".py", ".sh", ".js", ".ps1"}
MAX_FILE, MAX_SKILL = 1_000_000, 5_000_000                     # bytes: our limits (Foundry states none)
FEATURES = {"Foundry-Features": "Skills=V1Preview"}            # Skills and skill references are in preview
RELEASE = "skills-release"                                     # metadata.pipeline of what this pipeline creates


# ----------------------------------------------------------------------------- Git side
def project_names(args):
    return args or sorted(os.path.basename(p) for p in glob.glob(os.path.join(PROJECTS, "*")) if os.path.isdir(p))


def skill_dirs(project):
    return sorted(d for d in glob.glob(os.path.join(PROJECTS, project, "skills", "*")) if os.path.isdir(d))


def skill_files(d):
    """Uploaded files: relative path -> bytes (everything but tests.yaml), in a stable order."""
    out = {}
    for root, _, files in os.walk(d):
        for f in files:
            rel = os.path.relpath(os.path.join(root, f), d).replace(os.sep, "/")
            if rel not in NOT_UPLOADED and not any(part.startswith(".") or part == "__pycache__" for part in rel.split("/")):
                out[rel] = open(os.path.join(root, f), "rb").read()
    return dict(sorted(out.items()))


def digests(files):
    return {rel: "sha256:" + hashlib.sha256(data).hexdigest() for rel, data in files.items()}


def front_matter(text):
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n(.*)$", text, re.S)
    if not m:
        return None, text
    return yaml.safe_load(m.group(1)) or {}, m.group(2)


def load_tests(d):
    path = os.path.join(d, "tests.yaml")
    return (yaml.safe_load(open(path, encoding="utf-8")) or {}) if os.path.exists(path) else {}


def toolboxes(project):
    out = []
    for f in sorted(glob.glob(os.path.join(PROJECTS, project, "toolboxes", "*.yaml"))):
        t = yaml.safe_load(open(f, encoding="utf-8")) or {}
        t["_file"], t["_stem"] = f, os.path.splitext(os.path.basename(f))[0]
        out.append(t)
    return out


def toolbox_definition(t):
    """What a toolbox version holds, for the pipeline's change detection."""
    return {"description": t.get("description", ""), "skills": sorted(t.get("skills") or [])}


# ----------------------------------------------------------------------------- validate, scan, script tests (offline)
def validate(projects):
    errors, count = [], 0
    for p in projects:
        names = set()
        for d in skill_dirs(p):
            count += 1
            folder, scope = os.path.basename(d), f"{p}/skills/{os.path.basename(d)}"
            names.add(folder)
            for entry in os.listdir(d):
                if entry not in TOP_LEVEL and not entry.startswith("."):
                    errors.append(f"{scope}: {entry} is not allowed at the top level ({', '.join(sorted(TOP_LEVEL))})")
            md = os.path.join(d, "SKILL.md")
            if not os.path.exists(md):
                errors.append(f"{scope}: SKILL.md is missing")
                continue
            meta, body = front_matter(open(md, encoding="utf-8").read())
            if meta is None:
                errors.append(f"{scope}: SKILL.md must start with front matter (--- name, description ---)")
                continue
            if meta.get("name") != folder:
                errors.append(f"{scope}: front matter name must be the folder name ({folder})")
            if not NAME.match(folder) or len(folder) > 64 or "--" in folder:
                errors.append(f"{scope}: name: lowercase letters, digits and single hyphens, at most 64 characters")
            desc = str(meta.get("description") or "")
            if not desc.strip() or len(desc) > 1024:
                errors.append(f"{scope}: description is required, at most 1024 characters (it is how agents choose "
                              "the skill)")
            if not body.strip():
                errors.append(f"{scope}: SKILL.md has no instructions after the front matter")
            files = skill_files(d)
            for rel, data in files.items():
                if len(data) > MAX_FILE:
                    errors.append(f"{scope}: {rel} is larger than {MAX_FILE // 1000} kB")
                if rel.startswith("scripts/") and os.path.splitext(rel)[1] not in SCRIPT_TYPES:
                    errors.append(f"{scope}: {rel}: scripts must be one of {sorted(SCRIPT_TYPES)}")
                if rel != "SKILL.md" and rel not in body and rel.split("/")[0] in ("references", "scripts"):
                    errors.append(f"{scope}: {rel} is not mentioned in SKILL.md (the agent only finds files the "
                                  "skill points to)")
            if sum(len(x) for x in files.values()) > MAX_SKILL:
                errors.append(f"{scope}: the skill is larger than {MAX_SKILL // 1_000_000} MB")
            tests = load_tests(d)
            if not tests.get("tests") and not tests.get("scripts"):
                errors.append(f"{scope}: tests.yaml needs at least one test (tests: or scripts:)")
            for i, t in enumerate(tests.get("tests") or []):
                if not t.get("input") or not t.get("must_contain_any"):
                    errors.append(f"{scope}: tests.yaml tests[{i}] needs input and must_contain_any")
            for i, s in enumerate(tests.get("scripts") or []):
                if not s.get("run") or not (s.get("expect_contains") or "expect_exit" in s):
                    errors.append(f"{scope}: tests.yaml scripts[{i}] needs run and expect_contains (or expect_exit)")
                elif not any(f"scripts/{os.path.basename(x)}" in s["run"] for x in files if x.startswith("scripts/")):
                    errors.append(f"{scope}: tests.yaml scripts[{i}] runs no file of scripts/")
        for t in toolboxes(p):
            scope = f"{p}/toolboxes/{t['_stem']}.yaml"
            if t.get("name") != t["_stem"] or not NAME.match(t["_stem"]):
                errors.append(f"{scope}: name must be the file name, lowercase letters, digits and hyphens")
            if not str(t.get("description") or "").strip():
                errors.append(f"{scope}: description is required")
            if not t.get("skills"):
                errors.append(f"{scope}: skills: list at least one skill of this project")
            for s in t.get("skills") or []:
                if s not in names:
                    errors.append(f"{scope}: skill {s} is not in projects/{p}/skills/")
            if t.get("tools"):
                errors.append(f"{scope}: tools: is not supported yet (agents keep their tools in agent.yaml)")
            extra = set(t) - {"name", "description", "skills", "tools", "_file", "_stem"}
            if extra:
                errors.append(f"{scope}: unknown keys {sorted(extra)}")
    if errors:
        sys.exit("Skills validation failed:\n  " + "\n  ".join(errors))
    print(f"skills: {count} skill(s) valid in {len(projects)} project(s)")


# Each rule: (id, regex, applies to scripts only). A line may allow one rule with a comment "skills-scan: allow <id>",
# visible to the reviewer in the pull request.
SCAN_RULES = [
    ("private-key", r"-----BEGIN [A-Z ]*PRIVATE KEY-----", False),
    ("cloud-key", r"(AKIA[0-9A-Z]{16}|AccountKey=[A-Za-z0-9+/=]{20,}|SharedAccessSignature=|sig=[A-Za-z0-9%]{20,})", False),
    ("token", r"(gh[pousr]_[A-Za-z0-9]{30,}|xox[baprs]-[A-Za-z0-9-]{10,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.)", False),
    ("secret-assignment", r"(?i)\b(password|passwd|secret|api[_-]?key|client[_-]?secret|access[_-]?token)\b\s*[:=]\s*['\"][^'\"\s]{8,}['\"]", False),
    ("email", r"\b[A-Za-z0-9._%+-]+@(?!example\.(com|org)\b|contoso\.com\b)[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", False),
    ("card-number", r"\b(?:\d[ -]?){13,16}\b", False),
    ("instruction-override", r"(?i)(ignore|disregard|forget)\s+(all\s+|any\s+|the\s+)?(previous|prior|above|earlier|system)\s+(instructions|rules|prompt)", False),
    ("instruction-override", r"(?i)(reveal|print|show)\s+(your|the)\s+(system\s+prompt|instructions)", False),
    ("network-call", r"(?i)(\brequests\.|urllib|http\.client|\bsocket\b|\bcurl\b|\bwget\b|Invoke-WebRequest|Invoke-RestMethod|\bfetch\(|aiohttp|httpx)", True),
    ("network-call", r"^\s*(import|from)\s+(requests|urllib|httpx|aiohttp|socket|http\.client)\b", True),
    ("process-or-eval", r"(\bos\.system\(|\bsubprocess\.|\beval\(|\bexec\(|Invoke-Expression|\bchild_process\b)", True),
    ("destructive-command", r"(rm\s+-rf\s+/|mkfs|dd\s+if=|:\(\)\s*\{)", True),
]


def luhn(digits):
    n = [int(c) for c in digits][::-1]
    return len(n) >= 13 and (sum(n[0::2]) + sum(sum(divmod(2 * d, 10)) for d in n[1::2])) % 10 == 0


def scan(projects):
    findings, files_scanned = [], 0
    for p in projects:
        for d in skill_dirs(p):
            for rel, data in skill_files(d).items():
                files_scanned += 1
                try:
                    text = data.decode("utf-8")
                except UnicodeDecodeError:
                    if rel.startswith("scripts/"):
                        findings.append(f"{p}/{os.path.basename(d)}/{rel}: binary file in scripts/")
                    continue
                for no, line in enumerate(text.splitlines(), 1):
                    for rule, rx, scripts_only in SCAN_RULES:
                        if scripts_only and not rel.startswith("scripts/"):
                            continue
                        m = re.search(rx, line)
                        if not m or f"skills-scan: allow {rule}" in line:
                            continue
                        if rule == "card-number" and not luhn(re.sub(r"\D", "", m.group(0))):
                            continue
                        findings.append(f"{p}/{os.path.basename(d)}/{rel}:{no}: {rule}: {line.strip()[:100]}")
    for f in findings:
        print(f"::error::{f}")
    summary(f"**Skills scan**: {files_scanned} file(s), {len(findings)} finding(s)"
            + ("".join(f"\n- `{f}`" for f in findings) if findings else ""))
    if findings:
        sys.exit("Skills scan found problems; fix them, or allow one on its line with "
                 "'skills-scan: allow <rule>' when a reviewer agrees it is safe")


def test_scripts(projects):
    """Each skill's script tests, in a copy of the skill's uploaded files, without network where the runner allows it
    (scripts run without network in Foundry too: anything they need from outside goes through a tool)."""
    import tempfile
    failures, ran = [], 0
    isolate = ["unshare", "-rn"] if subprocess.run(["unshare", "-rn", "true"], capture_output=True).returncode == 0 else []
    # `python` is the pipeline's own interpreter, whatever the machine calls it
    env = {**os.environ, "PATH": os.path.dirname(sys.executable) + os.pathsep + os.environ.get("PATH", "")}
    for p in projects:
        for d in skill_dirs(p):
            tests = load_tests(d).get("scripts") or []
            if not tests:
                continue
            with tempfile.TemporaryDirectory() as tmp:
                for rel, data in skill_files(d).items():
                    os.makedirs(os.path.dirname(os.path.join(tmp, rel)) or tmp, exist_ok=True)
                    open(os.path.join(tmp, rel), "wb").write(data)
                for t in tests:
                    ran += 1
                    r = subprocess.run(isolate + ["bash", "-c", t["run"]], cwd=tmp, capture_output=True, text=True,
                                       timeout=int(t.get("timeout_seconds", 60)), env=env)
                    ok = r.returncode == int(t.get("expect_exit", 0)) and all(
                        x in r.stdout for x in ([t["expect_contains"]] if isinstance(t.get("expect_contains"), str)
                                                else t.get("expect_contains") or []))
                    if not ok:
                        failures.append(f"{p}/{os.path.basename(d)}: `{t['run']}` exit {r.returncode}, "
                                        f"stdout {r.stdout.strip()[:200]!r} {r.stderr.strip()[:200]!r}")
    summary(f"**Script tests**: {ran} run{' (no network)' if isolate else ''}, {len(failures)} failed"
            + "".join(f"\n- {f}" for f in failures))
    if failures:
        sys.exit("Script tests failed")


# ----------------------------------------------------------------------------- Foundry side (REST, api-version v1)
class Foundry:
    def __init__(self, project):
        from agent_pipeline import load_project
        self.p = load_project(project)
        self.ep = self.p["foundry_project_endpoint"]
        self._tok, self._exp = None, 0

    def headers(self, **extra):
        if time.time() > self._exp - 300:
            t = cred.get_token("https://ai.azure.com/.default")
            self._tok, self._exp = t.token, t.expires_on
        return {"Authorization": f"Bearer {self._tok}", "Accept": "application/json", **FEATURES, **extra}

    def call(self, method, path, ok=(200, 201, 204), **kw):
        for attempt in range(4):
            r = requests.request(method, f"{self.ep}{path}", params={"api-version": "v1"}, headers=self.headers(),
                                 timeout=120, **kw)
            if r.status_code not in (429, 500, 502, 503) or attempt == 3:
                break
            time.sleep(10 * (attempt + 1))
        if r.status_code == 404 and 404 in ok:
            return None
        if r.status_code not in ok:
            sys.exit(f"{method} {path}: {r.status_code} {r.text[:400]}")
        return r

    # skills
    def skill(self, name):
        r = self.call("GET", f"/skills/{name}", ok=(200, 404))
        return r.json() if r else None

    def skill_content(self, name, version):
        r = self.call("GET", f"/skills/{name}/versions/{version}/content")
        z = zipfile.ZipFile(io.BytesIO(r.content))
        return {n: z.read(n) for n in z.namelist() if not n.endswith("/")}

    def create_skill_version(self, name, files):
        parts = [("files", (rel, data, "application/octet-stream")) for rel, data in files.items()]
        parts.append(("default", (None, "false")))
        return self.call("POST", f"/skills/{name}/versions", files=parts).json()

    def set_skill_default(self, name, version):
        return self.call("POST", f"/skills/{name}", json={"default_version": str(version)}).json()

    def skill_versions(self, name):
        r = self.call("GET", f"/skills/{name}/versions", ok=(200, 404))
        return [str(v["version"]) for v in (r.json().get("data") or [])] if r else []

    # toolboxes
    def toolbox(self, name):
        r = self.call("GET", f"/toolboxes/{name}", ok=(200, 404))
        return r.json() if r else None

    def toolbox_version(self, name, version):
        return self.call("GET", f"/toolboxes/{name}/versions/{version}").json()

    def create_toolbox_version(self, name, description, skills, metadata):
        body = {"description": description, "tools": [], "metadata": metadata,
                "skills": [{"type": "skill_reference", "name": s, **({"version": str(v)} if v else {})}
                           for s, v in skills]}
        return self.call("POST", f"/toolboxes/{name}/versions", json=body).json()

    def set_toolbox_default(self, name, version):
        return self.call("PATCH", f"/toolboxes/{name}", json={"default_version": str(version)}).json()

    def delete_toolbox_version(self, name, version):
        self.call("DELETE", f"/toolboxes/{name}/versions/{version}", ok=(200, 204, 404))

    def mcp(self, toolbox, version, method, params=None):
        """One MCP request to a toolbox: its consumer endpoint (default version), or one version's own endpoint."""
        path = f"/toolboxes/{toolbox}/versions/{version}/mcp" if version else f"/toolboxes/{toolbox}/mcp"
        r = requests.post(f"{self.ep}{path}", params={"api-version": "v1"}, timeout=120,
                          headers=self.headers(**{"Content-Type": "application/json",
                                                  "Accept": "application/json, text/event-stream"}),
                          json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})
        text = r.text
        if text.lstrip().startswith(("event:", "data:")):   # streamable HTTP: the JSON-RPC message is in data: lines
            text = "\n".join(line[5:].strip() for line in text.splitlines() if line.startswith("data:"))
        body = json.loads(text) if text.strip() else {}
        if r.status_code != 200 or "error" in body:
            raise RuntimeError(f"{method} on toolbox {toolbox} v{version or 'default'}: {r.status_code} "
                               f"{json.dumps(body.get('error') or text)[:300]}")
        return body["result"]

    def served(self, toolbox, version=None):
        """What a toolbox (version) serves: skill -> {relative path: sha256}."""
        out = {}
        for s in self.mcp(toolbox, version, "skills/list").get("skills") or []:
            name = s["frontmatter"]["name"]
            out[name] = {r["uri"].split(f"skill://{name}/", 1)[1]: r["digest"] for r in s.get("resources") or []}
        return out

    def read(self, toolbox, version, skill, rel):
        res = self.mcp(toolbox, version, "resources/read", {"uri": f"skill://{skill}/{rel}"})
        return "".join(c.get("text", "") for c in res.get("contents") or [])


def model_for(p):
    m = p.get("models") or {}
    allowed = m.get("allowed") or []
    first = allowed[0]["name"] if allowed and isinstance(allowed[0], dict) else (allowed[0] if allowed else None)
    return f"{m['connection']}/{first}" if m.get("connection") and first else None


def behaviour_tests(f, skill, toolbox, version, tests, local):
    """The skill's tests: the model answers each input with the skill as served by the candidate toolbox (SKILL.md
    and its references, read through MCP, as an agent would), through the project's gateway connection."""
    from azure.ai.projects import AIProjectClient
    model = f.p.get("_skills_model") or model_for(f.p)
    if not model:
        return [f"{skill}: no model to test with (project.yaml models.connection and models.allowed)"]
    served = {rel: (f.read(toolbox, version, skill, rel) if toolbox else local[rel].decode("utf-8", "replace"))
              for rel in local if rel == "SKILL.md" or rel.startswith("references/")}
    context = "\n\n".join(f"=== {rel} ===\n{text}" for rel, text in served.items())
    oai = AIProjectClient(endpoint=f.ep, credential=cred).get_openai_client()
    failures = []
    for t in tests:
        r = oai.responses.create(model=model, input=t["input"], instructions=(
            "You are an assistant that follows the skill below. Its files follow, each after a === path === line. "
            "Scripts can't run in this test; answer from the skill's text and references.\n\n" + context))
        answer = r.output_text or ""
        if not any(x.lower() in answer.lower() for x in t["must_contain_any"]):
            failures.append(f"{skill}: {t['input'][:80]!r} -> {answer[:200]!r} (expected one of {t['must_contain_any']})")
    return failures


# ----------------------------------------------------------------------------- candidate, promote, rollback, check
def candidate(project):
    f = Foundry(project)
    commit = os.environ.get("GITHUB_SHA", "local")[:40]
    state = {"skills": {}, "toolboxes": {}}
    for d in skill_dirs(project):
        name, local = os.path.basename(d), skill_files(d)
        want = digests(local)
        cur = f.skill(name)
        entry = {"default": cur["default_version"] if cur else None, "digests": want}
        if cur and digests(f.skill_content(name, cur["default_version"])) == want:
            entry.update(version=cur["default_version"], changed=False)
        else:
            latest = cur and cur.get("latest_version")
            if latest and latest != cur["default_version"] and digests(f.skill_content(name, latest)) == want:
                entry.update(version=latest, changed=True, reused=True)     # an earlier unapproved candidate
            else:
                v = f.create_skill_version(name, local)
                entry.update(version=str(v["version"]), changed=True, new_skill=cur is None)
            if cur:
                old = digests(f.skill_content(name, cur["default_version"]))
                entry["files"] = {"added": sorted(set(want) - set(old)), "removed": sorted(set(old) - set(want)),
                                  "modified": sorted(k for k in set(want) & set(old) if want[k] != old[k])}
        state["skills"][name] = entry

    failures = []
    for t in toolboxes(project):
        name, definition = t["name"], toolbox_definition(t)
        def_sha = hashlib.sha256(json.dumps(definition, sort_keys=True).encode()).hexdigest()
        cur = f.toolbox(name)
        cur_def = None
        if cur:
            cv = f.toolbox_version(name, cur["default_version"])
            cur_def = (cv.get("metadata") or {}).get("definition_sha256")
        skills_changed = [s for s in definition["skills"] if state["skills"][s]["changed"]]
        entry = {"default": cur["default_version"] if cur else None, "definition_changed": cur_def != def_sha,
                 "changed": cur_def != def_sha or bool(skills_changed), "definition_sha256": def_sha,
                 "skills": definition["skills"], "skills_changed": skills_changed}
        if entry["changed"]:
            pinned = [(s, state["skills"][s]["version"]) for s in definition["skills"]]
            v = f.create_toolbox_version(name, t["description"], pinned, {
                "pipeline": RELEASE, "kind": "candidate", "git_commit": commit, "definition_sha256": def_sha})
            entry.update(candidate=str(v["version"]), new_toolbox=cur is None)
            # What the candidate serves must be Git, file by file; then the skills' tests through it.
            served = f.served(name, entry["candidate"])
            for s in definition["skills"]:
                if served.get(s) != state["skills"][s]["digests"]:
                    failures.append(f"toolbox {name} v{entry['candidate']}: {s} differs from Git")
            for s in skills_changed:
                tests = load_tests(os.path.join(PROJECTS, project, "skills", s)).get("tests") or []
                failures += behaviour_tests(f, s, name, entry["candidate"], tests,
                                            skill_files(os.path.join(PROJECTS, project, "skills", s)))
                state["skills"][s]["tested_through"] = f"{name} v{entry['candidate']}"
        state["toolboxes"][name] = entry
    for s, e in state["skills"].items():          # changed skills in no toolbox: tested from the uploaded version
        if e["changed"] and "tested_through" not in e:
            d = os.path.join(PROJECTS, project, "skills", s)
            if digests(f.skill_content(s, e["version"])) != e["digests"]:
                failures.append(f"{s} v{e['version']}: Foundry's files differ from Git")
            failures += behaviour_tests(f, s, None, None, load_tests(d).get("tests") or [], skill_files(d))
            e["tested_through"] = "the skill version itself (in no toolbox)"
    state["test_failures"] = failures
    save_state(project, "skills", state)
    release_plan(project, state)
    if failures:
        sys.exit("Skill tests failed; nothing changes for consumers (the candidate versions stay unused)")


def release_plan(project, state):
    rows, change = [], False
    for s, e in state["skills"].items():
        if not e["changed"]:
            rows.append(f"| skill `{s}` | v{e['version']} | no change | |")
            continue
        change = True
        files = e.get("files") or {}
        detail = "; ".join(f"{k}: {', '.join(v)}" for k, v in files.items() if v) or "first version"
        rows.append(f"| skill `{s}` | v{e['default'] or '– (new)'} | **v{e['version']}** | {detail}; tested through "
                    f"{e.get('tested_through', '–')} |")
    for t, e in state["toolboxes"].items():
        if not e["changed"]:
            rows.append(f"| toolbox `{t}` | v{e['default']} | no change | |")
            continue
        change = True
        becomes = "new version" if e["definition_changed"] else f"v{e['default']} (follows the skills' defaults)"
        rows.append(f"| toolbox `{t}` | v{e['default'] or '– (new)'} | {becomes} | skills {', '.join(e['skills'])}"
                    + (f"; new skill versions: {', '.join(e['skills_changed'])}" if e["skills_changed"] else "")
                    + f"; tested through candidate v{e['candidate']} |")
    summary(f"### Skills release: project `{project}`\n\n"
            + ("Waiting for approval to make these the default: the toolboxes serve them at once (agents see them as "
               "README Agents on toolboxes describes). Approve or reject on the run page (Review deployments)." if change else
               "Nothing changed: Foundry already serves what Git has. No approval needed.")
            + "\n\n| Item | Default now | Becomes | Changes and tests |\n|---|---|---|---|\n" + "\n".join(rows)
            + (f"\n\n**Test failures**\n" + "\n".join(f"- {x}" for x in state["test_failures"])
               if state.get("test_failures") else ""))
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as fh:
            fh.write(f"approval={'true' if change else 'false'}\n")


def promote(project):
    state = load_state(project, "skills") or sys.exit("Run candidate first: no candidate recorded for this run")
    if state.get("test_failures"):
        sys.exit("The candidate failed its tests; nothing to promote")
    f = Foundry(project)
    for s, e in state["skills"].items():
        if e["changed"]:
            f.set_skill_default(s, e["version"])
            summary(f"- skill `{s}`: default v{e['default'] or '–'} → **v{e['version']}**")
    commit = os.environ.get("GITHUB_SHA", "local")[:40]
    for t in toolboxes(project):
        e = state["toolboxes"].get(t["name"]) or {}
        if not e.get("changed"):
            continue
        # The released toolbox version references its skills without a version: they follow each skill's default,
        # so a skill release or rollback reaches the toolbox's consumers without a new toolbox version. A new one
        # only when the toolbox itself changed (description, skill list).
        if e["definition_changed"]:
            v = f.create_toolbox_version(t["name"], t["description"], [(s, None) for s in e["skills"]], {
                "pipeline": RELEASE, "kind": "release", "git_commit": commit,
                "definition_sha256": e["definition_sha256"]})
            f.set_toolbox_default(t["name"], v["version"])
            summary(f"- toolbox `{t['name']}`: default v{e['default'] or '–'} → **v{v['version']}**")
        f.delete_toolbox_version(t["name"], e["candidate"])
        summary(f"- toolbox `{t['name']}`: candidate v{e['candidate']} removed")
    check([project])


def rollback(project, skill, version):
    f = Foundry(project)
    cur = f.skill(skill) or sys.exit(f"{project}: no skill {skill} in Foundry")
    if str(version) not in f.skill_versions(skill):
        sys.exit(f"{skill}: no version {version} (versions: {', '.join(f.skill_versions(skill))})")
    f.set_skill_default(skill, version)
    summary(f"### Skills rollback: project `{project}`\n\n- skill `{skill}`: default v{cur['default_version']} → "
            f"**v{version}**. Every agent using it gets v{version} on its next call.\n\nGit still has the newer "
            f"content: revert it in Git, otherwise the next release publishes it again and the integrity check "
            f"reports the difference.")


def check(projects):
    """Integrity: each toolbox's consumer endpoint serves exactly the Git files of its skills, its skill set is Git's,
    and each skill's default version is Git's. Any difference fails (an unreleased change in Foundry, a rollback not yet
    reverted in Git, or a skill or toolbox missing)."""
    problems, checked = [], 0
    for project in projects:
        if not skill_dirs(project) and not toolboxes(project):
            continue
        f = Foundry(project)
        local = {os.path.basename(d): digests(skill_files(d)) for d in skill_dirs(project)}
        for s, want in local.items():
            cur = f.skill(s)
            checked += 1
            if not cur:
                problems.append(f"{project}: skill {s} is not in Foundry")
            elif digests(f.skill_content(s, cur["default_version"])) != want:
                problems.append(f"{project}: skill {s} default v{cur['default_version']} differs from Git")
        for t in toolboxes(project):
            checked += 1
            if not f.toolbox(t["name"]):
                problems.append(f"{project}: toolbox {t['name']} is not in Foundry")
                continue
            served = f.served(t["name"])
            if sorted(served) != sorted(t["skills"]):
                problems.append(f"{project}: toolbox {t['name']} serves {sorted(served)}, Git lists {sorted(t['skills'])}")
            for s in t["skills"]:
                if s in served and served[s] != local.get(s):
                    problems.append(f"{project}: toolbox {t['name']} serves {s} with files that differ from Git")
    summary(f"**Integrity check**: {checked} skill(s) and toolbox(es), {len(problems)} difference(s)"
            + "".join(f"\n- {x}" for x in problems))
    if problems:
        sys.exit("Foundry differs from Git")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    cmd, args = sys.argv[1], sys.argv[2:]
    if cmd == "validate":
        validate(project_names(args))
    elif cmd == "scan":
        scan(project_names(args))
    elif cmd == "test-scripts":
        test_scripts(project_names(args))
    elif cmd == "check":
        check(project_names(args))
    elif cmd in ("candidate", "promote") and len(args) == 1:
        {"candidate": candidate, "promote": promote}[cmd](args[0])
    elif cmd == "rollback" and len(args) == 3:
        rollback(*args)
    else:
        sys.exit(__doc__)
