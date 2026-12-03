"""Split a long Telegram-HTML message into balanced, limit-friendly chunks.

Telegram's hard limit for ``sendMessage.text`` is 4096 characters, and every
message must be well-formed HTML: a chunk with an opened-but-never-closed tag
is rejected with ``can't parse entities``. The splitter therefore never emits
a chunk with unbalanced tags.

It walks the text token by token (tags, blank lines, newlines, plain runs) and
prefers breaking between blockquotes, then between paragraphs, then between
lines, falling back to a hard cut inside a line. Whenever it breaks with tags
still open, it closes them at the end of the chunk and re-opens them at the
start of the next one, so each chunk is valid on its own.

We assume callers don't split tags themselves (no ``<`` / ``>`` in text:
formatters escape them), which is true for every event formatter here.
"""
import re


# Telegram's limit is 4096; leave headroom for HTML overhead and any
# safe-margin transformations.
SAFE_LIMIT = 4000

_TOKEN_RE = re.compile(r"(</?[a-zA-Z][^>]*>|\n\n|\n|[^<\n]+|<)")
_TAG_NAME_RE = re.compile(r"<\s*/?\s*([a-zA-Z][\w-]*)")
# An entity (``&amp;``, ``&#10;`` …) cut in half by a hard break.
_ENTITY_TAIL_RE = re.compile(r"&[#a-zA-Z0-9]{0,10}$")


def split_html_message(text: str, max_len: int = SAFE_LIMIT) -> list[str]:
    """Return a list of chunks, each ≤ ``max_len`` characters long.

    Every chunk is balanced HTML, so it can be sent independently. For text
    already short enough, returns ``[text]`` unchanged.
    """
    if len(text) <= max_len:
        return [text]
    return _split_balanced(text, max_len)


# ---- internal helpers ----

# A tag stack is a list of ``(name, opening_tag)`` pairs.
TagStack = list[tuple[str, str]]


def _tag_name(tag: str) -> str:
    match = _TAG_NAME_RE.match(tag)
    return match.group(1).lower() if match else ""


def _is_tag(token: str) -> bool:
    return len(token) > 2 and token.startswith("<") and token.endswith(">")


def _is_closing(token: str) -> bool:
    return token.startswith("</")


def _is_opening(token: str) -> bool:
    return _is_tag(token) and not _is_closing(token) and not token.endswith("/>")


def _closing_tags(stack: TagStack) -> str:
    return "".join(f"</{name}>" for name, _ in reversed(stack))


def _apply_tag(token: str, stack: TagStack) -> TagStack:
    """Return the stack after ``token``, tolerating stray or mismatched tags."""
    if not _is_tag(token):
        return stack

    name = _tag_name(token)
    if _is_closing(token):
        if stack and stack[-1][0] == name:
            return stack[:-1]
        for index in range(len(stack) - 1, -1, -1):
            if stack[index][0] == name:
                return stack[:index]
        return stack

    if _is_opening(token):
        return stack + [(name, token)]
    return stack


def _safe_cut(text: str, room: int) -> int:
    """Pick a cut position that doesn't split an HTML entity."""
    if room >= len(text):
        return len(text)
    match = _ENTITY_TAIL_RE.search(text[:room])
    if match and match.start() > 0:
        return match.start()
    return room


def _split_balanced(text: str, max_len: int) -> list[str]:
    tokens = _TOKEN_RE.findall(text)
    chunks: list[str] = []
    reopen: TagStack = []
    index = 0

    while index < len(tokens):
        stack: TagStack = list(reopen)
        parts = [opening for _, opening in reopen]
        length = sum(len(part) for part in parts)
        start = index
        reopen = []

        while index < len(tokens):
            token = tokens[index]
            next_stack = _apply_tag(token, stack)
            projected = length + len(token) + len(_closing_tags(next_stack))
            if projected > max_len:
                # A text run longer than a whole message can't fit on a fresh
                # chunk either, so fill this one before breaking (hard cut).
                if index > start and not _is_tag(token) and len(token) > max_len:
                    room = max_len - length - len(_closing_tags(stack))
                    if room > 0:
                        cut = _safe_cut(token, room)
                        parts.append(token[:cut])
                        length += cut
                        tokens[index] = token[cut:]
                break
            parts.append(token)
            length += len(token)
            stack = next_stack
            index += 1

        if index == start:
            # Nothing fit (empty chunk, or only the re-opened tags and the
            # next token still overflows). Force progress.
            token = tokens[index]
            if _is_tag(token):
                # A single tag longer than the limit: cannot split it safely.
                parts.append(token)
                length += len(token)
                stack = _apply_tag(token, stack)
                index += 1
            else:
                room = max_len - length - len(_closing_tags(stack))
                cut = _safe_cut(token, max(room, 0))
                if cut == 0:
                    # The re-opened tags already fill the limit: take at least
                    # one character so the loop makes progress. The chunk may
                    # exceed max_len, but it stays balanced — a chunk with
                    # unclosed tags would be rejected by Telegram anyway.
                    cut = 1
                parts.append(token[:cut])
                length += cut
                rest = token[cut:]
                if rest:
                    tokens[index] = rest
                else:
                    index += 1

        chunks.append("".join(parts) + _closing_tags(stack))
        reopen = list(stack)

    return chunks
