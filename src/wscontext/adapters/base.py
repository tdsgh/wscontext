"""Transcript adapter contract and the parsed shape every adapter returns."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol


@dataclass
class Event:
    type: str
    timestamp: str | None = None


@dataclass
class Item:
    """One entry of a turn's full content, in transcript order.

    kind is one of "prompt", "text", "tool_call", "tool_result", "subagent".
    text: the prompt, assistant text, tool input summary or tool result body.
    name: the tool name (tool_call); tool_id links a tool_call to its tool_result.
    size: original length in characters of a tool_result body.
    truncated: the tool input or result was cut.
    agent_id: the subagent a "subagent" item refers to.
    """
    kind: str
    text: str = ""
    name: str | None = None
    tool_id: str | None = None
    size: int | None = None
    truncated: bool = False
    agent_id: str | None = None


@dataclass
class Turn:
    index: int
    prompt: str  # a short preview; redact before writing anywhere
    started_at: str | None = None
    ended_at: str | None = None
    tool_calls: dict[str, int] = field(default_factory=dict)
    tokens: dict[str, int] | None = None
    # full content in order; the first item is the whole prompt. Built from the store's
    # already-redacted raw copy. Callers render it, never persist it.
    items: list[Item] = field(default_factory=list)
    automatic: bool = False  # Claude Code wrote the prompt, not the user


@dataclass
class UserWords:
    """A sentence the user typed, or their answer to one question from Claude. Whole.

    question: set for an answer. typed: False when the answer was picked from the options."""
    timestamp: str | None
    text: str
    question: str | None = None
    typed: bool = True


@dataclass
class SubagentRef:
    agent_id: str
    path: Path | None  # None when the transcript file was not found


@dataclass
class ParsedTranscript:
    format_version: str | None = None
    supported: bool = False
    events: list[Event] = field(default_factory=list)
    turns: list[Turn] = field(default_factory=list)
    subagents: list[SubagentRef] = field(default_factory=list)
    skipped_lines: int = 0


@dataclass
class ToolUse:
    """One tool call with its result, whole. For building records, never rendered.

    timestamp is the result line's, else the call line's; started is the call line's. failed: the
    result is an error, a refused call included. agent_id: the subagent that the call started."""
    name: str
    input: dict
    result: str | None
    timestamp: str | None
    started: str | None = None
    failed: bool = False
    agent_id: str | None = None


@dataclass
class SkillUse:
    """One start of a skill, by Claude or typed as `/name`. For building records, never rendered.

    name has no leading slash. text: what Claude was told, its arguments filled in; "" when the
    transcript does not hold it."""
    name: str
    args: str
    text: str
    timestamp: str | None
    typed: bool


class TranscriptAdapter(Protocol):
    def user_words(self, path: Path) -> list[UserWords]: ...

    def skill_uses(self, path: Path) -> list[SkillUse]: ...

    def detect(self, lines: Sequence[str]) -> bool: ...

    def parse(self, path: Path, sidechain: bool = False, whole: bool = False) -> ParsedTranscript: ...
