"""The interpreter process. It runs inside the sandbox and is not imported by the
package: sandbox.py reads this file and starts it with `python -c`.

Protocol: one JSON request per line on stdin, one JSON answer per line.
  {"code": "..."}   run code  -> {"out": "...", "error": "ValueError" or null}
  {"state": true}   list what the code has defined -> {"out": "name: type = value\\n..."}

Answers go to a private copy of the original stdout. While code runs, fds 1
and 2 point at a temp file, so everything it prints, child processes
included, is captured and can't corrupt the protocol.
"""
import json
import os
import sys
import tempfile
import traceback

proto = os.fdopen(os.dup(1), "w")
ns = {"__name__": "__main__"}   # the agent's variables live here


def run_cell(code):
    """Run code in `ns`, capturing all output. Returns (output, error name or None)."""
    error = None
    with tempfile.TemporaryFile() as cap:
        sys.stdout.flush()
        sys.stderr.flush()
        saved = os.dup(1), os.dup(2)
        os.dup2(cap.fileno(), 1)
        os.dup2(cap.fileno(), 2)
        try:
            try:
                value = eval(compile(code, "<cell>", "eval"), ns)   # a bare expression: echo it
                if value is not None:
                    print(repr(value))
            except SyntaxError:
                exec(compile(code, "<cell>", "exec"), ns)
        except BaseException as e:
            error = type(e).__name__
            # Skip this function's frame so the traceback starts at the agent's code.
            traceback.print_exception(type(e), e, e.__traceback__.tb_next)
        finally:
            sys.stdout.flush()
            sys.stderr.flush()
            os.dup2(saved[0], 1)
            os.dup2(saved[1], 2)
            os.close(saved[0])
            os.close(saved[1])
        cap.seek(0)
        return cap.read().decode("utf-8", "replace"), error


def state():
    """What the agent has defined, one per line, for the summariser."""
    rows = []
    for name, value in ns.items():
        if name.startswith("_"):
            continue
        kind = type(value).__name__
        if kind == "module":
            alias = "" if name == value.__name__.split(".")[-1] else f" as {name}"
            rows.append(f"import {value.__name__}{alias}")
        elif kind in ("function", "type"):
            rows.append(f"{name}: {kind}")
        else:
            rows.append(f"{name}: {kind} = {repr(value)[:60]}")
    return "\n".join(rows)


def answer(**fields):
    proto.write(json.dumps(fields) + "\n")
    proto.flush()


for line in sys.stdin:
    request = json.loads(line)
    if request.get("state"):
        answer(out=state())
        continue
    out, error = run_cell(request["code"])
    ns["_out"] = out   # the full output, for the next call to read
    answer(out=out, error=error)
