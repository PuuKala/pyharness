"""Small helpers shared by several modules."""


def clean(text):
    """Make text valid UTF-8 for JSON. Python reads undecodable input bytes (a
    half-deleted "ä" in a terminal, a non-UTF-8 argument) as lone surrogates,
    which llama-server rejects; they become U+FFFD instead."""
    return text.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def cut(text, limit, marker=None):
    """Keep the start and end of `text` within about `limit` chars.

    `marker` is a format string with {cut} and {total}; by default a short note."""
    if len(text) <= limit:
        return text
    half = limit // 2
    note = (marker or "\n... [{cut} chars cut] ...\n").format(cut=len(text) - limit, total=len(text))
    return text[:half] + note + text[-half:]
