import unittest

from fake_host import ROOT, HostTestCase, detect

ME = "block:me"
NEW = "block:new"
RUNNING = [0, {"last_exit": None, "foreground": {"name": "claude"}}]
OPENED = {
    "split": [[0, {"block_ids": [NEW, ME]}]],
    "run": [[0, {"window_id": "window:w", "block_ids": [NEW]}]],
    "new": [[0, {"session_id": "session:s", "initial_windows": [{"block_ids": [NEW]}]}]],
    "block inspect": [[0, {"session_id": "session:s", "block": {"window_id": "window:w"}}]],
    "block rename": [[0, ""]],
    "call process": [RUNNING],
    "capture": [[0, "ready"]],
}


def sessions(*pairs):
    return {"session ls": [[0, {"sessions": [{"session_id": i, "label": n} for i, n in pairs]}]]}


class DetectTest(unittest.TestCase):
    def test_rex_block_selects_rex(self):
        self.assertEqual(detect(REX_BLOCK=ME), "rex")
        self.assertTrue((ROOT / "rex/guide.md").is_file())

    def test_no_host(self):
        self.assertEqual(detect(), "none")
        self.assertEqual(detect(REX_BLOCK=""), "none")


class ShellTest(unittest.TestCase):
    def test_scripts_avoid_here_documents(self):
        # bash 3.2 writes them to /tmp or the current directory, and a sandbox may allow neither.
        # Where /tmp is writable the scripts would still pass, so check the source too.
        found = [str(path) for path in ROOT.rglob("*.sh") if "<<" in path.read_text(encoding="utf-8")]
        self.assertEqual(found, [])


class RexTestCase(HostTestCase):
    command = "rex"
    env = {"REX_BLOCK": ME}


