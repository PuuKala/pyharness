"""Command line: `python3 -m pyharness` or `python3 pyharness.pyz`.

With a task (as an argument, or piped on stdin) it runs headless; without one
it starts a chat. Exit code: 0 done, 2 --max-steps hit, 1 error.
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
    p = argparse.ArgumentParser(prog="pyharness",
                                description="Python-only agent runner for llama-server")
    p.add_argument("task", nargs="?", help="task to run headless (or pipe it on stdin); omit for chat")
    p.add_argument("--url", default=os.environ.get("LLAMA_URL", Config.url),
                   help="llama-server address (default: $LLAMA_URL or %(default)s)")
    p.add_argument("-C", "--dir", default=".", help="working folder (default: current)")
    p.add_argument("--yolo", action="store_true", help="no sandbox: full filesystem and network")
    p.add_argument("--reasoning", choices=EFFORTS, default=Config.effort, help="reasoning effort (default low)")
    p.add_argument("--max-out", type=int, default=Config.max_out,
                   help="max tokens per reply, thinking included; also the summary cap (default %(default)s)")
    p.add_argument("--max-steps", type=int, help="stop after this many tool-call turns (default: no limit)")
    p.add_argument("--ctx", type=int, help="context size in tokens (default: ask the server)")
    p.add_argument("--template-kwargs", help="extra JSON for chat_template_kwargs")
    p.add_argument("--log", help="append the transcript as JSON lines to this file")
    a = p.parse_args(argv)
    config = Config(url=a.url, workdir=a.dir, yolo=a.yolo, effort=a.reasoning, max_out=a.max_out,
                    max_steps=a.max_steps, ctx=a.ctx, log_path=a.log,
                    template_kwargs=json.loads(a.template_kwargs) if a.template_kwargs else {})
    return config, a.task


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
    config, task = parse_args(argv)
    task = task or ("" if sys.stdin.isatty() else sys.stdin.read().strip())
    if task:
        headless(config, task)
    else:
        chat(config)


if __name__ == "__main__":
    main()
