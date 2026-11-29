"""Split documents into chunks made of line-addressed blocks.

A *block* is the smallest citable unit (a paragraph, list, table, code fence
or heading) and always knows the 1-based source lines it covers. A *chunk* is
a run of consecutive blocks that is retrieved and shown to the model together.
Citations resolve to blocks, so a citation is always an exact line range.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
FENCE = re.compile(r"^\s*(```|~~~)")

MAX_CHUNK_CHARS = 1600
MIN_CHUNK_CHARS = 400
MAX_BLOCK_LINES = 40
MAX_BLOCK_CHARS = 1500
PLAIN_WINDOW_LINES = 30


@dataclass(frozen=True)
class Block:
    start_line: int
    end_line: int
    text: str


@dataclass
class Chunk:
    path: str
    heading: tuple[str, ...]
    blocks: list[Block] = field(default_factory=list)

    @property
    def start_line(self) -> int:
        return self.blocks[0].start_line

    @property
    def end_line(self) -> int:
        return self.blocks[-1].end_line

    @property
    def id(self) -> str:
        return f"{self.path}#L{self.start_line}-L{self.end_line}"

    @property
    def text(self) -> str:
        return "\n\n".join(b.text for b in self.blocks)

    @property
    def search_text(self) -> str:
        """What retrieval sees: location context plus the content."""
        return f"{self.path}\n{' > '.join(self.heading)}\n{self.text}"

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "heading": list(self.heading),
            "blocks": [[b.start_line, b.end_line, b.text] for b in self.blocks],
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Chunk":
        return cls(
            path=data["path"],
            heading=tuple(data["heading"]),
            blocks=[Block(s, e, t) for s, e, t in data["blocks"]],
        )


@dataclass(frozen=True)
class _Raw:
    block: Block
    heading: tuple[str, ...]
    is_heading: bool


def _split_long(start: int, lines: list[str]) -> list[Block]:
    """Break an oversized block into line windows so citations stay narrow."""
    text = "\n".join(lines)
    if len(lines) <= MAX_BLOCK_LINES and len(text) <= MAX_BLOCK_CHARS:
        return [Block(start, start + len(lines) - 1, text)]
    blocks: list[Block] = []
    window: list[str] = []
    window_start = start
    size = 0
    for offset, line in enumerate(lines):
        if window and (len(window) >= MAX_BLOCK_LINES or size + len(line) > MAX_BLOCK_CHARS):
            blocks.append(Block(window_start, window_start + len(window) - 1, "\n".join(window)))
            window, size, window_start = [], 0, start + offset
        window.append(line[:MAX_BLOCK_CHARS])
        size += len(line) + 1
    if window:
        blocks.append(Block(window_start, window_start + len(window) - 1, "\n".join(window)))
    return blocks


def _markdown_blocks(lines: list[str]) -> list[_Raw]:
    raw: list[_Raw] = []
    trail: list[tuple[int, str]] = []
    buffer: list[str] = []
    buffer_start = 0
    fence: str | None = None

    def heading_path() -> tuple[str, ...]:
        return tuple(title for _, title in trail)

    def flush() -> None:
        nonlocal buffer
        if any(line.strip() for line in buffer):
            for block in _split_long(buffer_start, buffer):
                raw.append(_Raw(block, heading_path(), False))
        buffer = []

    for number, line in enumerate(lines, start=1):
        fence_match = FENCE.match(line)
        if fence is not None:
            buffer.append(line)
            if fence_match and line.strip().startswith(fence):
                fence = None
                flush()
            continue
        if fence_match:
            flush()
            buffer, buffer_start, fence = [line], number, fence_match.group(1)
            continue
        heading_match = HEADING.match(line)
        if heading_match:
            flush()
            level = len(heading_match.group(1))
            while trail and trail[-1][0] >= level:
                trail.pop()
            trail.append((level, heading_match.group(2).strip()))
            raw.append(_Raw(Block(number, number, line.rstrip()), heading_path(), True))
            continue
        if not line.strip():
            flush()
            continue
        if not buffer:
            buffer_start = number
        buffer.append(line.rstrip())
    flush()
    return raw


def _plain_blocks(lines: list[str]) -> list[_Raw]:
    raw: list[_Raw] = []
    for start in range(0, len(lines), PLAIN_WINDOW_LINES):
        window = [line.rstrip() for line in lines[start : start + PLAIN_WINDOW_LINES]]
        if any(window):
            for block in _split_long(start + 1, window):
                raw.append(_Raw(block, (), False))
    return raw


def chunk_document(path: str, text: str) -> list[Chunk]:
    lines = text.splitlines()
    is_markdown = path.lower().endswith((".md", ".markdown"))
    raw = _markdown_blocks(lines) if is_markdown else _plain_blocks(lines)

    chunks: list[Chunk] = []
    current: Chunk | None = None
    size = 0
    for item in raw:
        block_size = len(item.block.text) + 2
        starts_section = item.is_heading and size >= MIN_CHUNK_CHARS
        if current is not None and (starts_section or size + block_size > MAX_CHUNK_CHARS):
            chunks.append(current)
            current, size = None, 0
        if current is None:
            current = Chunk(path=path, heading=item.heading)
        current.blocks.append(item.block)
        size += block_size
    if current is not None:
        chunks.append(current)
    return chunks
