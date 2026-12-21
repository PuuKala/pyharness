# pyharness

A small agent runner for local models served by [llama.cpp](https://github.com/ggml-org/llama.cpp)'s `llama-server`. The model gets one tool, a persistent Python interpreter, and works in one folder until the task is done.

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

Headless exit codes: `0` done, `2` the `--max-steps` limit was hit, `1` error.

In chat, `/xhigh <message>` (or `/off`, `/low`, `/high`) runs one turn at another reasoning effort. Ctrl-C interrupts the current turn.

## Options

| Option | Default | |
|---|---|---|
| `--url` | `$LLAMA_URL` or `http://127.0.0.1:8080` | llama-server address |
| `-C`, `--dir` | current folder | the folder the agent works in |
| `--reasoning` | `low` | `off`, `low`, `high` or `xhigh` |
| `--max-out` | `8192` | max tokens per reply, thinking included; also the summary's size limit |
| `--max-steps` | no limit | stop after this many tool-call turns |
| `--ctx` | asked from the server | context size in tokens |
| `--yolo` | off | no sandbox |
| `--template-kwargs` | | extra JSON passed as `chat_template_kwargs` |
| `--log` | | append the full transcript as JSON lines, including warnings, notices and summaries |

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
tests/
  fake_server.py   a scripted stand-in for llama-server
  test_harness.py  behaviour tests, run through the command line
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
- A `llama-server` with a chat template that supports tools (`--jinja`, the default in current builds).
