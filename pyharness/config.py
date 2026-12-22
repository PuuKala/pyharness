"""All settings in one place: command-line values plus the tuning constants."""
from __future__ import annotations

from dataclasses import dataclass, field

EFFORTS = ("off", "low", "high", "xhigh")


@dataclass
class Config:
    # From the command line
    urls: list = field(default_factory=lambda: ["http://127.0.0.1:8080"])   # providers, in order
    workdir: str = "."
    yolo: bool = False              # no sandbox
    effort: str = "low"             # one of EFFORTS
    max_out: int = 8192             # tokens per reply, thinking included; also the summary cap
    max_steps: int | None = None    # tool-call turns per task; None = no limit
    ctx: int | None = None          # context size; None = ask the server
    template_kwargs: dict = field(default_factory=dict)   # extra chat_template_kwargs
    log_path: str | None = None     # JSON-lines transcript

    # Tool output
    output_chars: int = 4000        # chars of one tool output shown to the model
    cell_timeout: int = 120         # seconds per code run

    # Context budget, in units of max_out (M):
    #   warn when less than warn_at*M is left, compress warn_steps later,
    #   or at once when less than compress_at*M is left.
    warn_at: int = 4
    compress_at: int = 2
    warn_steps: int = 2

    # Compression
    tail_steps: int = 4             # recent steps kept verbatim...
    tail_share: float = 0.15        # ...within this share of the context
    min_ctx_factor: int = 6         # refuse to run if ctx < this * max_out

    # Ticket runner (--board)
    board: str | None = None        # ticket folder, relative to workdir
    test_file: str = "pyharness.test"   # in workdir: the project's own test command, a shell snippet
    test_timeout: int = 600         # seconds
    retries: int = 3                # attempts per stage before a ticket goes to Failed
    git: bool = True                # commit after each finished stage, if workdir is a git repo
    pull: bool = False              # pull new commits between tickets; .git is then read-only for the agent
    push: str | None = None         # the one branch the runner may push its commits to
    runner_id: str = ""             # shown in locks and ticket logs
    poll: int = 60                  # seconds between looks at an empty board
    once: bool = False              # stop when no ticket is left instead of waiting
