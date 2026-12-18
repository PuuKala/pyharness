"""What the person watching sees: progress lines and streaming replies.

Progress always goes to stderr. Reply text goes to stdout in chat mode and to
stderr in headless mode, where stdout carries only the final answer.
"""
import sys

DIM, CYAN, YELLOW = "2", "36", "33"


def log(text, color=None):
    if color and sys.stderr.isatty():
        text = f"\033[{color}m{text}\033[0m"
    print(text, file=sys.stderr, flush=True)


class Live:
    """Shows one reply while it streams: thinking dimmed on stderr, text on `out`.

    Text from a raw <tool_call> tag on (the XML fallback) is never shown. To
    get that right while the tag may still be arriving in pieces, a tail that
    could be the start of the tag is held back, as is trailing whitespace.
    """
    TAG = "<tool_call>"

    def __init__(self, out):
        self.out, self.color = out, sys.stderr.isatty()
        self.mode = None      # None, "think" or "text": which block is open
        self.text = ""        # all text received
        self.shown = 0        # how much of it has been written
        self.closed = False   # a tool-call tag was seen: show nothing more

    def think(self, piece):
        self._open("think")
        sys.stderr.write(piece)
        sys.stderr.flush()

    def say(self, piece):
        if self.closed:
            return
        self.text += piece
        i = self.text.find(self.TAG)
        if i >= 0:
            end, self.closed = i, True
        else:
            hold = next((k for k in range(len(self.TAG) - 1, 0, -1)
                         if self.text.endswith(self.TAG[:k])), 0)
            end = len(self.text) - hold
        while end > self.shown and self.text[end - 1].isspace():
            end -= 1
        self._write(end)

    def done(self):
        if not self.closed:
            self._write(len(self.text.rstrip()))
        self._open(None)

    def _write(self, end):
        if self.mode != "text":   # no whitespace before the first visible text
            while self.shown < end and self.text[self.shown].isspace():
                self.shown += 1
        if end > self.shown:
            self._open("text")
            self.out.write(self.text[self.shown:end])
            self.out.flush()
            self.shown = end

    def _open(self, mode):
        """Close the open block (ending its line) and open `mode`."""
        if self.mode == mode:
            return
        if self.mode == "think":
            sys.stderr.write(("\033[0m" if self.color else "") + "\n")
            sys.stderr.flush()
        elif self.mode == "text":
            self.out.write("\n")
            self.out.flush()
        if mode == "think" and self.color:
            sys.stderr.write(f"\033[{DIM}m")
        self.mode = mode
