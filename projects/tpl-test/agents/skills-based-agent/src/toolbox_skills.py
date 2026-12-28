"""The skills of one Foundry toolbox, loaded once when the container starts.

The toolbox lists each skill's files with a SHA-256. This module downloads the skill, checks every file against that list, saves it
in a temporary folder and gives it to Agent Framework as a file-based skill. Then the skill's scripts can run here, in the agent's
own container. The skills stay the same until the container is replaced.
"""
import asyncio
import base64
import hashlib
import io
import json
import logging
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import httpx
from agent_framework import FileSkillsSource, SkillsSource

log = logging.getLogger(__name__)
SCRIPT_SECONDS = 30
MAX_OUTPUT = 8000


def arguments(args) -> list[str]:
    """The model gives a list, or a mapping in which each key becomes --key value."""
    if isinstance(args, dict):
        out = []
        for key, value in args.items():
            flag = "--" + str(key).lstrip("-").replace("_", "-")
            if value is True:
                out.append(flag)
            elif value is not None and value is not False:
                out += [flag, str(value)]
        return out
    if isinstance(args, (list, tuple)):
        return [str(a) for a in args]
    return str(args).split() if args else []


def run_script(skill, script, args=None) -> str:
    """Run a skill's Python script: no shell, a time limit, and none of the agent's environment variables."""
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"}
    try:
        done = subprocess.run([sys.executable, script.full_path, *arguments(args)], cwd=skill.path, env=env,
                              capture_output=True, text=True, encoding="utf-8", timeout=SCRIPT_SECONDS)
    except subprocess.TimeoutExpired:
        return f"The script did not finish within {SCRIPT_SECONDS} seconds."
    log.info("script %s: exit %s", script.name, done.returncode)
    if done.returncode:
        return f"exit {done.returncode}: {(done.stderr or done.stdout).strip()[-1000:]}"
    return done.stdout.strip()[:MAX_OUTPUT]


class ToolboxSkills(SkillsSource):
    def __init__(self, endpoint: str, credential, transport=None):
        self._endpoint, self._credential, self._transport = endpoint, credential, transport
        self._source = None
        self._lock = asyncio.Lock()

    def _ask(self, http, method: str, params: dict) -> dict:
        token = self._credential.get_token("https://ai.azure.com/.default").token
        reply = http.post(self._endpoint, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                          headers={"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream",
                                   "Foundry-Features": "Skills=V1Preview"})
        if reply.status_code != 200:
            raise RuntimeError(f"toolbox {method}: HTTP {reply.status_code} {reply.text[:300]}")
        text = reply.text
        if text.lstrip().startswith(("event:", "data:")):
            text = "\n".join(line[5:].strip() for line in text.splitlines() if line.startswith("data:"))
        body = json.loads(text)
        if "error" in body:
            raise RuntimeError(f"toolbox {method}: {json.dumps(body['error'])[:300]}")
        return body["result"]

    def load(self) -> None:
        folder = Path(tempfile.mkdtemp(prefix="skills-")).resolve()
        loaded = {}
        with httpx.Client(timeout=60, transport=self._transport) as http:
            for skill in self._ask(http, "skills/list", {}).get("skills") or []:
                name = skill["frontmatter"]["name"]
                prefix = f"skill://{name}/"
                files = {r["uri"].removeprefix(prefix): r["digest"] for r in skill.get("resources") or []}
                blob = self._ask(http, "resources/read", {"uri": f"skill://{name}.zip"})["contents"][0]["blob"]
                archive = zipfile.ZipFile(io.BytesIO(base64.b64decode(blob)))
                for relative, digest in files.items():
                    data = archive.read(relative)
                    if f"sha256:{hashlib.sha256(data).hexdigest()}" != digest:
                        raise RuntimeError(f"skill {name}: {relative} is not the file that the toolbox lists")
                    target = (folder / name / relative).resolve()
                    if not target.is_relative_to(folder / name) or not (folder / name).resolve().is_relative_to(folder):
                        raise RuntimeError(f"skill {name}: unsafe path {relative}")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)
                loaded[name] = len(files)
        if not loaded:
            raise RuntimeError("the toolbox has no skills")
        self._source = FileSkillsSource(folder, script_runner=run_script)
        log.info("skills loaded: %s", loaded)

    def try_load(self) -> None:
        try:
            self.load()
        except Exception as error:      # the agent still starts. It tries again on the next request
            log.warning("skills not loaded: %s", error)

    async def get_skills(self, context):
        if self._source is None:
            async with self._lock:
                if self._source is None:
                    await asyncio.to_thread(self.try_load)
        return await self._source.get_skills(context) if self._source else []