class OpenTest(RexTestCase):
    def open(self, *args, **overrides):
        return self.run_script("open.sh", *args, script={**OPENED, **overrides})

    def agent_command(self, *args, **overrides):
        result = self.open(*args, **overrides)
        self.assertEqual(result.returncode, 0, result.stderr)
        call = next(c for c in self.calls() if c[0] in ("split", "run", "new"))
        return call[call.index("--") + 1 :]

    def test_brief_starts_each_agent_with_the_contents_and_file_path(self):
        prompt = (
            f"次の依頼をすべて実行してください（最後に日本語で報告してください）。依頼文のファイル: {self.brief}"
            "\n\n# 引き継ぎ\n本文"
        )
        self.assertEqual(self.agent_command("brief", self.brief), ["codex", "--approve-for-me", prompt])
        self.assertEqual(
            self.agent_command("brief", self.brief, "--kind", "claude", "--model", "haiku", "--", "--add-dir", "/x"),
            ["claude", "--model", "haiku", "--add-dir", "/x", "--", prompt],
        )
        self.assertEqual(self.agent_command("brief", self.brief, "--kind", "agy"), ["agy", "-i", prompt])

    def test_codex_keeps_an_explicit_approval_setting(self):
        for flags in (["--sandbox", "read-only"], ["-a", "never"], ["--full-auto"]):
            command = self.agent_command("brief", self.brief, "--", *flags)
            self.assertEqual(command[:-1], ["codex", *flags])

    def test_handoff_passes_the_contents_to_the_callers_kind(self):
        status = {"call program_status": [[0, {"records": [{"app": "zsh"}, {"effective_app": "claude-code"}]}]]}
        self.assertEqual(self.agent_command("handoff", self.brief, **status), ["claude", "--", "# 引き継ぎ\n本文"])

    def test_handoff_stops_when_the_kind_is_unknown(self):
        result = self.open("handoff", self.brief, **{"call program_status": [[0, {"records": []}]]})
        self.assertEqual(result.returncode, 1)
        self.assertIn("pass --kind", result.stderr)
        self.assertEqual(self.calls("split"), [])

    def test_resume_commands(self):
        self.assertEqual(self.agent_command("resume", "claude", "abc-123"), ["claude", "--resume", "abc-123"])
        self.assertNotIn("--focus=false", self.calls("split")[0])
        self.assertEqual(self.agent_command("resume", "codex", "abc-123", "--no-focus"), ["codex", "resume", "abc-123"])
        self.assertIn("--focus=false", self.calls("split")[0])
        self.assertEqual(self.agent_command("resume", "agy", "abc-123"), ["agy", "--resume", "abc-123"])

    def test_placement(self):
        for direction, expected in (
            ([], ["split", "-b", ME, "--split", "right"]),
            (["--direction", "down"], ["split", "-b", ME, "--split", "below"]),
            (["--direction", "tab"], ["run", "-s", ME]),
        ):
            result = self.open("brief", self.brief, *direction)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(len(self.calls(*expected)), 1)
            self.assertIn("--focus=false", self.calls(*expected)[0])
            self.assertIn("block=block:new session=session:s window=window:w session_created=no label=fix-pr_123", result.stdout)

    def test_named_session_is_reused(self):
        listing = sessions(("session:1", "work"), ("session:2", "work-2"))
        result = self.open("brief", self.brief, "--session", "work", **listing)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.calls("run", "-s", "session:1")), 1)
        self.assertIn("session_created=no", result.stdout)

    def test_missing_session_is_created(self):
        result = self.open("brief", self.brief, "--session", "work", **sessions(("session:2", "work-2")))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.calls("new", "work")), 1)
        self.assertIn("session_created=yes", result.stdout)
        self.assertIn("direction=tab", result.stdout)

    def test_ambiguous_or_unknown_session_opens_nothing(self):
        cases = (("work", sessions(("session:1", "work"), ("session:2", "work"))), ("session:9", sessions()))
        for name, listing in cases:
            result = self.open("brief", self.brief, "--session", name, **listing)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(self.calls("run") + self.calls("new"), [])

    def test_new_block_is_always_addressed_across_sessions(self):
        self.open("brief", self.brief, "--session", "work", **sessions(("session:1", "work")))
        follow_ups = self.calls("capture") + self.calls("block", "call")
        self.assertTrue(follow_ups)
        for call in follow_ups:
            self.assertEqual(call[call.index("-s") + 1], NEW)
            self.assertEqual(call[call.index("-b") + 1], NEW)

    def test_agent_that_exits_is_a_failed_start(self):
        result = self.open("brief", self.brief, **{"call process": [[0, {"last_exit": {"exit_code": 127}}]]})
        self.assertEqual(result.returncode, 1)
        self.assertIn("exit_code=127", result.stderr)
        self.assertIn("status=start_failed", result.stdout)

    def test_invalid_arguments_are_refused(self):
        for args, message in (
            ([], "Usage:"),
            (["brief"], "Usage:"),
            (["brief", self.brief, "extra"], "Usage:"),
            (["brief", self.brief, "--kind", "vim"], "Invalid --kind"),
            (["brief", self.brief, "--model", ""], "--model requires a value"),
            (["brief", self.brief, "--direction", "left"], "Invalid --direction"),
            (["brief", self.brief, "--direction", "down", "--session", "work"], "cannot be combined"),
            (["brief", self.brief, "--nope"], "Unknown option"),
            (["resume", "vim", "abc"], "Cannot resume"),
            (["resume", "claude", "--", "abc"], "Usage:"),
            (["resume", "claude", "../abc"], "Invalid session ID"),
        ):
            with self.subTest(args=args):
                self.assert_refused(self.open(*args), message)

    def test_missing_input_opens_nothing(self):
        empty = self.dir / "empty.md"
        empty.write_text(" \n", encoding="utf-8")
        for args in (["brief", empty], ["handoff", self.dir / "none.md"], ["brief", self.brief, "--cwd", "/no/such/dir"]):
            self.assertEqual(self.open(*args).returncode, 1)
            self.assertEqual(self.calls(), [])

    def test_bypass_flags_are_refused(self):
        for flags in (
            ["--dangerously-bypass-approvals-and-sandbox"],
            ["--dangerously-skip-permissions"],
            ["--sandbox", "danger-full-access"],
            ["--sandbox=danger-full-access"],
            ["-c", 'sandbox_mode="danger-full-access"'],
            ["--permission-mode", "bypassPermissions"],
            ["--permission-mode=bypassPermissions"],
            ["--approval-mode", "yolo"],
            ["-y"],
        ):
            for purpose in (["brief", self.brief], ["handoff", self.brief], ["resume", "claude", "abc"]):
                with self.subTest(flags=flags, purpose=purpose[0]):
                    self.assert_refused(self.open(*purpose, "--", *flags), "Refusing unsafe")


