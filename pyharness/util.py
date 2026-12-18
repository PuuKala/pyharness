"""Small helpers shared by several modules."""


def cut(text, limit, marker=None):
    """Keep the start and end of `text` within about `limit` chars.

    `marker` is a format string with {cut} and {total}; by default a short note."""
    if len(text) <= limit:
        return text
    half = limit // 2
    note = (marker or "\n... [{cut} chars cut] ...\n").format(cut=len(text) - limit, total=len(text))
    return text[:half] + note + text[-half:]
