"""Behaviour tests: the harness runs as a subprocess against a fake llama-server.

They test through the command line on purpose, so the same tests can check
any version of the harness. Set HARNESS to the command to run, e.g.
    HARNESS="python3 old/pyharness.py" python3 -m unittest
The default runs the package from this repository.
"""
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from fake_server import FakeServer, call, is_summary_request, xml_call  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HARNESS = shlex.split(os.environ.get("HARNESS", f"{shlex.quote(sys.executable)} -m pyharness"))


def scripted(*replies):
    """respond() that plays the replies in order, repeating the last one."""
    def respond(req, server):
        i = server.state.get("i", 0)
        server.state["i"] = i + 1
        r = replies[min(i, len(replies) - 1)]
        return r(req) if callable(r) else r
    return respond


def done(text="done"):
    return {"content": text}


class HarnessTest(unittest.TestCase):
    def setUp(self):
        self.workdir = tempfile.mkdtemp()
        self.server = None

    def tearDown(self):
        if self.server:
            self.server.close()
        shutil.rmtree(self.workdir, ignore_errors=True)

    def run_harness(self, respond, *args, n_ctx=65536, task="do it", yolo=True):
        self.server = FakeServer(respond, n_ctx=n_ctx)
        cmd = [*HARNESS, "--url", self.server.url, "-C", self.workdir,
               *(["--yolo"] if yolo else []), *args, task]
        return subprocess.run(cmd, cwd=REPO, capture_output=True, text=True, timeout=60)

    def tool_messages(self, req):
        return [m for m in req["messages"] if m["role"] == "tool"]


class ToolCalls(HarnessTest):
    def test_native_call_runs_and_result_goes_back_as_tool_message(self):
        r = self.run_harness(scripted(
            {"reasoning_content": "Let me compute.", "tool_calls": [call("x = 41\nprint(x + 1)", "c1")]},
            done("the answer is 42")))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "the answer is 42")
        second = self.server.conversation_requests()[1]["messages"]
        self.assertEqual([m["role"] for m in second], ["system", "user", "assistant", "tool"])
        self.assertEqual(second[3]["tool_call_id"], "c1")
        self.assertEqual(second[3]["content"].strip(), "42")
        self.assertEqual(second[2]["reasoning_content"], "Let me compute.")  # thinking is sent back

    def test_variables_persist_between_calls(self):
        r = self.run_harness(scripted(
            {"tool_calls": [call("a = [1, 2]")]}, {"tool_calls": [call("a.append(3); print(a)")]}, done()))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("[1, 2, 3]", self.tool_messages(self.server.requests[-1])[-1]["content"])

    def test_xml_fallback_and_think_tags_in_content(self):
        r = self.run_harness(scripted(
            {"content": "<think>pondering</think>Checking.\n" + xml_call("print('a\"b')")},
            done()))
        self.assertEqual(r.returncode, 0, r.stderr)
        last = self.server.requests[-1]["messages"]
        self.assertEqual(last[2]["reasoning_content"], "pondering")
        self.assertEqual(last[2]["content"], "Checking.")
        self.assertEqual(last[2]["tool_calls"][0]["function"]["name"], "python")
        self.assertEqual(last[3]["content"].strip(), 'a"b')
        self.assertNotIn("<tool_call>", r.stderr)  # the raw XML is never shown

    def test_unknown_tool_gets_an_explanation(self):
        bad = {"id": "b1", "type": "function", "function": {"name": "grep", "arguments": "{}"}}
        r = self.run_harness(scripted({"tool_calls": [bad]}, done()))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("the only tool is python", self.tool_messages(self.server.requests[-1])[0]["content"])


class Input(HarnessTest):
    def test_undecodable_input_bytes_are_replaced_not_sent_as_surrogates(self):
        self.server = FakeServer(scripted(done()))
        task = b"half a char: \xc3 end"      # e.g. a terminal that deleted one byte of "\xc3\xa4"
        r = subprocess.run([*HARNESS, "--url", self.server.url, "-C", self.workdir, "--yolo", task],
                           cwd=REPO, capture_output=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.server.requests[0]["messages"][1]["content"], "half a char: \ufffd end")


