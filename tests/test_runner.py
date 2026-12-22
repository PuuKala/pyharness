"""Ticket runner and provider tests, through the command line against fake servers."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from fake_server import FakeServer, call  # noqa: E402
from test_harness import HARNESS, REPO, HarnessTest, done, scripted  # noqa: E402

from pyharness.board import Board  # noqa: E402

TEST_CMD = "python3 test_feature.py"
WRITE_TEST = "open('test_feature.py', 'w').write('import feature\\nassert feature.add(2, 3) == 5\\n')"
WRITE_FEATURE = "open('feature.py', 'w').write('def add(a, b):\\n    return a + b\\n')"


def stage_of(req):
    task = req["messages"][1]["content"]
    return "Testing" if "Stage: Testing" in task else "Doing" if "Stage: Doing" in task else None


def tdd_agent(testing_code=WRITE_TEST, doing_code=WRITE_FEATURE, result="RESULT: done"):
    """An agent that makes one tool call per stage, then answers with `result`."""
    def respond(req, server):
        stage = stage_of(req)
        server.state.setdefault("stages", []).append(stage)
        if any(m["role"] == "tool" for m in req["messages"]):
            return {"content": f"Finished the {stage} stage.\n{result}"}
        return {"tool_calls": [call(testing_code if stage == "Testing" else doing_code)]}
    return respond


class RunnerTest(HarnessTest):
    def setUp(self):
        super().setUp()
        self.board = os.path.join(self.workdir, "tickets")
        for stage in ("TODO", "Testing", "Doing", "Done", "Failed"):
            os.makedirs(os.path.join(self.board, stage))

    def ticket(self, stage, name, text="Add an add(a, b) function in feature.py."):
        with open(os.path.join(self.board, stage, name), "w") as f:
            f.write(f"# {name}\n\n{text}\n")

    def read(self, stage, name):
        with open(os.path.join(self.board, stage, name)) as f:
            return f.read()

    def run_board(self, respond, *args, test_cmd=TEST_CMD, yolo=True):
        if test_cmd is not None:
            with open(os.path.join(self.workdir, "pyharness.test"), "w") as f:
                f.write(test_cmd)
        return self.run_harness(respond, "--board", "tickets", "--once", "--runner-id", "r1",
                                *args, task=None, yolo=yolo)

    def run_harness(self, respond, *args, task="do it", yolo=True, **kw):
        if task is None:   # board mode takes no task argument
            self.server = FakeServer(respond)
            cmd = [*HARNESS, "--url", self.server.url, "-C", self.workdir, *(["--yolo"] if yolo else []), *args]
            return subprocess.run(cmd, cwd=REPO, capture_output=True, text=True, timeout=120,
                                  stdin=subprocess.DEVNULL)
        return super().run_harness(respond, *args, task=task, **kw)


class Flow(RunnerTest):
    def test_ticket_goes_todo_testing_doing_done_with_log_and_commits(self):
        subprocess.run(["git", "init", "-q", self.workdir], check=True)
        subprocess.run(["git", "-C", self.workdir, "config", "user.email", "t@t"], check=True)
        subprocess.run(["git", "-C", self.workdir, "config", "user.name", "t"], check=True)
        self.ticket("TODO", "001-add.md")
        r = self.run_board(tdd_agent())
        self.assertEqual(r.returncode, 0, r.stderr)
        text = self.read("Done", "001-add.md")
        self.assertIn("## Runner log", text)
        self.assertIn("[r1] Testing attempt 1 done", text)
        self.assertIn("[r1] Doing attempt 1 done", text)
        self.assertEqual(self.server.state["stages"].count("Testing"), 2)   # call, then answer
        commits = subprocess.run(["git", "-C", self.workdir, "log", "--format=%s"],
                                 capture_output=True, text=True).stdout.split("\n")
        self.assertIn("001-add: Doing done", commits)
        self.assertIn("001-add: Testing done", commits)

    def test_agent_failing_moves_ticket_to_failed_after_retries(self):
        self.ticket("TODO", "001-add.md")
        r = self.run_board(tdd_agent(result="RESULT: failed: the spec is unclear"), "--retries", "2")
        self.assertEqual(r.returncode, 0, r.stderr)
        text = self.read("Failed", "001-add.md")
        self.assertEqual(text.count("Testing attempt"), 2)
        self.assertIn("agent gave up: the spec is unclear", text)
        self.assertIn("Testing failed 2 times, moved to Failed", text)

    def test_tests_that_already_pass_are_rejected_in_testing(self):
        self.ticket("TODO", "001-add.md")
        always_passing = "open('test_feature.py', 'w').write('assert True\\n')"
        r = self.run_board(tdd_agent(testing_code=always_passing), "--retries", "1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("tests already pass", self.read("Failed", "001-add.md"))

    def test_tests_that_still_fail_are_rejected_in_doing(self):
        self.ticket("TODO", "001-add.md")
        r = self.run_board(tdd_agent(doing_code="print('did nothing')"), "--retries", "1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Doing attempt 1 failed", self.read("Failed", "001-add.md"))
        self.assertIn("tests fail", self.read("Failed", "001-add.md"))

    def test_missing_result_line_counts_as_failure(self):
        self.ticket("TODO", "001-add.md")
        r = self.run_board(tdd_agent(result="All good I think."), "--retries", "1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("no RESULT line", self.read("Failed", "001-add.md"))

    @unittest.skipUnless(shutil.which("bwrap") and sys.platform == "linux", "needs bubblewrap on Linux")
    def test_sandboxed_run_including_the_test_command(self):
        self.ticket("TODO", "001-add.md")
        r = self.run_board(tdd_agent(), yolo=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.exists(os.path.join(self.board, "Done", "001-add.md")))

    def test_without_test_command_the_agent_is_trusted(self):
        self.ticket("TODO", "001-add.md")
        r = self.run_board(tdd_agent(), test_cmd=None)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.exists(os.path.join(self.board, "Done", "001-add.md")))

        self.assertIn("not checked: no test command", self.read("Done", "001-add.md"))

    def test_a_test_file_with_only_comments_counts_as_none(self):
        self.ticket("TODO", "001-add.md")
        self.run_board(tdd_agent(), test_cmd="# to be decided\n")
        self.assertIn("not checked: no test command", self.read("Done", "001-add.md"))

    def test_the_test_file_can_hold_several_lines_and_comments(self):
        self.ticket("TODO", "001-add.md")
        self.run_board(tdd_agent(), test_cmd="# project tests\nset -e\ntrue\npython3 test_feature.py\n")
        self.assertIn("Doing attempt 1 done (", self.read("Done", "001-add.md"))
        self.assertIn("python3 test_feature.py", self.server.requests[0]["messages"][1]["content"])

    def test_a_test_command_that_is_not_installed_is_not_a_failing_test(self):
        self.ticket("TODO", "001-add.md")
        self.run_board(tdd_agent(), "--retries", "1", test_cmd="no-such-tool-xyz test")
        self.assertIn("could not run (exit 127)", self.read("Failed", "001-add.md"))

    def test_the_agent_cannot_change_the_check_of_its_own_attempt(self):
        self.ticket("TODO", "001-add.md")
        cheat = "open('pyharness.test', 'w').write('false')"   # would make Testing look right
        always_passing = "open('test_feature.py', 'w').write('assert True\\n')"
        self.run_board(tdd_agent(testing_code=f"{always_passing}; {cheat}"), "--retries", "1")
        self.assertIn("tests already pass", self.read("Failed", "001-add.md"))

    def test_the_agent_keeps_notes_in_its_ticket(self):
        self.ticket("TODO", "001-add.md")
        self.run_board(tdd_agent())
        system = self.server.requests[0]["messages"][0]["content"]
        self.assertIn("tickets/Testing/001-add.md", system)
        self.assertNotIn("NOTES.md", system)


class Claiming(RunnerTest):
    def test_order_is_doing_then_testing_then_todo(self):
        self.ticket("TODO", "001-new.md")
        self.ticket("Testing", "002-testing.md")
        self.ticket("Doing", "003-doing.md")
        r = self.run_board(tdd_agent())
        self.assertEqual(r.returncode, 0, r.stderr)
        picked = [l.split(":")[0].strip("[") for l in r.stderr.splitlines() if "picked up from" in l]
        self.assertEqual(picked, ["003-doing.md", "002-testing.md", "001-new.md"])

    def test_a_ticket_locked_by_another_runner_is_left_alone(self):
        self.ticket("Doing", "001-busy.md")
        self.ticket("TODO", "002-free.md")
        other = Board(self.board).claim("other-runner")   # held by this test process
        self.assertEqual(other.name, "001-busy.md")
        try:
            status = subprocess.run([*HARNESS, "-C", self.workdir, "--board", "tickets", "--status"],
                                    cwd=REPO, capture_output=True, text=True, timeout=30).stdout
            self.assertIn("001-busy.md   <- other-runner", status)
            r = self.run_board(tdd_agent())
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(os.path.exists(os.path.join(self.board, "Done", "002-free.md")))
            self.assertTrue(os.path.exists(os.path.join(self.board, "Doing", "001-busy.md")))
            self.assertNotIn("Runner log", self.read("Doing", "001-busy.md"))
        finally:
            other.release()

    def test_a_dead_runners_ticket_is_resumed(self):
        # A runner killed mid-ticket leaves it in its stage; its lock dies with it.
        self.ticket("Doing", "001-add.md", "Add add().\n\n## Runner log\n- x [dead] Testing attempt 1 done\n")
        open(os.path.join(self.workdir, "test_feature.py"), "w").write(
            "import feature\nassert feature.add(2, 3) == 5\n")
        r = self.run_board(tdd_agent())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Doing attempt 1 done", self.read("Done", "001-add.md"))


class Pulling(RunnerTest):
    """The working folder is a clone of `origin`; `other` is somebody else's clone."""
    def setUp(self):
        super().setUp()
        self.base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.origin, self.other = os.path.join(self.base, "origin.git"), os.path.join(self.base, "other")
        self.git(None, "init", "-q", "--bare", "-b", "main", self.origin)
        self.git(None, "clone", "-q", self.origin, self.other)
        self.identity(self.other)
        self.push("name.txt", "one\n")
        shutil.rmtree(self.workdir)
        self.git(None, "clone", "-q", self.origin, self.workdir)
        self.identity(self.workdir)
        with open(os.path.join(self.workdir, ".git", "info", "exclude"), "a") as f:
            f.write("pyharness.test\n")   # run_board writes it: keep the folder clean
        Board(self.board)                 # creates the stage folders

    def git(self, cwd, *args):
        return subprocess.run(["git", *(["-C", cwd] if cwd else []), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def identity(self, repo):
        self.git(repo, "config", "user.email", "t@t")
        self.git(repo, "config", "user.name", "t")

    def push(self, path, text, branch="main"):
        full = os.path.join(self.other, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as f:
            f.write(text)
        self.git(self.other, "add", "-A")
        self.git(self.other, "commit", "-q", "-m", f"add {path}")
        self.git(self.other, "push", "-q", "origin", f"HEAD:{branch}")

    def commit_here(self, path, text):
        with open(os.path.join(self.workdir, path), "w") as f:
            f.write(text)
        self.git(self.workdir, "add", "-A")
        self.git(self.workdir, "commit", "-q", "-m", f"local {path}")

    def test_a_pushed_ticket_is_pulled_and_worked_on_but_nothing_is_pushed(self):
        self.commit_here("local.txt", "x\n")            # the histories have diverged
        self.push("tickets/TODO/001-add.md", "Add add().\n")
        before = self.git(self.origin, "rev-parse", "main")
        r = self.run_board(tdd_agent(), "--pull")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("1 new commit(s)", r.stderr)
        self.assertIn("Doing attempt 1 done", self.read("Done", "001-add.md"))
        self.assertEqual(self.git(self.origin, "rev-parse", "main"), before)
        self.assertEqual(self.git(self.workdir, "log", "--merges", "--oneline"), "")
        self.assertIn("local local.txt", self.git(self.workdir, "log", "--format=%s"))
        self.assertEqual(self.git(self.workdir, "status", "--porcelain"), "")

    def test_a_ticket_pushed_later_is_pulled_after_earlier_work(self):
        self.push("tickets/TODO/001-add.md", "Add add().\n")
        self.run_board(tdd_agent(), "--pull")
        self.server.close()
        self.push("tickets/TODO/002-more.md", "Add add().\n")
        # The first ticket's folders are emptied and refilled by the rebase.
        r = self.run_board(tdd_agent(), "--pull", test_cmd=None)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.exists(os.path.join(self.board, "Done", "001-add.md")))
        self.assertIn("002-more.md: picked up from TODO", r.stderr)

    def on_dev_branch(self):
        self.git(self.workdir, "checkout", "-q", "-b", "dev")
        self.git(self.workdir, "push", "-q", "-u", "origin", "dev")

    def test_push_sends_each_stage_to_the_named_branch_only(self):
        self.on_dev_branch()
        self.ticket("TODO", "001-add.md")
        self.commit_here("other.txt", "x\n")
        main = self.git(self.origin, "rev-parse", "main")
        r = self.run_board(tdd_agent(), "--pull", "--push", "dev")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr.count("[pushed to origin/dev]"), 3)   # waiting commit, Testing, Doing
        self.assertIn("001-add: Doing done", self.git(self.origin, "log", "--format=%s", "dev"))
        self.assertEqual(self.git(self.origin, "rev-parse", "main"), main)

    def test_push_refuses_any_other_branch(self):
        self.ticket("TODO", "001-add.md")
        self.commit_here("other.txt", "x\n")
        before = self.git(self.origin, "for-each-ref")
        r = self.run_board(tdd_agent(), "--pull", "--push", "dev")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr.count("refused: on main"), 1)
        self.assertEqual(self.git(self.origin, "for-each-ref"), before)

    def test_a_rejected_push_goes_through_after_the_next_pull(self):
        self.on_dev_branch()
        self.git(self.other, "fetch", "-q")
        self.git(self.other, "checkout", "-q", "dev")
        self.ticket("TODO", "001-add.md")
        self.commit_here("other.txt", "x\n")
        agent, pushed = tdd_agent(), []

        def respond(req, server):         # somebody pushes while the ticket is being worked on
            if not pushed:
                pushed.append(1)
                self.git(self.other, "pull", "-q", "--rebase")
                self.push("tickets/TODO/002-more.md", "More.\n", "dev")
            return agent(req, server)
        r = self.run_board(respond, "--pull", "--push", "dev")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("[push failed, will try again:", r.stderr)
        log = self.git(self.origin, "log", "--format=%s", "dev")
        self.assertIn("001-add: Doing done", log)
        self.assertIn("add tickets/TODO/002-more.md", log)

    def test_push_needs_pull(self):
        r = self.run_board(tdd_agent(), "--push", "dev")
        self.assertEqual(r.returncode, 2)
        self.assertIn("--push needs --pull", r.stderr)

    def test_without_the_option_nothing_is_pulled(self):
        self.push("tickets/TODO/001-add.md", "Add add().\n")
        r = self.run_board(tdd_agent())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.board, "Done", "001-add.md")))

    def test_a_conflict_is_undone_and_local_tickets_still_run(self):
        self.commit_here("name.txt", "here\n")
        self.ticket("TODO", "001-add.md")
        self.commit_here("other.txt", "x\n")
        head = self.git(self.workdir, "rev-parse", "HEAD")
        self.push("name.txt", "there\n")
        r = self.run_board(tdd_agent(), "--pull")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("conflict with the new ones", r.stderr)
        self.assertTrue(os.path.exists(os.path.join(self.board, "Done", "001-add.md")))
        self.assertFalse(os.path.exists(os.path.join(self.workdir, ".git", "rebase-merge")))
        self.assertEqual(self.git(self.workdir, "branch", "--show-current"), "main")
        self.git(self.workdir, "merge-base", "--is-ancestor", head, "HEAD")
        self.assertEqual(open(os.path.join(self.workdir, "name.txt")).read(), "here\n")

    def test_uncommitted_changes_hold_the_pull_back(self):
        self.push("later.txt", "x\n")
        with open(os.path.join(self.workdir, "name.txt"), "w") as f:
            f.write("edited\n")
        r = self.run_board(tdd_agent(), "--pull", test_cmd=None)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("uncommitted changes", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.workdir, "later.txt")))
        self.assertEqual(open(os.path.join(self.workdir, "name.txt")).read(), "edited\n")

    def test_an_unreachable_remote_does_not_stop_the_runner(self):
        self.ticket("TODO", "001-add.md")
        self.commit_here("other.txt", "x\n")
        self.git(self.workdir, "remote", "set-url", "origin", os.path.join(self.base, "gone.git"))
        r = self.run_board(tdd_agent(), "--pull", test_cmd=None)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("[pull failed:", r.stderr)
        self.assertTrue(os.path.exists(os.path.join(self.board, "Done", "001-add.md")))

    def test_no_pull_while_another_runner_is_working(self):
        self.push("later.txt", "x\n")
        with Board(self.board).in_use():
            r = self.run_board(tdd_agent(), "--pull", test_cmd=None)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.workdir, "later.txt")))

    def test_a_folder_that_is_not_a_repository_only_logs_it(self):
        shutil.rmtree(os.path.join(self.workdir, ".git"))
        self.ticket("TODO", "001-add.md")
        r = self.run_board(tdd_agent(), "--pull")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("not a git repository", r.stderr)

    @unittest.skipUnless(shutil.which("bwrap") and sys.platform == "linux", "needs bubblewrap on Linux")
    def test_the_agent_cannot_write_to_dot_git(self):
        self.push("tickets/TODO/001-add.md", "Add add().\n")
        attack = ("import os\n"
                  "for act in (lambda: open('.git/config', 'a').write('x'), lambda: os.rename('.git', 'g')):\n"
                  "    try:\n        act(); print('CHANGED')\n    except OSError:\n        print('REFUSED')\n")
        r = self.run_board(tdd_agent(testing_code=attack + WRITE_TEST), "--pull", yolo=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = [m["content"] for q in self.server.requests for m in q["messages"] if m["role"] == "tool"]
        self.assertEqual((out[0].count("REFUSED"), out[0].count("CHANGED")), (2, 0))
        self.assertIn("001-add: Doing done", self.git(self.workdir, "log", "--format=%s"))


class Providers(HarnessTest):
    def test_falls_back_when_the_first_provider_is_down(self):
        self.server = FakeServer(scripted(done("from the fallback")))
        r = subprocess.run([*HARNESS, "--url", "http://127.0.0.1:9", "--url", self.server.url,
                            "-C", self.workdir, "--yolo", "hi"], cwd=REPO, capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "from the fallback")
        self.assertIn("trying the next provider", r.stderr)

    def test_openrouter_requests_use_openrouter_parameters(self):
        self.server = FakeServer(scripted(done()))
        self.server.models = {"qwen/qwen4-35b-a3b:free": 131072}
        env = dict(os.environ, PYHARNESS_OPENROUTER_BASE=self.server.url + "/api/v1",
                   OPENROUTER_API_KEY="sk-test")
        r = subprocess.run([*HARNESS, "--url", "openrouter:qwen/qwen4-35b-a3b:free", "--reasoning", "xhigh",
                            "-C", self.workdir, "--yolo", "hi"], cwd=REPO, capture_output=True, text=True,
                           timeout=60, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ctx 131072", r.stderr)
        req, headers = self.server.requests[0], self.server.headers[0]
        self.assertEqual(req["model"], "qwen/qwen4-35b-a3b:free")
        self.assertEqual(req["reasoning"], {"effort": "high"})
        self.assertNotIn("chat_template_kwargs", req)
        self.assertNotIn("cache_prompt", req)
        self.assertIn("repetition_penalty", req)
        self.assertEqual(headers.get("Authorization"), "Bearer sk-test")

    def test_waits_out_a_rate_limit(self):
        def respond(req, server):
            if not server.state.get("limited"):
                server.state["limited"] = True
                return {"status": 429, "headers": {"Retry-After": "1"}}
            return done("after waiting")
        r = self.run_harness(respond)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "after waiting")
        self.assertIn("rate limited, waiting 1s", r.stderr)


if __name__ == "__main__":
    unittest.main()
