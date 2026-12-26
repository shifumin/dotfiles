"""Fake `rex` / `herdr` commands for the session-hosts tests.

Run as a command, it logs its arguments and prints the next scripted response for that call.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def host_free_env():
    return {k: v for k, v in os.environ.items() if not k.startswith(("REX_", "HERDR_"))}


def detect(**env):
    return subprocess.check_output([str(ROOT / "detect.sh")], text=True, env={**host_free_env(), **env}).strip()


def call_key(argv):
    """`rex block call -s X -b X process` -> `call process`; otherwise the leading command words."""
    if argv[:2] == ["block", "call"]:
        return f"call {argv[-1]}"
    nested = {"block", "session", "agent", "pane"}
    return " ".join(argv[:2] if argv[0] in nested else argv[:1])


def main():
    argv = sys.argv[1:]
    state = Path(os.environ["FAKE_HOST_DIR"])
    with (state / "calls.jsonl").open("a", encoding="utf-8") as log:
        log.write(json.dumps(argv) + "\n")
    script = json.loads((state / "script.json").read_text(encoding="utf-8"))
    responses = script.get(call_key(argv))
    if not responses:
        print(f"unscripted call: {argv}", file=sys.stderr)
        return 99
    counter = state / (call_key(argv).replace(" ", "_") + ".count")
    index = int(counter.read_text()) if counter.exists() else 0
    counter.write_text(str(index + 1))
    # The last response repeats.
    code, output = responses[min(index, len(responses) - 1)]
    print(output if isinstance(output, str) else json.dumps(output))
    return code


@unittest.skipUnless(shutil.which("jq"), "jq is required")
class HostTestCase(unittest.TestCase):
    command = ""
    env = {}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        bin_dir = self.dir / "bin"
        bin_dir.mkdir()
        self.write_command(bin_dir / self.command, f'exec "{sys.executable}" -B "{Path(__file__).resolve()}" "$@"')
        self.write_command(bin_dir / "sleep", "exit 0")
        self.path = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"
        self.brief = self.dir / "Fix PR_123.md"
        self.brief.write_text("# 引き継ぎ\n本文\n", encoding="utf-8")

    @staticmethod
    def write_command(path, body):
        path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        path.chmod(0o755)

    def run_script(self, name, *args, script=None, env=None, cwd=None):
        for old in [*self.dir.glob("*.count"), *self.dir.glob("calls.jsonl")]:
            old.unlink()
        (self.dir / "script.json").write_text(json.dumps(script or {}), encoding="utf-8")
        return subprocess.run(
            [str(ROOT / self.command / name), *map(str, args)],
            capture_output=True,
            text=True,
            cwd=cwd or self.dir,
            timeout=60,
            env={**host_free_env(), "PATH": self.path, "FAKE_HOST_DIR": str(self.dir), **self.env, **(env or {})},
        )

    def unwritable(self):
        """Arguments for run_script that leave no writable directory for bash's temporary files."""
        read_only = self.dir / "read-only"
        read_only.mkdir(mode=0o555, exist_ok=True)
        return {"cwd": read_only, "env": {"TMPDIR": str(read_only)}}

    def calls(self, *prefix):
        log = self.dir / "calls.jsonl"
        if not log.exists():
            return []
        parsed = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        return [c for c in parsed if c[: len(prefix)] == list(prefix)]

    def assert_refused(self, result, message):
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn(message, result.stderr)
        self.assertEqual(self.calls(), [], "nothing may be opened when the arguments are refused")


if __name__ == "__main__":
    sys.exit(main())
