# pyharness - quick and dirty vibecode for harness in edge devices

A small agent runner for local models served by [llama.cpp](https://github.com/ggml-org/llama.cpp)'s `llama-server`, with [OpenRouter](https://openrouter.ai) as an optional fallback. The model gets one tool, a persistent Python interpreter, and works in one folder until the task is done. It can also run in the background as a systemd service, working through a folder of tickets; see [Installing it as a service](#installing-it-as-a-service).

It is built for small machines and long unattended runs: no dependencies beyond Python's standard library, a system prompt of a few hundred tokens, a sandbox by default, and context management that keeps a 64k-token window usable for long tasks.

It was developed against Qwen4-35B-A3B and uses its native tool-call format, its reasoning-effort levels and its recommended sampling. Other models with an OpenAI-style tool-calling template should work too.

## Quick start

```bash
sudo apt install bubblewrap                   # for the sandbox (Linux only)
python3 build.py                              # makes dist/pyharness.pyz
python3 dist/pyharness.pyz --url http://192.168.1.10:8080 -C ~/project "Add tests for utils.py and make them pass"
```

`pyharness.pyz` is a single file: copy it to any Linux machine with Python 3.9 or later and run it. From a checkout, `python3 -m pyharness` does the same.

## Modes

| | How | Where output goes |
|---|---|---|
| **Headless** | a task as an argument, or piped on stdin | progress streams to stderr, the final answer to stdout |
| **Chat** | no task | everything streams to the terminal; type messages at `>` |
| **Ticket runner** | `--board <folder>` | works through the ticket board until stopped; see below |

Headless exit codes: `0` done, `2` the `--max-steps` limit was hit, `1` error.

In chat, `/xhigh <message>` (or `/off`, `/low`, `/high`) runs one turn at another reasoning effort. Ctrl-C interrupts the current turn.

## Options

| Option | Default | |
|---|---|---|
| `--url` | `$LLAMA_URL` or `http://127.0.0.1:8080` | a model provider; repeat for fallbacks (see Providers) |
| `-C`, `--dir` | current folder | the folder the agent works in |
| `--reasoning` | `low` | `off`, `low`, `high` or `xhigh` |
| `--max-out` | `8192` | max tokens per reply, thinking included; also the summary's size limit |
| `--max-steps` | no limit | stop after this many tool-call turns |
| `--ctx` | asked from the server | context size in tokens |
| `--yolo` | off | no sandbox |
| `--template-kwargs` | | extra JSON passed as `chat_template_kwargs` |
| `--log` | | append the full transcript as JSON lines, including warnings, notices and summaries |

Arguments can also come from a file, one per line: `pyharness.pyz @runner.args`.

## Providers

`--url` takes a llama-server address or `openrouter:<model id>`, with the key in `$OPENROUTER_API_KEY`. Give several and each request goes to the first one that answers:

```bash
export OPENROUTER_API_KEY=sk-or-...
python3 pyharness.pyz --url http://192.168.1.10:8080 --url openrouter:qwen/qwen4-35b-a3b:free "task"
```

- A provider that can't be reached is skipped for 5 minutes, then tried again, so work returns to the local server once it's back.
- A rate limit (HTTP 429) is waited out, using the server's `Retry-After`, for up to 15 minutes before moving on.
- If none answers, a headless task or chat turn fails with an error; the ticket runner pauses the ticket instead.
- For OpenRouter the request uses its own parameter names: `reasoning.effort` (`xhigh` becomes `high`, `off` disables reasoning), `repetition_penalty`, no llama.cpp template settings. The model must support tool calling.
- The context budget uses the smallest context among the providers.

OpenRouter's free models (ids ending in `:free`) allow 20 requests a minute and 50 a day, or 1,000 a day once you've bought $10 of credits; failed requests count too. Each agent step is one request, so 50 a day covers only a ticket or two: enough to bridge a short outage, not to replace the local server.

## Ticket runner

With `--board tickets`, pyharness works through a kanban board inside the working folder, test-first:

```
tickets/TODO/      new tickets: one Markdown file each, named so they sort in priority order (001-..., 002-...)
tickets/Testing/   tests being written for the ticket, before any implementation
tickets/Doing/     the implementation, until the tests pass
tickets/Done/
tickets/Failed/
```

A runner always finishes work in progress first: it picks from Doing, then Testing, then TODO, by file name within a stage.

**One stage, one attempt at a time.** Each attempt is a fresh agent with a fresh interpreter. It gets the ticket file, which also holds the agent's notes (under `## Notes`, which it maintains) and a `## Runner log` the runner appends after every attempt: when, which runner and model, the result, the agent's summary, and the end of the test output if the check failed. So the Doing stage knows what the Testing stage wrote, and a retry knows why the last attempt failed.

**When a stage is done.** The agent must end with `RESULT: done` (or `RESULT: failed: <reason>`). If the project has a test command, the runner also runs it in the sandbox: after Testing it must *fail* (the tests exist and nothing is implemented yet), after Doing it must *pass*. A stage that fails `--retries` times (default 3) sends the ticket to Failed. An attempt that couldn't reach any model doesn't count.

**Test command.** It belongs to the project, not to the runner: put it in a file named `pyharness.test` in the working folder and commit it with the code. The file is a shell snippet, so one line is enough:

```
cargo test --offline
```

Or `python3 -m pytest -q`, `godot --headless ...`, `make test`; several lines and `#` comments work too. Exit code 0 means the tests pass. The runner reads the file before each attempt, so edits need no restart, and an agent can't change the check of its own attempt. If the command can't be run at all (exit 126 or 127, e.g. a tool that isn't installed) the attempt fails with that reason. Without the file, the agent's `RESULT: done` is trusted and the ticket log says it wasn't checked.

**Git.** If the working folder is a git repository, the runner commits everything after each finished stage, e.g. `001-login: Testing done`. Git hooks are disabled for these commits, because the agent can write to `.git` and a hook would run outside the sandbox. `--no-git` turns this off.

**Working with a remote.** With `--pull`, the runner pulls the current branch before it looks for a ticket: every `--poll` seconds while idle, and between tickets. So a ticket committed to `TODO/` elsewhere and pushed gets picked up by itself. Its own unpushed commits are rebased on top of the new ones.

With `--push <branch>` as well, it pushes after each finished stage. It pushes only while that branch is checked out, only to the same branch on the remote, and never with force. Without `--push`, its commits stay local. Give the runner a branch of its own, commit tickets to that branch, and merge the results yourself.

- It doesn't pull while a ticket is in progress, while another runner is working, or while there are uncommitted changes.
- If a push is rejected because the remote has new commits, it is tried again after the next pull.
- If its commits conflict with the new ones, it puts everything back, logs it, keeps working on the tickets it has and tries again later. Resolve it by hand: `git pull --rebase`.
- `.git` is read-only for the agent, because the runner's git runs outside the sandbox with network access and your credentials, and would run commands named in `.git/config`. If several runners share the folder, give all of them `--pull`.
- The account needs its own access to the remote that works without a prompt, e.g. a deploy key (with write access for `--push`).

**Several runners.** A ticket is being worked on exactly while its lock file in `tickets/.locks/` is locked. Locks belong to the runner process, so a stopped or crashed runner frees its ticket at once, and the next runner resumes it from its stage. Any number of runners on one machine can share a board, e.g. one on the local model and one on OpenRouter. Note that they also share the working folder, so two tickets touching the same files can get in each other's way.

`--status` shows the board and who is working on what:

```
$ python3 pyharness.pyz -C ~/workspace --board tickets --status
TODO (2)
  003-export.md
  004-docs.md
Testing (0)
Doing (1)
  002-login.md   <- local pid 812 since 2026-12-21 21:04:11
...
```

## Installing it as a service

`deploy/` installs the ticket runner as a systemd service that starts at boot. It is meant for a Debian-based machine; on others, install bubblewrap and git yourself first.

**1. Build, and copy to the target machine** (skip the copy if you're on it):

```bash
python3 build.py
ssh user@machine mkdir -p pyharness-deploy
scp dist/pyharness.pyz deploy/* user@machine:pyharness-deploy/
```

**2. Install, on the target machine.** Give it the address of your llama-server:

```bash
cd pyharness-deploy        # or deploy/ in a checkout
sudo sh install.sh --url http://192.168.1.10:8080
```

| Option | Default | |
|---|---|---|
| `--url` | required the first time | the llama-server for the local runner |
| `--user` | `pyharness`, created if missing | the account the agent works as |
| `--dir` | `workspace` in that account's home | the folder the agent works in; **everything in it is handed over to that account** |

This installs bubblewrap and git if they're missing, and starts `pyharness@local`. A second service, `pyharness@cloud`, runs on OpenRouter and stays off until you add a key and enable it.

| What | Where |
|---|---|
| Program and scripts | `/opt/pyharness/` |
| Settings, one argument per line | `/etc/pyharness/local.args`, `/etc/pyharness/cloud.args` |
| OpenRouter key | `/etc/pyharness/cloud.env` (root only) |
| Guide for that machine | `/opt/README-pyharness.md` |

**3. Give the account access to your repository.** Create a key without a passphrase, since nobody is there to type it:

```bash
sudo -u pyharness -H ssh-keygen -t ed25519 -N '' -f /home/pyharness/.ssh/id_ed25519
sudo cat /home/pyharness/.ssh/id_ed25519.pub              # add this as a deploy key with write access
sudo -u pyharness -H git ls-remote git@example.com:me/project.git     # accept the host key
```

**4. Choose the project:**

```bash
sudo /opt/pyharness/switch-project.sh -t 'make test' git@example.com:me/project.git
```

This clones the project, creates the branch `ticket-runner-dev` (from `-b <branch>` or the default branch) or continues it, commits the ticket folders and the test command there, and pushes that branch. Run it again with another URL to switch projects: it **deletes the old project folder**, after asking if that holds unsaved or unpushed work. Files covered by `.gitignore` are deleted without asking.

Now commit tickets to `tickets/TODO/` on `ticket-runner-dev` and push. Follow the runner with:

```bash
journalctl -u pyharness@local -f
```

**Settings** are changed in `/etc/pyharness/`, followed by `sudo systemctl restart pyharness@local`. **To update**, repeat steps 1 and 2 without options; your settings are kept, but the unit file is replaced. **To check the setup**, run `sh smoke-test.sh` from the copied folder as the runner's account: it works through one small ticket with the real model in a throwaway folder.

A further runner is another `<name>.args` file and `systemctl enable --now pyharness@<name>`. Stopping a runner ends its current attempt; the ticket stays in its stage and is resumed later. The test command runs inside the sandbox, so whatever it needs (e.g. pytest) must be installed system-wide.

## How it works

**One tool.** `python(code)` runs code in an interpreter that keeps its variables between calls. Shell commands go through `subprocess`. Output over 4,000 characters is cut in the middle with a marker, and the full text stays in the variable `_out` for the next call. Exceptions get an `[error: Name]` line on top.

**Tool calls.** The tool is declared through the API, so the chat template presents it in the model's trained format and llama-server returns structured `tool_calls`. If the server leaves the call in the text instead, pyharness parses Qwen3-Coder-style XML (`<tool_call><function=python><parameter=code>…`) itself. Results go back as `tool` messages, and the model's thinking is sent back with each step.

**Sandbox.** By default the interpreter runs inside [bubblewrap](https://github.com/containers/bubblewrap): only the working folder and a private `/tmp` are writable, system folders are read-only, the rest of the disk (your home folder included) is hidden, and there is no network. `--yolo` runs without it.

**Context budget.** With M = `--max-out`:
- when less than 4×M of the context is left, the agent is told the older messages will be summarised in 2 steps and to save what it needs to `NOTES.md`;
- after those 2 steps, or at once if less than 2×M is left, one compression pass runs, so at least M is always free for the summary.

**Compression** keeps the system prompt and the headless task word for word, and the most recent steps verbatim (up to 4, within 15% of the context). Everything older becomes one running summary with fixed sections (Goal, Done, Facts, Interpreter state, Next), updated on each pass.

The model writes the summary as one more turn of the same conversation: the request is the conversation exactly as last sent, plus a summary instruction at the end. llama-server can then reuse its cache instead of processing the whole context again, which on slow hardware is the difference between minutes and half an hour. The instruction names the steps that will be kept, so they aren't summarised as unfinished work, and lists the interpreter's real variables for the Interpreter state section. If the summary comes back unusable, the old steps are dropped instead. On its next tool result the agent is told that compression just happened.

**NOTES.md.** The agent keeps notes in the working folder. They survive compression, and running the same task again after an interruption picks up from them.

## Layout

```
pyharness/
  __main__.py   command line: headless or chat
  config.py     all settings and tuning constants
  agent.py      the loop: ask the model, run tool calls, repeat
  client.py     llama-server requests, streaming, tool-call parsing
  display.py    progress lines and the live streaming view
  sandbox.py    the interpreter process and the bubblewrap command
  worker.py     the interpreter itself (runs inside the sandbox)
  context.py    the conversation, context budget and compression
  prompts.py    every text the model sees
  board.py      the ticket board: stage folders and locks
  runner.py     the ticket runner: stages, checks, retries, git
  sync.py       pulling and pushing (--pull, --push)
tests/
  fake_server.py   a scripted stand-in for llama-server
  test_harness.py  behaviour tests, run through the command line
  test_runner.py   ticket runner and provider tests
deploy/         installer, service, settings templates and project switcher
build.py        bundles the package into dist/pyharness.pyz
```

To change what the model is told, edit `prompts.py`. Tuning numbers are in `config.py`.

## Tests

```bash
python3 -m unittest discover -s tests
HARNESS="python3 dist/pyharness.pyz" python3 -m unittest discover -s tests   # test the built file
```

The tests run the harness as a subprocess against a fake server, so they need no model. The sandbox test runs only where bubblewrap is installed.

## Requirements

- Linux (the interpreter uses `select` on pipes, and the sandbox needs bubblewrap). WSL works.
- Python 3.9 or later.
- A `llama-server` with a chat template that supports tools (`--jinja`, the default in current builds), and/or an OpenRouter key.
