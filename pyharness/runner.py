"""The ticket runner: works through a board, one ticket at a time.

A ticket goes TODO -> Testing -> Doing -> Done, or to Failed. Each stage is
one or more attempts; an attempt is a fresh agent with a fresh interpreter,
given the ticket file (which carries its notes and the runner log from
earlier attempts and stages). An attempt succeeds when the agent ends with
"RESULT: done" and, if the project has a test command (a file named
pyharness.test in the working folder), that command fails after Testing and
passes after Doing. After `retries` failed attempts in one stage
the ticket goes to Failed.

If no model answers (local server down and fallbacks rate limited), the
attempt doesn't count: the ticket is released, stays in its stage, and the
runner waits before trying again.
"""
import os
import re
import socket
import subprocess
import time

from . import prompts
from .agent import Agent
from .board import Board
from .client import Client, ProviderError
from .display import log
from .sandbox import run_command
from .sync import Sync
from .util import cut

RESULT = re.compile(r"RESULT:\s*(done|failed)\b:?\s*(.*)", re.I)
NEXT_STAGE = {"Testing": "Doing", "Doing": "Done"}


class Runner:
    def __init__(self, config):
        self.config = config
        self.workdir = os.path.realpath(config.workdir)
        self.board = Board(os.path.join(self.workdir, config.board))
        self.id = config.runner_id or f"{socket.gethostname()}-{os.getpid()}"
        self.remote = Sync(self.workdir, config.push) if config.pull else None
        self.n_ctx = config.ctx or Client(config).context_size()

    def run(self):
        log(f"[runner {self.id} | board {self.board.root}]")
        while True:
            self.sync()
            with self.board.in_use():
                ticket = self.board.claim(self.id)
                paused = False
                if ticket is not None:
                    try:
                        paused = self.work(ticket)
                    finally:
                        ticket.release()
            if ticket is None and self.config.once:
                log("[board empty: nothing to do]")
                return
            if ticket is None or paused:
                if self.config.once:
                    return
                time.sleep(self.config.poll)

    def sync(self):
        """Pull, then push what is still unpushed, unless another runner is working in the folder."""
        if self.remote is None:
            return
        with self.board.idle() as free:
            if free:
                if self.remote.pull():
                    self.board.make_folders()
                self.remote.push()

    def work(self, ticket):
        """Take a ticket as far as it goes. Returns True if paused for lack of a model."""
        log(f"[{ticket.name}: picked up from {ticket.stage}]")
        if ticket.stage == "TODO":
            ticket.move("Testing")
            self.note(ticket, "picked up, moved to Testing")
        while ticket.stage in NEXT_STAGE:
            stage = ticket.stage
            failures = self.failures(ticket, stage)
            if failures >= self.config.retries:
                ticket.move("Failed")
                self.note(ticket, f"{stage} failed {failures} times, moved to Failed")
                self.commit(ticket, f"{stage} failed")
                return False
            outcome = self.attempt(ticket, stage, failures + 1)
            if outcome == "paused":
                return True
            if outcome == "done":
                ticket.move(NEXT_STAGE[stage])
                self.note(ticket, f"moved to {ticket.stage}")
                self.commit(ticket, f"{stage} done")
        log(f"[{ticket.name}: {ticket.stage}]")
        return False

    def attempt(self, ticket, stage, number):
        """One agent run on one stage. Returns "done", "failed" or "paused"."""
        log(f"[{ticket.name}: {stage}, attempt {number}]")
        rel = os.path.relpath(ticket.path, self.workdir)
        cmd = self.test_command()   # read before the agent runs, so it can't change its own check
        log(f"[test command: {cmd or f'none, no {self.config.test_file} in the project'}]")
        task = prompts.TICKET_TASK.format(
            stage=stage, path=rel, text=ticket.read(),
            instructions=prompts.STAGE_INSTRUCTIONS[stage],
            test_rule=prompts.TEST_RULE.format(cmd=cmd, expect=prompts.TEST_EXPECT[stage],
                                              file=self.config.test_file) if cmd else "")
        notes_rule = prompts.NOTES_RULE_TICKET.format(ticket=rel) + (prompts.NOTES_RULE_GIT if self.config.pull else "")
        agent = Agent(self.config, notes_rule=notes_rule, n_ctx=self.n_ctx)
        try:
            finished = agent.run_task(task, pin=True)
        except ProviderError as e:
            log(f"[{ticket.name}: paused, no model available: {e}]")
            self.note(ticket, f"{stage} attempt {number} paused: no model available")
            return "paused"
        finally:
            agent.close()

        answer = agent.last_answer
        found = RESULT.findall(answer)
        summary = cut(RESULT.sub("", answer).strip(), 1500)
        who = agent.last_provider
        if not finished:
            return self.fail(ticket, stage, number, who, "ran out of steps", summary)
        if not found:
            return self.fail(ticket, stage, number, who, "no RESULT line in the final answer", summary)
        verdict, reason = found[-1]
        if verdict.lower() == "failed":
            return self.fail(ticket, stage, number, who, f"agent gave up: {reason or 'no reason given'}", summary)
        if cmd:
            code, output = run_command(self.config, cmd, self.config.test_timeout)
            want_pass = stage == "Doing"
            if code is None:
                return self.fail(ticket, stage, number, who, f"test command timed out after "
                                 f"{self.config.test_timeout}s", summary, output)
            if code in (126, 127):   # the shell's codes for "can't run" and "not found": not a test result
                return self.fail(ticket, stage, number, who, f"the test command could not run (exit {code}); "
                                 f"check {self.config.test_file} and that its tools are installed", summary, output)
            if (code == 0) != want_pass:
                why = ("tests fail" if want_pass else "tests already pass, so they don't test anything new")
                return self.fail(ticket, stage, number, who, f"{why} (exit {code})", summary, output)
        self.note(ticket, f"{stage} attempt {number} done ({who}{'' if cmd else ', not checked: no test command'})",
                  summary)
        return "done"

    def test_command(self):
        """The project's test command, or None if it has none (no file, or only comments)."""
        try:
            with open(os.path.join(self.workdir, self.config.test_file), encoding="utf-8", errors="replace") as f:
                text = f.read().strip()
        except FileNotFoundError:
            return None
        return text if any(l.strip() and not l.strip().startswith("#") for l in text.splitlines()) else None

    def fail(self, ticket, stage, number, who, why, summary, output=""):
        log(f"[{ticket.name}: {stage} attempt {number} failed: {why}]")
        details = summary + (f"\n\nTest output (end):\n{cut(output.strip(), 1500)}" if output.strip() else "")
        self.note(ticket, f"{stage} attempt {number} failed ({who}): {why}", details)
        return "failed"

    # -- the ticket's runner log ------------------------------------------------

    LOG_HEADING = "\n\n## Runner log\n"

    def note(self, ticket, line, details=""):
        text = ticket.read()
        entry = f"- {time.strftime('%Y-%m-%d %H:%M')} [{self.id}] {line}\n"
        if details:
            entry += "".join(f"    {l}\n" for l in details.splitlines())
        ticket.append(("" if "## Runner log" in text else self.LOG_HEADING) + entry)

    @staticmethod
    def failures(ticket, stage):
        return len(re.findall(rf"\] {stage} attempt \d+ failed", ticket.read()))

    # -- git -------------------------------------------------------------------------

    def commit(self, ticket, what):
        """Commit everything, if the workspace is a git repo. Hooks are disabled:
        the agent can write to .git, and its hooks would run outside the sandbox."""
        if not self.config.git or not os.path.isdir(os.path.join(self.workdir, ".git")):
            return
        git = ["git", "-c", "core.hooksPath=/dev/null", "-C", self.workdir]
        message = f"{os.path.splitext(ticket.name)[0]}: {what}\n\nBy pyharness runner {self.id}."
        for _ in range(3):   # another runner may be committing at the same moment
            add = subprocess.run([*git, "add", "-A"], capture_output=True, text=True)
            done = add.returncode == 0 and subprocess.run(
                [*git, "commit", "-q", "--no-verify", "-m", message], capture_output=True, text=True)
            if done and (done.returncode == 0 or "nothing to commit" in done.stdout + done.stderr):
                if self.remote:
                    self.remote.push()
                return
            time.sleep(2)
        log(f"[git commit failed: {(done or add).stderr.strip()[:300]}]")
