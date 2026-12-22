"""Command line: `python3 -m pyharness` or `python3 pyharness.pyz`.

With a task (as an argument, or piped on stdin) it runs headless; without one
it starts a chat; with --board it works through a ticket board until stopped.
Exit code: 0 done, 2 --max-steps hit, 1 error.
"""
import argparse
import importlib
import json
import os
import sys

from .agent import Agent
from .config import EFFORTS, Config
from .display import log


def parse_args(argv=None):
    p = argparse.ArgumentParser(prog="pyharness", fromfile_prefix_chars="@",
                                description="Python-only agent runner for llama-server",
                                epilog="@FILE reads arguments from FILE, one per line (used by the systemd unit).")
    p.add_argument("task", nargs="?", help="task to run headless (or pipe it on stdin); omit for chat")
    p.add_argument("--url", action="append",
                   help="a model provider: a llama-server address, or openrouter:<model id> (key from "
                        "$OPENROUTER_API_KEY). Repeat for fallbacks, tried in order. "
                        "Default: $LLAMA_URL or http://127.0.0.1:8080")
    p.add_argument("-C", "--dir", default=".", help="working folder (default: current)")
    p.add_argument("--yolo", action="store_true", help="no sandbox: full filesystem and network")
    p.add_argument("--reasoning", choices=EFFORTS, default=Config.effort, help="reasoning effort (default low)")
    p.add_argument("--max-out", type=int, default=Config.max_out,
                   help="max tokens per reply, thinking included; also the summary cap (default %(default)s)")
    p.add_argument("--max-steps", type=int, help="stop after this many tool-call turns (default: no limit)")
    p.add_argument("--ctx", type=int, help="context size in tokens (default: ask the server)")
    p.add_argument("--template-kwargs", help="extra JSON for chat_template_kwargs")
    p.add_argument("--log", help="append the transcript as JSON lines to this file")
    r = p.add_argument_group("ticket runner")
    r.add_argument("--board", help="work through the ticket board in this folder (inside -C) until stopped")
    r.add_argument("--status", action="store_true", help="show the board and who works on what, then exit")
    r.add_argument("--retries", type=int, default=Config.retries,
                   help="failed attempts per stage before a ticket goes to Failed (default %(default)s)")
    r.add_argument("--no-git", action="store_true", help="don't commit after each stage")
    r.add_argument("--pull", action="store_true",
                   help="pull new commits between tickets")
    r.add_argument("--push", metavar="BRANCH",
                   help="push the runner's commits, only while on BRANCH and only to it (needs --pull)")
    r.add_argument("--runner-id", default="", help="name in locks and ticket logs (default: host-pid)")
    r.add_argument("--poll", type=int, default=Config.poll,
                   help="seconds to wait when the board is empty or no model answers (default %(default)s)")
    r.add_argument("--once", action="store_true", help="stop when no ticket is left instead of waiting")
    a = p.parse_args(argv)
    if a.pull and a.no_git:
        p.error("--pull can't be combined with --no-git")
    if a.push and not a.pull:
        p.error("--push needs --pull")
    urls = a.url or [os.environ.get("LLAMA_URL", "http://127.0.0.1:8080")]
    config = Config(urls=urls, workdir=a.dir, board=a.board, retries=a.retries,
                    git=not a.no_git, pull=a.pull, push=a.push, runner_id=a.runner_id, poll=a.poll, once=a.once, yolo=a.yolo, effort=a.reasoning, max_out=a.max_out,
                    max_steps=a.max_steps, ctx=a.ctx, log_path=a.log,
                    template_kwargs=json.loads(a.template_kwargs) if a.template_kwargs else {})
    return config, a.task, a.status


def headless(config, task):
    try:
        finished = Agent(config).run_task(task, pin=True)
    except Exception as e:
        log(f"error: {e}")
        sys.exit(1)
    sys.exit(0 if finished else 2)


def chat(config):
    try:   # line editing for input(): backspace then removes whole characters, not bytes
        importlib.import_module("readline")
    except ImportError:
        pass
    agent = Agent(config, interactive=True)
    while True:
        try:
            message = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if not message:
            continue
        effort = None                       # "/xhigh <message>": one turn at another effort
        word, _, rest = message.partition(" ")
        if word[:1] == "/" and word[1:] in EFFORTS and rest:
            effort, message = word[1:], rest
        try:
            agent.run_task(message, effort=effort)
        except KeyboardInterrupt:
            log("[interrupted]")
        except Exception as e:              # e.g. the server went away: keep the chat open
            log(f"error: {e}")


def main(argv=None):
    config, task, status = parse_args(argv)
    if config.board:
        board_root = os.path.join(config.workdir, config.board)
        if status:
            from .board import Board
            print(Board(board_root).status())
            return
        from .runner import Runner
        try:
            Runner(config).run()
        except KeyboardInterrupt:
            log("[runner stopped]")
        return
    task = task or ("" if sys.stdin.isatty() else sys.stdin.read().strip())
    if task:
        headless(config, task)
    else:
        chat(config)


if __name__ == "__main__":
    main()
