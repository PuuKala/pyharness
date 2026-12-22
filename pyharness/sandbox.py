"""The python tool: a persistent interpreter process, sandboxed with bubblewrap."""
import json
import os
import pkgutil
import select
import shutil
import subprocess
import sys

from . import prompts
from .util import cut

# Read as data so it also works when the package runs from a .pyz archive.
WORKER_SOURCE = pkgutil.get_data(__package__, "worker.py").decode()


def sandbox_command(workdir, python, protect_git=False):
    """bwrap arguments: only `workdir` and a private /tmp are writable, system
    folders are read-only, everything else is hidden, and there is no network.
    protect_git makes .git read-only: its config can name commands, and the
    runner's own git, outside the sandbox, would run them."""
    if not shutil.which("bwrap"):
        sys.exit("bwrap not found. Install bubblewrap (apt install bubblewrap) or run with --yolo.")
    cmd = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session",
           "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    for path in ["/usr", "/etc", "/bin", "/sbin", "/lib", "/lib64", "/lib32"]:
        if os.path.islink(path):          # merged-/usr systems: /bin -> usr/bin
            cmd += ["--symlink", os.readlink(path), path]
        elif os.path.isdir(path):
            cmd += ["--ro-bind", path, path]
    prefix = os.path.realpath(sys.base_prefix)   # a Python installed outside /usr
    if not prefix.startswith("/usr"):
        cmd += ["--ro-bind", prefix, prefix]
    cmd += ["--bind", workdir, workdir]
    git_dir = os.path.join(workdir, ".git")
    if protect_git and os.path.isdir(git_dir):
        cmd += ["--ro-bind", git_dir, git_dir]
    cmd += ["--chdir", workdir,
            "--setenv", "HOME", workdir, "--setenv", "TMPDIR", "/tmp",
            "--remount-ro", "/"]   # writes elsewhere fail instead of vanishing into the sandbox
    return cmd


def run_command(config, command, timeout):
    """Run a shell command in the working folder, sandboxed unless --yolo.
    Returns (exit code, output); exit code None means it timed out."""
    workdir = os.path.realpath(config.workdir)
    cmd = ["sh", "-c", command]
    if not config.yolo:
        cmd = sandbox_command(workdir, os.path.realpath(sys.executable), config.pull) + cmd
    try:
        p = subprocess.run(cmd, cwd=workdir, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           stdin=subprocess.DEVNULL, timeout=timeout)
        return p.returncode, p.stdout.decode("utf-8", "replace")
    except subprocess.TimeoutExpired as e:
        return None, (e.stdout or b"").decode("utf-8", "replace")


class Interpreter:
    def __init__(self, config):
        self.workdir = os.path.realpath(config.workdir)
        self.yolo = config.yolo
        self.protect_git = config.pull
        self.output_chars = config.output_chars
        self.timeout = config.cell_timeout
        self.start()

    def start(self):
        python = os.path.realpath(sys.executable)
        cmd = [python, "-u", "-c", WORKER_SOURCE]
        if not self.yolo:
            cmd = sandbox_command(self.workdir, python, self.protect_git) + cmd
        self.proc = subprocess.Popen(cmd, cwd=self.workdir, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, text=True)

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()

    def restart(self):
        self.proc.kill()
        self.proc.wait()
        self.start()

    def run(self, code):
        """Run code; returns its output as the model should see it."""
        answer = self._ask({"code": code}, self.timeout)
        out = cut(answer["out"], self.output_chars, prompts.OUTPUT_CUT) or prompts.NO_OUTPUT
        if answer.get("error"):
            out = prompts.ERROR_LINE.format(name=answer["error"]) + out
        return out

    def state(self):
        """What the code has defined, as text; empty if it can't be had."""
        try:
            return self._ask({"state": True}, 10)["out"]
        except Exception:
            return ""

    def _ask(self, request, timeout):
        if self.proc.poll() is not None:
            self.start()
        self.proc.stdin.write(json.dumps(request) + "\n")
        self.proc.stdin.flush()
        try:
            ready, _, _ = select.select([self.proc.stdout], [], [], timeout)
        except KeyboardInterrupt:   # the code may still be running: start fresh
            self.restart()
            raise
        if not ready:
            self.restart()
            return {"out": prompts.TIMED_OUT.format(s=timeout), "error": "Timeout"}
        line = self.proc.stdout.readline()
        if not line:
            self.start()
            return {"out": prompts.CRASHED, "error": "Crash"}
        return json.loads(line)
