import unittest

from fake_host import HostTestCase, detect

SPLIT = [[0, {"result": {"pane": {"pane_id": "w1:p2"}}}]]


def agent(status, **fields):
    return [0, {"result": {"agent": {"agent_status": status, **fields}}}]


def error(code):
    return [1, {"error": {"code": code, "message": code}}]


class DetectTest(unittest.TestCase):
    def test_herdr_wins_inside_rex(self):
        self.assertEqual(detect(HERDR_ENV="1", REX_BLOCK="block:me"), "herdr")
        self.assertEqual(detect(HERDR_ENV="0", REX_BLOCK="block:me"), "rex")


class HerdrTestCase(HostTestCase):
    command = "herdr"
    env = {"HERDR_ENV": "1", "HERDR_PANE_ID": "w1:p1"}


class OpenTest(HerdrTestCase):
    def open(self, *args, **overrides):
        script = {
            "pane split": SPLIT,
            "agent start": [[0, "{}"]],
            "agent prompt": [agent("working")],
            "agent read": [[0, "screen"]],
            **overrides,
        }
        return self.run_script("open.sh", *args, script=script)

    def test_brief_is_submitted_after_the_start(self):
        result = self.open("brief", self.brief)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("pane=w1:p2 agent=fix-pr_123 kind=codex", result.stdout)
        self.assertEqual(self.calls("agent", "start")[0][-2:], ["--", "--approve-for-me"])
        prompt = self.calls("agent", "prompt")[0]
        self.assertIn(str(self.brief), prompt[3])
        self.assertIn("# 引き継ぎ\n本文", prompt[3])
        self.assertIn("blocked", prompt)
        self.assertIn("--no-focus", self.calls("pane", "split")[0])

    def test_handoff_submits_the_contents_to_the_callers_kind(self):
        result = self.open(
            "handoff", self.brief, "--model", "haiku",
            **{"agent get": [agent("working", agent="claude")], "agent prompt": [agent("idle")]},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls("agent", "start")[0][-3:], ["--", "--model", "haiku"])
        self.assertEqual(self.calls("agent", "prompt")[0][3], "# 引き継ぎ\n本文")
        self.assertIn("status=idle", result.stdout)

    def test_resume_sends_no_prompt(self):
        for kind, expected in (
            ("claude", ["--resume", "abc-1"]),
            ("codex", ["resume", "abc-1"]),
            ("agy", ["--resume", "abc-1"]),
        ):
            result = self.open("resume", kind, "abc-1")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.calls("agent", "start")[0][-3:], ["--", *expected])
            self.assertEqual(self.calls("agent", "prompt"), [])
            self.assertNotIn("--no-focus", self.calls("pane", "split")[0])

    def test_start_retries_busy_panes_and_taken_names(self):
        starts = [error("agent_pane_busy"), error("agent_name_taken"), [0, "{}"]]
        result = self.open("brief", self.brief, **{"agent start": starts})
        self.assertEqual(result.returncode, 0, result.stderr)
        names = [c[2] for c in self.calls("agent", "start")]
        self.assertEqual(names[:2], ["fix-pr_123"] * 2)
        self.assertRegex(names[2], r"^fix-pr_123-\d{6}-\d+$")
        self.assertIn(f"agent={names[2]} ", result.stdout)

    def test_blocked_only_fails_a_brief(self):
        blocked = {"agent prompt": [agent("blocked")]}
        self.assertEqual(self.open("brief", self.brief, **blocked).returncode, 1)
        self.assertEqual(self.open("handoff", self.brief, "--kind", "claude", **blocked).returncode, 0)

    def test_failures_keep_the_pane_and_name_it(self):
        result = self.open("brief", self.brief, **{"agent start": [error("agent_not_ready")]})
        self.assertEqual(result.returncode, 1)
        self.assertIn("pane=w1:p2", result.stdout)
        self.assertIn("status=start_failed", result.stdout)
        result = self.open("brief", self.brief, **{"agent prompt": [[4, "timeout"]], "agent get": [agent("idle")]})
        self.assertEqual(result.returncode, 4)
        self.assertIn("status=idle", result.stdout)

    def test_invalid_arguments_are_refused(self):
        for args, message in (
            (["--direction", "tab"], "Invalid --direction"),
            (["--session", "work"], "not supported"),
            (["--kind", "Bad Kind"], "Invalid --kind"),
            (["--", "--yolo"], "Refusing unsafe"),
        ):
            with self.subTest(args=args):
                self.assert_refused(self.open("brief", self.brief, *args), message)


class WatchTest(HerdrTestCase):
    def watch(self, *responses, args=(), **run):
        result = self.run_script("watch.sh", "worker", *args, script={"agent get": list(responses)}, **run)
        return result, result.stdout.splitlines()[:1]

    def test_states(self):
        for expected, responses in (
            ("done", [agent("idle"), agent("working"), agent("done")]),
            ("blocked", [agent("blocked")]),
            ("gone", [error("agent_not_found")]),
            ("error", [agent("working"), error("connection_lost")]),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(self.watch(*responses)[1], [f"STATE={expected}"])
        self.assertEqual(self.watch(agent("idle"), args=("--startup-timeout", "1"))[1], ["STATE=idle"])

    def test_no_writable_directory(self):
        responses = (agent("working", title="T"), agent("done", title="T"))
        result, state = self.watch(*responses, **self.unwritable())
        self.assertEqual(state, ["STATE=done"], result.stderr)
        self.assertIn("TITLE=T", result.stdout)

    def test_first_failure_and_own_pane_stop_the_watch(self):
        self.assertEqual(self.watch(error("connection_lost"))[0].returncode, 1)
        self.assertEqual(self.watch(agent("working", pane_id="w1:p1"))[0].returncode, 2)
        self.assert_refused(self.run_script("watch.sh", "w1:p1"), "Refusing to watch own")
        self.assert_refused(self.run_script("watch.sh", "Bad Name"), "Invalid Herdr agent target")


if __name__ == "__main__":
    unittest.main()
