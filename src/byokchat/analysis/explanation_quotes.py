"""Request-local references for fragments of a caller-verified active history."""

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field

from byokchat.generation.context import TokenBudget


@dataclass(frozen=True)
class Fragment:
    """Only the text sent in this request, with its code-point offset in the original."""

    message_id: int
    role: str
    content: str = field(repr=False)
    start_offset: int = 0

    def __post_init__(self):
        if (
            type(self.message_id) is not int or self.message_id <= 0
            or self.role not in ("user", "assistant")
            or not isinstance(self.content, str)
            or type(self.start_offset) is not int or self.start_offset < 0
        ):
            raise ValueError("Invalid source fragment")

    def slice(self, start: int, end: int) -> "Fragment":
        if type(start) is not int or type(end) is not int or not 0 <= start < end <= len(self.content):
            raise ValueError("Invalid fragment bounds")
        return Fragment(self.message_id, self.role, self.content[start:end], self.start_offset + start)


def iter_part_fragments(
    entries: Iterable[dict], parts: Sequence[dict], budget: TokenBudget,
) -> Iterator[list[Fragment]]:
    """Replay v2 source token ranges, independent of the explanation context limit."""
    ends = []
    expected = 0
    for number, part in enumerate(parts, 1):
        start, end = part.get("source_token_start"), part.get("source_token_end")
        if (
            part.get("part_number") != number or type(start) is not int or start != expected
            or type(end) is not int or end <= start
        ):
            raise ValueError("Invalid analysis part range")
        ends.append(end)
        expected = end

    encoder = budget.tokenizer
    index = offset = 0
    fragments = []
    for entry in entries:
        source = Fragment(entry["id"], entry["role"], entry["content"])
        text = source.content
        # Like engine._fragments, encode each whole message exactly once. A
        # substring may tokenize differently when detached from its neighbors.
        tokens = text.encode() if encoder is None else encoder.encode_ordinary(text)
        if offset + len(tokens) > expected:
            raise ValueError("Source exceeds analysis ranges")
        pos = char = 0
        while pos < len(tokens):
            stop = min(len(tokens), ends[index] - offset)
            if stop == len(tokens):
                char_end = len(text)
            else:
                block = tokens[pos:stop]
                raw = block if encoder is None else encoder.decode_bytes(block)
                try:
                    value = raw.decode()
                except UnicodeDecodeError:
                    raise ValueError("Invalid analysis character boundary") from None
                if not text.startswith(value, char):
                    raise ValueError("Analysis source mismatch")
                char_end = char + len(value)
            fragments.append(source.slice(char, char_end))
            pos, char = stop, char_end
            if offset + pos == ends[index]:
                yield fragments
                fragments = []
                index += 1
        offset += len(tokens)
    if offset != expected:
        raise ValueError("Incomplete analysis source")


def build_refs(fragments: Iterable[Fragment]) -> tuple[list[dict], dict[int, Fragment]]:
    """Return public transcript data and its private lookup for this request only."""
    refs = dict(enumerate(fragments, 1))
    transcript = [
        {"ref": ref, "role": fragment.role, "content": fragment.content}
        for ref, fragment in refs.items()
    ]
    return transcript, refs


def validate_quote(
    citation: object, refs: Mapping[int, Fragment], max_chars: int = 200,
) -> dict[str, int] | None:
    """Resolve one exact, unambiguous quote to a half-open Unicode code-point range."""
    if not isinstance(citation, dict) or citation.keys() != {"ref", "quote"}:
        return None
    ref, quote = citation["ref"], citation["quote"]
    if type(ref) is not int or ref <= 0 or ref not in refs:
        return None
    if not isinstance(quote, str) or len(quote) > max_chars or not quote.strip():
        return None

    fragment = refs[ref]
    local = fragment.content.find(quote)
    # Start one character later to catch overlapping occurrences too.
    if local < 0 or fragment.content.find(quote, local + 1) != -1:
        return None
    start = fragment.start_offset + local
    return {"message_id": fragment.message_id, "start_offset": start, "end_offset": start + len(quote)}
