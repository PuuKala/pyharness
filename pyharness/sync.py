"""Exchanging commits (tickets, code, results) with the remote branch.

Pulling happens between tickets. Commits made here that aren't pushed yet are
rebased on top of what was pulled. Nothing is pulled while the folder
has uncommitted changes, which includes a ticket that is still in progress.
If the local commits don't apply on top of the new ones, everything is put
back as it was and tried again next time.

Pushing is separate and names the one branch it may push to. It never forces.
"""
import os
import subprocess

from .display import log

NETWORK_TIMEOUT = 120   # seconds


class Sync:
    def __init__(self, workdir, push_branch=None):
        self.workdir = workdir
        self.push_branch = push_branch
        self.said = {}
        # Checked once: a .git that shows up later may be the agent's own work.
        self.enabled = os.path.isdir(os.path.join(workdir, ".git"))
        if not self.enabled:
            log("[pull: off, the working folder is not a git repository]")

    def pull(self):
        """Fetch and take in new commits. Returns True if the folder changed. Never raises for git trouble."""
        if not self.enabled:
            return False
        try:
            return self._pull()
        except (OSError, subprocess.SubprocessError) as e:
            return self.say(f"failed: {e}")

    def push(self):
        """Push commits the remote branch doesn't have. Never raises for git trouble."""
        if not self.enabled or not self.push_branch:
            return
        try:
            self._push()
        except (OSError, subprocess.SubprocessError) as e:
            self.say(f"failed: {e}", "push")

    def _push(self):
        branch = self.push_branch
        current = self.git("symbolic-ref", "--short", "-q", "HEAD").stdout.strip()
        if current != branch:
            return self.say(f"refused: on {current or 'no branch'}, and only {branch} may be pushed", "push")
        remote = self.git("config", f"branch.{branch}.remote").stdout.strip() or "origin"
        ahead = self.git("rev-list", "--count", f"refs/remotes/{remote}/{branch}..HEAD")
        if ahead.returncode == 0 and ahead.stdout.strip() == "0":
            self.said.pop("push", None)
            return None
        ref = f"refs/heads/{branch}"
        p = self.git("push", "-q", "--no-verify", "--recurse-submodules=no", remote, f"{ref}:{ref}",
                     timeout=NETWORK_TIMEOUT)
        if p.returncode:
            return self.say(f"failed, will try again: {self.error(p)}", "push")
        self.said.pop("push", None)
        log(f"[pushed to {remote}/{branch}]")

    def _pull(self):
        git_dir = os.path.join(self.workdir, ".git")
        if any(os.path.exists(os.path.join(git_dir, d)) for d in ("rebase-merge", "rebase-apply", "MERGE_HEAD")):
            return self.say("skipped: a rebase or merge is unfinished; finish or abort it by hand")
        status = self.git("status", "--porcelain", "--ignore-submodules=all")
        if status.returncode:
            return self.say(f"failed: {self.error(status)}")
        if status.stdout.strip():
            return self.say("waiting: the folder has uncommitted changes")
        if self.git("rev-parse", "--abbrev-ref", "@{upstream}").returncode:
            return self.say("skipped: the current branch has no remote branch to pull from")
        fetch = self.git("fetch", "-q", "--no-recurse-submodules", timeout=NETWORK_TIMEOUT)
        if fetch.returncode:
            return self.say(f"failed: {self.error(fetch)}")
        new = self.git("rev-list", "--count", "HEAD..@{upstream}")
        if new.returncode:
            return self.say(f"failed: {self.error(new)}")
        if new.stdout.strip() == "0":
            self.said.pop("pull", None)
            return False
        rebase = self.git("rebase", "-q", "@{upstream}")
        if rebase.returncode:
            self.git("rebase", "--abort")
            return self.say(f"failed: the commits made here conflict with the new ones; "
                            f"merge them by hand: {self.error(rebase)}")
        self.said.pop("pull", None)
        log(f"[pull: {new.stdout.strip()} new commit(s)]")
        return True

    def git(self, *args, timeout=None):
        return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-C", self.workdir, *args],
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                              timeout=timeout, env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"})

    @staticmethod
    def error(p):
        return " ".join((p.stderr or p.stdout).split())[:300]

    def say(self, message, what="pull"):
        """Log a problem once, not on every poll. Returns False: nothing was done."""
        if message != self.said.get(what):
            log(f"[{what} {message}]")
            self.said[what] = message
        return False
