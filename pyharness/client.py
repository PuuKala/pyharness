"""Talking to llama-server: requests, streaming, and reading tool calls out of replies."""
from __future__ import annotations

import json
import os
import re
import time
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
    provider: str = ""


class ProviderError(RuntimeError):
    """No provider could answer (all down or rate limited). Not the agent's fault."""


class Provider:
    """One OpenAI-style endpoint: a llama-server, or OpenRouter.

    Specs, as given to --url:
      http://host:port           llama-server
      openrouter:<model id>      OpenRouter, key from $OPENROUTER_API_KEY
    """
    OPENROUTER = "https://openrouter.ai/api/v1"
    RETRY_DOWN = 300     # after a connection failure, skip this provider for 5 minutes
    MAX_WAIT = 900       # longest wait for a rate limit before giving up

    def __init__(self, spec):
        self.spec, self.down_until = spec, 0.0
        if spec.startswith("openrouter:"):
            self.kind, self.model = "openrouter", spec[len("openrouter:"):]
            self.base = os.environ.get("PYHARNESS_OPENROUTER_BASE", self.OPENROUTER).rstrip("/")
            self.key = os.environ.get("OPENROUTER_API_KEY", "")
            self.name = f"openrouter {self.model}"
        else:
            self.kind, self.model, self.key = "llama", None, ""
            self.base = spec.rstrip("/")
            self.name = self.base

    def available(self):
        return time.time() >= self.down_until

    def context_size(self):
        """The context size this provider reports, or None."""
        try:
            if self.kind == "llama":
                p = self._get("/props")
                return p.get("default_generation_settings", {}).get("n_ctx") or p.get("n_ctx")
            for m in self._get("/models").get("data", []):
                if m.get("id") == self.model:
                    return m.get("context_length")
        except Exception:
            pass
        return None

    def request_body(self, messages, effort, max_out, template_kwargs, tools, tool_choice, stream):
        thinking = effort != "off"
        sampling = dict(SAMPLING_THINK if thinking else SAMPLING_PLAIN)
        req = {"messages": messages, "max_tokens": max_out, "stream": stream}
        if self.kind == "llama":
            kwargs = dict(template_kwargs)
            if thinking:
                kwargs["reasoning_effort"] = effort
            else:
                kwargs["enable_thinking"] = False
                kwargs.pop("reasoning_effort", None)
            req.update(cache_prompt=True, chat_template_kwargs=kwargs, **sampling)
        else:   # OpenRouter's own names; it has no xhigh, and no template kwargs
            sampling["repetition_penalty"] = sampling.pop("repeat_penalty")
            req.update(model=self.model, **sampling,
                       reasoning={"effort": "high" if effort == "xhigh" else effort} if thinking
                       else {"enabled": False})
            # Thinking from llama-server isn't something OpenRouter can take back.
            req["messages"] = [{k: v for k, v in m.items() if k != "reasoning_content"} for m in messages]
        if stream:
            req["stream_options"] = {"include_usage": True}
        if tools:
            req["tools"] = prompts.TOOLS
            if tool_choice:
                req["tool_choice"] = tool_choice
        return req

    def post(self, body):
        """POST a chat request; returns the open response. Waits out rate limits."""
        url = self.base + ("/chat/completions" if self.kind == "openrouter" or self.base.endswith("/v1")
                           else "/v1/chat/completions")
        waited = 0
        while True:
            r = urllib.request.Request(url, json.dumps(body).encode(), self._headers())
            try:
                return urllib.request.urlopen(r, timeout=3600)
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", "replace")[:500]
                if e.code == 429 and waited < self.MAX_WAIT:
                    pause = min(int(e.headers.get("Retry-After") or 60), self.MAX_WAIT - waited)
                    log(f"[{self.name}: rate limited, waiting {pause}s]")
                    time.sleep(max(pause, 1))
                    waited += max(pause, 1)
                    continue
                if e.code == 429 or e.code >= 500:
                    raise ProviderUnavailable(f"{self.name} answered {e.code}: {detail}") from None
                raise RuntimeError(f"{self.name} answered {e.code}: {detail}") from None
            except (urllib.error.URLError, OSError) as e:
                raise ProviderUnavailable(f"{self.name} unreachable: {getattr(e, 'reason', e)}") from None

    def _get(self, path):
        r = urllib.request.Request(self.base + path, headers=self._headers())
        with urllib.request.urlopen(r, timeout=10) as resp:
            return json.load(resp)

    def _headers(self):
        h = {"Content-Type": "application/json"}
        if self.key:
            h["Authorization"] = f"Bearer {self.key}"
            h["X-Title"] = "pyharness"
        return h


class ProviderUnavailable(Exception):
    """This provider can't answer now; the next one may."""


class Client:
    """Sends each request to the first provider that answers, in the order given."""

    def __init__(self, config):
        self.providers = [Provider(spec) for spec in config.urls]
        self.max_out = config.max_out
        self.template_kwargs = config.template_kwargs
        self.url = ", ".join(p.name for p in self.providers)   # for display
        self.last_provider = None

    def context_size(self):
        """The smallest context among the providers that report one, or None."""
        sizes = [n for n in (p.context_size() for p in self.providers) if n]
        if not sizes:
            log("[could not read the context size from any provider; compression is off unless you pass --ctx]")
            return None
        return min(sizes)

    def chat(self, messages, effort, tools=True, tool_choice=None, stream_to=None):
        """One completion. With `stream_to` (a file) the reply streams there live."""
        errors = []
        for p in self.providers:
            if not p.available():
                continue
            body = p.request_body(messages, effort, self.max_out, self.template_kwargs,
                                  tools, tool_choice, stream_to is not None)
            try:
                resp = p.post(body)
            except ProviderUnavailable as e:
                p.down_until = time.time() + Provider.RETRY_DOWN
                errors.append(str(e))
                log(f"[{e}; trying the next provider]")
                continue
            if p is not self.last_provider:
                if self.last_provider is not None:
                    log(f"[now using {p.name}]")
                self.last_provider = p
            with resp:
                d = read_stream(resp, Live(stream_to)) if stream_to is not None else json.load(resp)
            usage, choice = d.get("usage") or {}, d["choices"][0]
            reply = parse_message(choice["message"])
            reply.finish = choice.get("finish_reason")
            reply.prompt_tokens = usage.get("prompt_tokens", 0)
            reply.completion_tokens = usage.get("completion_tokens", 0)
            reply.provider = p.name
            return reply
        for p in self.providers:   # everything is marked down: let the next call try again
            p.down_until = 0.0
        raise ProviderError("no provider answered: " + ("; ".join(errors) or "all marked down"))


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
                thought = delta.get("reasoning_content") or delta.get("reasoning")   # llama / OpenRouter
                if thought:
                    reasoning.append(thought)
                    live.think(thought)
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
    reasoning = msg.get("reasoning_content") or msg.get("reasoning") or ""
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
