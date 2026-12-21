"""A scripted stand-in for llama-server, for tests.

A test gives FakeServer a `respond(request, server)` function. It is called
for every chat request with the parsed JSON body and returns a dict:

    {"content": str, "reasoning_content": str, "tool_calls": [...],
     "finish_reason": "stop", "prompt_tokens": int}

Missing keys get defaults. Streaming requests are answered as SSE in small
pieces, the way llama-server sends them; others as one JSON response.
{"status": 429, "headers": {...}} answers with that HTTP error instead.
Every request body is kept in `server.requests`, its headers in `server.headers`.
GET .../props answers like llama-server, GET .../models like OpenRouter.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def call(code, call_id=None):
    """A native tool call for the python tool."""
    return {"id": call_id or f"call{abs(hash(code)) % 10**8}", "type": "function",
            "function": {"name": "python", "arguments": json.dumps({"code": code})}}


def xml_call(code):
    """The same call written as Qwen3-Coder XML text, for the fallback parser."""
    return f"<tool_call>\n<function=python>\n<parameter=code>\n{code}\n</parameter>\n</function>\n</tool_call>"


def chunks(reply):
    """Split a reply into SSE chunks like llama-server's stream."""
    for key in ("reasoning_content", "content"):
        text = reply.get(key) or ""
        for i in range(0, len(text), 7):
            yield {"choices": [{"delta": {key: text[i:i + 7]}}]}
    for n, c in enumerate(reply.get("tool_calls") or []):
        args = c["function"]["arguments"]
        yield {"choices": [{"delta": {"tool_calls": [{"index": n, "id": c["id"], "type": "function",
                "function": {"name": c["function"]["name"], "arguments": args[:10]}}]}}]}
        for i in range(10, len(args), 9):
            yield {"choices": [{"delta": {"tool_calls": [{"index": n, "function": {"arguments": args[i:i + 9]}}]}}]}
    yield {"choices": [{"delta": {}, "finish_reason": reply.get("finish_reason", "stop")}]}
    yield {"choices": [], "usage": usage(reply)}


def usage(reply):
    return {"prompt_tokens": reply.get("prompt_tokens", 100), "completion_tokens": reply.get("completion_tokens", 20)}


class FakeServer:
    def __init__(self, respond, n_ctx=65536):
        self.respond, self.n_ctx, self.requests, self.headers = respond, n_ctx, [], []
        self.models = {}  # OpenRouter-style model id -> context_length
        self.state = {}   # free for the test's respond function
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path.endswith("/models"):
                    body = json.dumps({"data": [{"id": k, "context_length": v}
                                                for k, v in server.models.items()]}).encode()
                else:
                    body = json.dumps({"default_generation_settings": {"n_ctx": server.n_ctx}}).encode()
                self.send_response(200); self.end_headers(); self.wfile.write(body)

            def do_POST(self):
                req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                server.requests.append(req)
                server.headers.append(dict(self.headers))
                reply = server.respond(req, server)
                if reply.get("status"):
                    self.send_response(reply["status"])
                    for k, v in (reply.get("headers") or {}).items():
                        self.send_header(k, v)
                    self.end_headers()
                    self.wfile.write(b'{"error": {"message": "fake error"}}')
                    return
                if req.get("stream"):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    for c in chunks(reply):
                        self.wfile.write(f"data: {json.dumps(c)}\n\n".encode())
                    self.wfile.write(b"data: [DONE]\n\n")
                else:
                    msg = {k: reply[k] for k in ("content", "reasoning_content", "tool_calls") if k in reply}
                    body = json.dumps({"choices": [{"message": msg, "finish_reason": reply.get("finish_reason", "stop")}],
                                       "usage": usage(reply)}).encode()
                    self.send_response(200); self.end_headers(); self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()

    def conversation_requests(self):
        """Requests from the agent loop (not summary calls)."""
        return [r for r in self.requests if not is_summary_request(r)]

    def summary_requests(self):
        return [r for r in self.requests if is_summary_request(r)]


def is_summary_request(req):
    last = req["messages"][-1]
    return last["role"] == "user" and last["content"].startswith("[Harness: summary request]")