class Outputs(HarnessTest):
    def test_long_output_is_cut_with_marker_and_kept_in__out(self):
        r = self.run_harness(scripted(
            {"tool_calls": [call("print('A' * 3000 + 'MID' + 'B' * 3000)")]},
            {"tool_calls": [call("print(len(_out), _out.index('MID'))")]},
            done()))
        self.assertEqual(r.returncode, 0, r.stderr)
        first, second = self.tool_messages(self.server.requests[-1])
        self.assertIn("chars cut; the full output is in _out", first["content"])
        self.assertLess(len(first["content"]), 4300)
        self.assertEqual(second["content"].strip(), "6004 3000")

    def test_exception_gets_error_line_and_short_traceback(self):
        r = self.run_harness(scripted({"tool_calls": [call("1/0")]}, done()))
        self.assertEqual(r.returncode, 0, r.stderr)
        out = self.tool_messages(self.server.requests[-1])[0]["content"]
        self.assertTrue(out.startswith("[error: ZeroDivisionError]"), out)
        self.assertIn('File "<cell>"', out)
        self.assertNotIn('File "<string>"', out)  # the worker's own frame is hidden

    def test_subprocess_output_is_captured(self):
        r = self.run_harness(scripted(
            {"tool_calls": [call("import subprocess; subprocess.run(['echo', 'from child'])")]}, done()))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("from child", self.tool_messages(self.server.requests[-1])[0]["content"])

    def test_cut_off_reply_asks_for_a_shorter_one(self):
        r = self.run_harness(scripted({"content": "rambling", "finish_reason": "length"}, done()))
        self.assertEqual(r.returncode, 0, r.stderr)
        last = self.server.requests[-1]["messages"][-1]
        self.assertEqual(last["role"], "user")
        self.assertIn("cut off", last["content"])


class Requests(HarnessTest):
    def test_effort_and_sampling(self):
        self.run_harness(scripted(done()), "--reasoning", "xhigh", "--max-out", "4096")
        req = self.server.requests[0]
        self.assertEqual(req["chat_template_kwargs"], {"reasoning_effort": "xhigh"})
        self.assertEqual((req["temperature"], req["top_p"], req["top_k"]), (1.0, 0.95, 20))
        self.assertEqual(req["max_tokens"], 4096)
        self.assertEqual(req["tools"][0]["function"]["name"], "python")
        self.assertTrue(req["stream"])

    def test_effort_off_disables_thinking(self):
        self.run_harness(scripted(done()), "--reasoning", "off")
        req = self.server.requests[0]
        self.assertEqual(req["chat_template_kwargs"], {"enable_thinking": False})
        self.assertEqual((req["temperature"], req["presence_penalty"]), (0.7, 1.5))

    def test_system_prompt_mentions_max_out_and_notes(self):
        self.run_harness(scripted(done()), "--max-out", "5000")
        system = self.server.requests[0]["messages"][0]["content"]
        self.assertIn("5000 tokens", system)
        self.assertIn("NOTES.md", system)

    def test_max_steps_forces_a_final_answer(self):
        r = self.run_harness(scripted(lambda req: done("forced summary") if req.get("tool_choice") == "none"
                                      else {"tool_calls": [call("print(1)")]}),
                             "--max-steps", "2")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertEqual(r.stdout.strip(), "forced summary")
        self.assertEqual(self.server.requests[-1]["tool_choice"], "none")


