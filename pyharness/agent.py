"""The agent loop: ask the model, run its tool calls, repeat until it answers."""
import os
import sys
import time

from . import prompts
from .client import Client
from .context import Conversation
from .display import CYAN, YELLOW, log
from .sandbox import Interpreter


class Agent:
    def __init__(self, config, interactive=False, notes_rule=None, n_ctx=None):
        """interactive: chat mode, where replies stream to stdout as they come.
        Headless, they stream to stderr and only the final answer goes to stdout.
        notes_rule: where the agent keeps notes (default: NOTES.md in the folder).
        n_ctx: the context size, if already known (skips asking the providers)."""
        self.config, self.interactive = config, interactive
        self.last_answer = ""          # the final answer of the last task
        self.last_provider = ""        # which provider answered last
        self.effort = config.effort    # may be overridden for one chat turn
        self.client = Client(config)
        n_ctx = config.ctx or n_ctx or self.client.context_size()
        self.n_ctx = n_ctx
        if n_ctx and n_ctx < config.min_ctx_factor * config.max_out:
            sys.exit(f"context {n_ctx} is too small for --max-out {config.max_out}: needs at least "
                     f"{config.min_ctx_factor}x. Lower --max-out or raise llama-server's -c.")
        workdir = os.path.realpath(config.workdir)
        self.interpreter = Interpreter(config)
        sandbox = "" if config.yolo else prompts.SANDBOX_NOTE.format(cwd=workdir)
        self.conversation = Conversation(
            config, prompts.SYSTEM.format(cwd=workdir, sandbox=sandbox, max_out=config.max_out,
                                          notes_rule=notes_rule or prompts.NOTES_RULE), n_ctx)
        self.conversation._log({"start": time.strftime("%Y-%m-%d %H:%M:%S"), "workdir": workdir,
                                "providers": config.urls, "effort": config.effort, "max_out": config.max_out,
                                "ctx": n_ctx})
        log(f"[{workdir} | {'YOLO, no sandbox' if config.yolo else 'sandboxed'} | {self.client.url} | "
            f"ctx {n_ctx or '?'} | max out {config.max_out} | effort {config.effort}]")

    def run_task(self, task, pin=False, effort=None):
        """Work on `task` until the model answers without a tool call.
        Returns True if it finished, False if it ran out of steps."""
        self.effort = effort or self.config.effort
        start = len(self.conversation.messages)
        try:
            return self._run(task, pin)
        except (OSError, ValueError, RuntimeError):
            # The server failed before answering this turn: forget the turn, so the
            # chat isn't stuck resending a message the server can't take.
            if len(self.conversation.messages) == start + 1:
                self.conversation.rollback(start)
            raise
        except KeyboardInterrupt:
            if not self.conversation.ends_with_assistant():   # keep turns alternating
                self.conversation.add({"role": "assistant", "content": prompts.INTERRUPTED})
            raise
        finally:
            self.effort = self.config.effort

    def _run(self, task, pin):
        convo, max_steps = self.conversation, self.config.max_steps
        convo.add_user(task, pin=pin)
        step = 0
        while True:
            reply = self._ask()

            if not reply.calls and reply.finish == "length":   # cut off mid-reply: not an answer
                log("[reply hit --max-out; asking for a shorter one]")
                convo.add({"role": "assistant", "content": reply.content})
                convo.add({"role": "user", "content": prompts.CUT_OFF.format(max_out=self.config.max_out)})
                self._after_step()
                continue

            if not reply.calls:                                 # the final answer
                self.last_answer = reply.content
                convo.add(self._assistant_message(reply))
                self._show_answer(reply.content)
                self._after_step()
                return True

            step += 1
            convo.add(self._assistant_message(reply))
            for c in reply.calls:
                convo.add({"role": "tool", "tool_call_id": c.id, "content": self._run_call(c, step)})

            notes = []
            if max_steps and step >= max_steps:
                notes.append(prompts.NO_STEPS_LEFT)
            elif max_steps and max_steps - step <= 3:
                notes.append(prompts.STEPS_LEFT.format(n=max_steps - step))
            self._after_step(notes)

            if max_steps and step >= max_steps:
                reply = self._ask(tool_choice="none")
                self.last_answer = reply.content
                convo.add({"role": "assistant", "content": reply.content})
                self._show_answer(reply.content)
                log(f"[stopped after {max_steps} steps]")
                return False

    def _ask(self, tool_choice=None):
        """One streamed model turn on the current conversation."""
        sent = list(self.conversation.messages)
        reply = self.client.chat(sent, self.effort, tool_choice=tool_choice,
                                 stream_to=sys.stdout if self.interactive else sys.stderr)
        self.conversation.record_usage(reply, sent)
        self.last_provider = reply.provider
        return reply

    def close(self):
        """Stop the interpreter process."""
        self.interpreter.close()

    def _run_call(self, call, step):
        code = call.args.get("code") if call.name == "python" else None
        if code is None:
            return prompts.UNKNOWN_TOOL.format(name=call.name, args=", ".join(call.args))
        limit = f"/{self.config.max_steps}" if self.config.max_steps else ""
        log(f"--- step {step}{limit} ---\n{code.rstrip()}", CYAN)
        out = self.interpreter.run(code)
        log(f"--- output ---\n{out.rstrip()}", YELLOW)
        return out

    def _after_step(self, notes=()):
        self.conversation.after_step(notes, self._summarize, self.interpreter.state)

    def _summarize(self, messages):
        """The summary call: the conversation plus the summary request, with the
        same tools and effort as every other turn so the server's cache matches.
        It streams to stderr, so a watcher sees the summary being written."""
        return self.client.chat(messages, self.effort, tool_choice="none", stream_to=sys.stderr)

    @staticmethod
    def _assistant_message(reply):
        m = {"role": "assistant", "content": reply.content}
        if reply.calls:
            m["tool_calls"] = [c.as_message_part() for c in reply.calls]
        if reply.reasoning:
            m["reasoning_content"] = reply.reasoning   # sent back: Qwen4 preserves thinking
        return m

    def _show_answer(self, text):
        if not self.interactive:   # chat mode already showed it while streaming
            print(text, flush=True)
