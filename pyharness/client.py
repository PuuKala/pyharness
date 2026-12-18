"""Talking to llama-server: requests, streaming, and reading tool calls out of replies."""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field

from . import prompts
from .display import Live, log

# Qwen4's recommended sampling, with and without thinking.
SAMPLING_THINK = {"temperature": 1.0, "top_p": 0.95, "top_k": 20, "min_p": 0.0,
                  "presence_penalty": 0.0, "repeat_penalty": 1.0}
SAMPLING_PLAIN = {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "min_p": 0.0,
                  "presence_penalty": 1.5, "repeat_penalty": 1.0}

# Qwen3-Coder-style XML, for when the server leaves tool calls in the text.
XML_CALL = re.compile(r"<tool_call>\s*<function=([^>\s]+)>(.*?)</function>\s*</tool_call>", re.S)
XML_PARAM = re.compile(r"<parameter=([^>\s]+)>\n?(.*?)\n?</parameter>", re.S)


@dataclass
class Call:
    id: str
    name: str
    args: dict

    def as_message_part(self):
        return {"id": self.id, "type": "function",
                "function": {"name": self.name, "arguments": json.dumps(self.args)}}


@dataclass
class Reply:
    content: str = ""
    reasoning: str = ""
    calls: list = field(default_factory=list)   # [Call]
    finish: str | None = None                   # "stop", "length", ...
    prompt_tokens: int = 0
    completion_tokens: int = 0


class Client:
    def __init__(self, config):
        self.url = config.url.rstrip("/")
        self.max_out = config.max_out
        self.template_kwargs = config.template_kwargs

    def context_size(self):
        """n_ctx from the server's /props, or None."""
        try:
            with urllib.request.urlopen(self.url + "/props", timeout=10) as r:
                p = json.load(r)
            return p.get("default_generation_settings", {}).get("n_ctx") or p.get("n_ctx")
        except Exception:
            log("[could not read n_ctx from /props; compression is off unless you pass --ctx]")
            return None

    def chat(self, messages, effort, tools=True, tool_choice=None, stream_to=None):
        """One completion. With `stream_to` (a file) the reply streams there live."""
        thinking = effort != "off"
        kwargs = dict(self.template_kwargs)
        if thinking:
            kwargs["reasoning_effort"] = effort
        else:
            kwargs["enable_thinking"] = False
            kwargs.pop("reasoning_effort", None)
        req = {"messages": messages, "cache_prompt": True, "max_tokens": self.max_out,
               "chat_template_kwargs": kwargs, "stream": stream_to is not None,
               **(SAMPLING_THINK if thinking else SAMPLING_PLAIN)}
        if stream_to is not None:
            req["stream_options"] = {"include_usage": True}
        if tools:
            req["tools"] = prompts.TOOLS
            if tool_choice:
                req["tool_choice"] = tool_choice
        r = urllib.request.Request(self.url + "/v1/chat/completions", json.dumps(req).encode(),
                                   {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r, timeout=3600) as resp:
                d = read_stream(resp, Live(stream_to)) if stream_to is not None else json.load(resp)
        except urllib.error.HTTPError as e:   # say what the server said, not just "400"
            detail = e.read().decode("utf-8", "replace")[:500]
            raise RuntimeError(f"llama-server answered {e.code}: {detail}") from None
        usage, choice = d.get("usage") or {}, d["choices"][0]
        reply = parse_message(choice["message"])
        reply.finish = choice.get("finish_reason")
        reply.prompt_tokens = usage.get("prompt_tokens", 0)
        reply.completion_tokens = usage.get("completion_tokens", 0)
        return reply


def read_stream(resp, live):
    """Read an SSE stream, showing it live; returns it shaped like a plain response."""
    content, reasoning, calls, finish, usage = [], [], {}, None, None
    try:
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            chunk = json.loads(data)
            usage = chunk.get("usage") or usage
            for choice in chunk.get("choices") or []:
                finish = choice.get("finish_reason") or finish
                delta = choice.get("delta") or {}
                if delta.get("reasoning_content"):
                    reasoning.append(delta["reasoning_content"])
                    live.think(delta["reasoning_content"])
                if delta.get("content"):
                    content.append(delta["content"])
                    live.say(delta["content"])
                for tc in delta.get("tool_calls") or []:   # calls arrive in pieces, by index
                    c = calls.setdefault(tc.get("index", 0), {"id": None, "name": "", "args": ""})
                    c["id"] = tc.get("id") or c["id"]
                    f = tc.get("function") or {}
                    c["name"] += f.get("name") or ""
                    c["args"] += f.get("arguments") or ""
    finally:
        live.done()
    message = {"content": "".join(content), "reasoning_content": "".join(reasoning),
               "tool_calls": [{"id": c["id"], "type": "function",
                               "function": {"name": c["name"], "arguments": c["args"]}}
                              for _, c in sorted(calls.items())]}
    return {"choices": [{"message": message, "finish_reason": finish}], "usage": usage}


def parse_message(msg):
    """A Reply from a chat message, including the fallbacks for an unparsed reply:
    <think>...</think> in the text, and tool calls written as XML in the text."""
    content = msg.get("content") or ""
    reasoning = msg.get("reasoning_content") or ""
    if not reasoning and "</think>" in content:
        reasoning, content = content.split("</think>", 1)
        reasoning = reasoning.replace("<think>", "")
    calls = []
    for c in msg.get("tool_calls") or []:
        f = c.get("function", {})
        args = f.get("arguments") or {}
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {"code": args}
        calls.append(Call(c.get("id") or new_id(), f.get("name", ""), args))
    if not calls and "<tool_call>" in content:
        for name, body in XML_CALL.findall(content):
            calls.append(Call(new_id(), name, dict(XML_PARAM.findall(body))))
        if calls:
            content = content[:content.index("<tool_call>")]
    return Reply(content=content.strip(), reasoning=reasoning.strip(), calls=calls)


def new_id():
    return uuid.uuid4().hex[:12]