def growing_steps(req, server):
    """14 steps whose prompt size follows the conversation, like a real server."""
    if is_summary_request(req):
        return {"content": "## Goal\ng\n## Done\nd\n## Facts\nf\n## Interpreter state\ns\n## Next\nn"}
    n = server.state["steps"] = server.state.get("steps", 0) + 1
    if n > 14:
        return done()
    code = "counter = 1" if n == 1 else "print('z' * 900)"
    return {"tool_calls": [call(code, f"c{n}")], "prompt_tokens": len(json.dumps(req["messages"])) // 3}


class Compression(HarnessTest):
    def test_warns_then_compresses_keeping_task_and_roles(self):
        r = self.run_harness(growing_steps, "--max-out", "1000", n_ctx=7000, task="count things")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("[warned:", r.stderr)
        self.assertIn("[compressed", r.stderr)
        msgs = self.server.conversation_requests()[-1]["messages"]
        self.assertEqual(msgs[1], {"role": "user", "content": "count things"})   # pinned word for word
        self.assertEqual(msgs[2]["role"], "assistant")
        self.assertTrue(msgs[3]["content"].startswith("Summary of the work so far"))
        roles = [m["role"] for m in msgs]
        for a, b in zip(roles, roles[1:]):           # no two user turns in a row
            self.assertFalse(a == b == "user", roles)
        warned = [m for req in self.server.conversation_requests() for m in req["messages"]
                  if "Context is filling up (~" in (m.get("content") or "")]
        self.assertTrue(warned)

    def test_summary_request_continues_the_conversation(self):
        # The summary request must start with exactly the previous request's
        # messages, with the same tools and template kwargs, so the cache matches.
        self.run_harness(growing_steps, "--max-out", "1000", n_ctx=7000)
        summary = self.server.summary_requests()[0]
        before = [r for r in self.server.requests[:self.server.requests.index(summary)]][-1]
        n = len(before["messages"])
        self.assertEqual(summary["messages"][:n], before["messages"])
        self.assertEqual(summary["chat_template_kwargs"], before["chat_template_kwargs"])
        self.assertEqual(summary["tools"], before["tools"])
        self.assertEqual(summary["tool_choice"], "none")

    def test_summary_request_names_the_kept_steps_and_real_state(self):
        self.run_harness(growing_steps, "--max-out", "1000", n_ctx=7000)
        ask = self.server.summary_requests()[0]["messages"][-1]["content"]
        self.assertIn("starting with the one that ran `print('z' * 900)`", ask)
        self.assertIn("don't list their work as still to do", ask)
        self.assertIn("counter: int = 1", ask)

    def test_agent_is_told_after_compression(self):
        self.run_harness(growing_steps, "--max-out", "1000", n_ctx=7000)
        told = [m for m in self.server.conversation_requests()[-1]["messages"]
                if m["role"] == "tool" and "[Context compressed:" in m["content"]]
        self.assertEqual(len(told), 1)

    def test_warnings_and_notices_are_logged(self):
        log = os.path.join(self.workdir, "run.jsonl")
        self.run_harness(growing_steps, "--max-out", "1000", "--log", log, n_ctx=7000)
        notes = [n for line in open(log) for n in json.loads(line).get("notes", [])]
        self.assertTrue(any(n.startswith("[Context is filling up") for n in notes), notes)
        self.assertTrue(any(n.startswith("[Context compressed") for n in notes), notes)

    def test_unusable_summary_falls_back_to_dropping(self):
        def respond(req, server):
            if is_summary_request(req):
                return {"content": "```python\nnot a summary\n```"}
            return growing_steps(req, server)
        r = self.run_harness(respond, "--max-out", "1000", n_ctx=7000)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("summary unusable", r.stderr)

    def test_refuses_a_context_too_small_for_max_out(self):
        r = self.run_harness(scripted(done()), "--max-out", "8192", n_ctx=32768)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("too small", r.stderr)


@unittest.skipUnless(shutil.which("bwrap") and sys.platform == "linux", "needs bubblewrap on Linux")
class Sandbox(HarnessTest):
    def test_only_the_working_folder_is_writable(self):
        code = ("import os\n"
                "for p in ['/etc/x', os.path.join(os.getcwd(), '..', 'escape'), 'inside.txt', '/tmp/t']:\n"
                "    try:\n        open(p, 'w').write('x'); print('WROTE', p)\n"
                "    except OSError as e:\n        print('BLOCKED', p)\n"
                "try:\n    import urllib.request; urllib.request.urlopen('http://example.com', timeout=3)\n"
                "    print('NET OPEN')\nexcept Exception:\n    print('NET BLOCKED')")
        r = self.run_harness(scripted({"tool_calls": [call(code)]}, done()), yolo=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = self.tool_messages(self.server.requests[-1])[0]["content"]
        self.assertIn("BLOCKED /etc/x", out)
        self.assertIn("escape", out.split("BLOCKED")[2])
        self.assertIn("WROTE inside.txt", out)
        self.assertIn("WROTE /tmp/t", out)
        self.assertIn("NET BLOCKED", out)
        self.assertTrue(os.path.exists(os.path.join(self.workdir, "inside.txt")))
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(self.workdir), "escape")))


if __name__ == "__main__":
    unittest.main()
