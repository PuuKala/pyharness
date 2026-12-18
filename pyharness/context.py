"""The conversation and its context budget: warning, countdown and compression.

Budget, with M = max_out (a reply's maximum size):
  - when less than warn_at*M of the context is left, the agent is warned that
    older messages will be summarised after warn_steps more steps;
  - after those steps, or at once if less than compress_at*M is left, one
    compression pass runs. At least M is then still free for the summary.

Compression keeps, word for word, the pinned messages (system prompt, and the
task when headless) and the most recent steps (up to tail_steps, within
tail_share of the context, always at least the latest). Everything between
them is folded into one running summary, updated on each pass. If the summary
comes back unusable, the old steps are dropped instead.
"""
import json
import time

from . import prompts
from .display import log
from .util import clean, cut


class Conversation:
    def __init__(self, config, system_prompt, n_ctx):
        self.config, self.n_ctx = config, n_ctx
        self.messages = [{"role": "system", "content": system_prompt}]
        self.pinned = 1             # messages[:pinned] are never compressed
        self.summary = None         # the running summary text, if any
        self.countdown = None       # steps left until compression, once warned
        self.pending_notes = []     # notes for the next user message (chat mode)
        self.used = 0               # tokens in use after the last reply, per the server
        self.tok_per_char = 0.3     # refined from the server's counts
        self.log_file = open(config.log_path, "a") if config.log_path else None

    # -- messages -----------------------------------------------------------

    def add(self, message):
        self.messages.append(message)
        self._log(message)

    def add_user(self, text, pin=False):
        """A message from the person; with pin=True it is never compressed."""
        text = clean(text)
        if self.pending_notes:
            text += "\n" + "\n".join(self.pending_notes)
            self.pending_notes = []
        self.add({"role": "user", "content": text})
        if pin:
            self.pinned = len(self.messages)

    def rollback(self, length):
        """Drop messages back to `length`, e.g. after a turn whose request failed."""
        del self.messages[length:]

    def ends_with_assistant(self):
        return self.messages[-1]["role"] == "assistant"

    # -- token accounting ---------------------------------------------------

    @staticmethod
    def chars(messages):
        n = 0
        for m in messages:
            n += len(m.get("content") or "") + len(m.get("reasoning_content", ""))
            n += sum(len(c["function"]["arguments"]) for c in m.get("tool_calls", []))
        return n

    def tokens(self, messages):
        return int(self.chars(messages) * self.tok_per_char)

    def record_usage(self, reply, sent):
        """Learn from the server's token counts for a request of `sent` messages."""
        if reply.prompt_tokens and self.chars(sent):
            self.tok_per_char = reply.prompt_tokens / self.chars(sent)
        self.used = reply.prompt_tokens + reply.completion_tokens

    # -- budget -------------------------------------------------------------

    def after_step(self, notes, summarize, interpreter_state):
        """Call after each step. Warns, counts down or compresses as the budget
        requires; `notes` and any warning are appended to the last message."""
        notes = list(notes)
        if self.n_ctx:
            m = self.config.max_out
            left = self.n_ctx - self.used - self._tokens_since_reply()
            if self.countdown is not None:
                self.countdown -= 1
            if left < self.config.compress_at * m or self.countdown == 0:
                self.compress(summarize, interpreter_state)
                left = self.n_ctx - self.tokens(self.messages)
            if self.countdown is None and left < self.config.warn_at * m:
                self.countdown = self.config.warn_steps
                notes.append(prompts.WARNING.format(left_k=left // 1000, steps=self.config.warn_steps))
                log(f"[warned: ~{left} tokens left, compressing in {self.config.warn_steps} steps]")
        if notes:
            last = self.messages[-1]
            if last["role"] in ("user", "tool"):
                last["content"] += "\n" + "\n".join(notes)
            else:   # the step ended with an answer: tell the agent next turn
                self.pending_notes = notes

    def _tokens_since_reply(self):
        """Tokens added after the last assistant message (tool results, notes):
        not yet counted by the server."""
        n = 0
        for m in reversed(self.messages):
            if m["role"] == "assistant":
                break
            n += self.tokens([m])
        return n

    # -- compression --------------------------------------------------------

    def compress(self, summarize, interpreter_state):
        self.countdown = None
        start, split = self._body_start(), self._tail_start()
        if split <= start:
            return
        old, tail = self.messages[start:split], self.messages[split:]
        self._shrink_tail(tail)

        summary = self._summarize(old, summarize, interpreter_state)
        if summary is None:   # a bad summary is worse than a blunt cut
            summary = (self.summary or prompts.SUMMARY_EMPTY_GOAL) + prompts.SUMMARY_DROPPED.format(n=len(old))
            log("[summary unusable; dropped old steps instead]")
        self.summary = summary
        self.messages = [*self.messages[:self.pinned], *self._summary_block(), *tail]
        log(f"[compressed {len(old)} messages; kept {len(tail)} verbatim]")
        self._log({"compressed": len(old), "summary": summary})

    def _summarize(self, old, summarize, interpreter_state):
        """The new summary text, or None if the model's answer is unusable."""
        what = ""
        task = [m["content"] for m in self.messages[1:self.pinned] if m["role"] == "user"]
        if task:
            what += prompts.SUMMARY_TASK.format(task=task[0])
        if self.summary is not None:
            what += prompts.SUMMARY_PREVIOUS.format(summary=self.summary)
        state = interpreter_state()
        if state:
            what += prompts.SUMMARY_STATE.format(state=cut(state, 3000))
        prompt = prompts.SUMMARY_PROMPT.format(what=what, transcript=self._transcript(old))
        try:
            reply = summarize(prompt)
        except Exception as e:
            log(f"[summary request failed: {e}]")
            return None
        text = reply.content
        if reply.finish == "length" or not text or "```" in text or "## Goal" not in text:
            return None
        return text

    def _body_start(self):
        """Index of the first compressible message."""
        return self.pinned + len(self._summary_block())

    def _summary_block(self):
        # Turns must alternate: after a pinned task (a user turn) a short
        # assistant turn comes before the summary (a user turn); the kept tail
        # then opens with an assistant turn.
        if self.summary is None:
            return []
        block = [{"role": "user", "content": prompts.SUMMARY_HEADER.format(summary=self.summary)}]
        if self.messages[self.pinned - 1]["role"] == "user":
            block.insert(0, {"role": "assistant", "content": prompts.SUMMARY_ACK})
        return block

    def _tail_start(self):
        """Index where the verbatim tail starts: whole steps, newest first."""
        msgs, start = self.messages, self._body_start()
        budget = self.n_ctx * self.config.tail_share
        steps, i = 0, len(msgs)
        while i > start:
            j = i - 1                      # back to the assistant turn that opens this step
            while j > start and msgs[j]["role"] != "assistant":
                j -= 1
            if msgs[j]["role"] != "assistant":
                break
            if steps and (steps >= self.config.tail_steps or self.tokens(msgs[j:]) > budget):
                break
            steps, i = steps + 1, j
        return i

    def _shrink_tail(self, tail):
        """The one step always kept may be too big on its own: drop its thinking
        and cut its outputs."""
        budget = self.n_ctx * self.config.tail_share
        if self.tokens(tail) <= budget:
            return
        for m in tail:
            m.pop("reasoning_content", None)
            if m["role"] == "tool":
                m["content"] = cut(m["content"], int(budget / self.tok_per_char / 2))

    def _transcript(self, messages):
        """Messages as plain text for the summariser: no thinking, outputs shortened."""
        parts = []
        for m in messages:
            if m["role"] == "user":
                parts.append(f"USER:\n{m['content']}")
            elif m["role"] == "assistant":
                if m.get("content"):
                    parts.append(f"AGENT:\n{m['content']}")
                for c in m.get("tool_calls", []):
                    parts.append(f"AGENT RAN:\n{json.loads(c['function']['arguments']).get('code', '')}")
            elif m["role"] == "tool":
                parts.append(f"OUTPUT:\n{cut(m['content'], self.config.summary_output_chars)}")
        return "\n\n".join(parts)

    def _log(self, record):
        if self.log_file:
            self.log_file.write(json.dumps({"t": time.time(), **record}) + "\n")
            self.log_file.flush()