class WatchTest(RexTestCase):
    MISSING = [3, 'Error: block target "block:new" not found']

    def status(self, state, **fields):
        return [0, {"records": [{"id": "", "state": state, **fields}]}]

    def watch(self, *statuses, listing="block:me\nblock:new", process=RUNNING, args=(), **run):
        script = {"call program_status": list(statuses), "call process": [process], "block ls": [[0, listing]]}
        result = self.run_script("watch.sh", NEW, *args, script=script, **run)
        return result, dict(line.split("=", 1) for line in result.stdout.splitlines())

    def assert_state(self, expected, *statuses, **kwargs):
        result, fields = self.watch(*statuses, **kwargs)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(fields["STATE"], expected)
        return fields

    def test_turn_end_is_reported_after_working(self):
        for state in ("done", "idle", "error", "blocked"):
            fields = self.assert_state(state, self.status("working"), self.status(state, title="T", msg="a\nb"))
            self.assertEqual((fields["TITLE"], fields["MSG"]), ("T", "a b"))

    def test_idle_before_the_turn_starts_is_not_the_end(self):
        self.assert_state("done", self.status("idle"), self.status("working"), self.status("done"))

    def test_idle_agent_settles_after_the_startup_timeout(self):
        self.assert_state("idle", self.status("idle"), args=("--startup-timeout", "1"))

    def test_agent_without_reports_times_out(self):
        self.assert_state("timeout", [0, {"records": []}], args=("--startup-timeout", "1"))

    def test_system_sleep_does_not_count_toward_timeouts(self):
        import subprocess
        from fake_host import host_free_env

        watch_sh = ROOT / "rex/watch.sh"
        for jump, statuses in (
            (7210, [self.status("working"), self.status("working", msg="retrying"), self.status("done")]),
            (90, [[0, {"records": []}], self.status("working"), self.status("done")]),
        ):
            (self.dir / "script.json").write_text(
                __import__("json").dumps({"call program_status": statuses, "call process": [RUNNING]}),
                encoding="utf-8",
            )
            cmd = (
                f'n=0; sleep() {{ n=$((n+1)); if ((n==1)); then SECONDS=$((SECONDS+{jump})); '
                f'else SECONDS=$((SECONDS+$1)); fi; }}; source "{watch_sh}" {NEW}'
            )
            res = subprocess.run(
                ["/bin/bash", "-c", cmd],
                capture_output=True,
                text=True,
                env={**host_free_env(), "PATH": self.path, "FAKE_HOST_DIR": str(self.dir), **self.env},
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("STATE=done\n", res.stdout)

    def test_exited_agent(self):
        empty = [0, {"records": []}]
        self.assert_state("gone", empty, process=[0, {"last_exit": {"exit_code": 0}}])
        fields = self.assert_state("error", empty, process=[0, {"last_exit": {"exit_code": 2}}])
        self.assertEqual(fields["MSG"], "exit_code=2")

    def test_cleared_report_after_working(self):
        shell = [0, {"last_exit": None, "foreground": {"name": "-zsh"}}]
        self.assert_state("idle", self.status("working"), [0, {"records": []}])
        self.assert_state("gone", self.status("working"), [0, {"records": []}], process=shell)

    def test_closed_block_is_gone_only_after_it_was_seen(self):
        self.assert_state("gone", self.status("working", title="T"), self.MISSING, listing="block:me")
        self.assert_state("not_found", self.MISSING, listing="block:me")

    def test_failed_lookup_of_an_open_block_is_not_gone(self):
        self.assert_state("done", self.status("working"), self.MISSING, self.MISSING, self.status("done"))
        fields = self.assert_state("error", self.status("working"), self.MISSING)
        self.assertIn("not found", fields["MSG"])
        result, _ = self.watch(self.MISSING)
        self.assertEqual((result.returncode, result.stdout), (1, ""))

    def test_no_writable_directory(self):
        run = self.unwritable()
        self.assert_state("done", self.status("working"), self.status("done", title="T"), **run)
        self.assert_state("error", self.status("working"), self.MISSING, **run)
        self.assert_state("gone", self.status("working"), self.MISSING, listing="block:me", **run)
        exited = [0, {"last_exit": {"exit_code": 0}}]
        self.assert_state("gone", [0, {"records": []}], process=exited, **run)
        self.assertIn("Usage:", self.run_script("watch.sh", "--help", **run).stdout)
        self.assertIn("Usage:", self.run_script("open.sh", "--help", **run).stdout)

    def test_connection_failure(self):
        down = [4, "Error: no Rex server is running"]
        self.assert_state("error", self.status("working"), down)
        self.assertEqual(self.watch(down)[0].returncode, 1)

    def test_block_is_addressed_across_sessions(self):
        self.assert_state("done", self.status("working"), self.status("done"))
        for call in self.calls("block", "call"):
            self.assertEqual(call[2:6], ["-s", NEW, "-b", NEW])

    def test_invalid_arguments_are_refused(self):
        for args, message in (
            ([], "Usage:"),
            ([ME], "Refusing to watch own"),
            (["new"], "Invalid block ID"),
            ([NEW, "--interval", "0"], "--interval requires a positive"),
            ([NEW, "--timeout"], "--timeout requires a positive"),
            ([NEW, "block:other"], "Unexpected argument"),
        ):
            with self.subTest(args=args):
                self.assert_refused(self.run_script("watch.sh", *args), message)


if __name__ == "__main__":
    unittest.main()
