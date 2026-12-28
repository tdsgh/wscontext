"""Claude Code transcript adapter. The format is internal to Claude Code and unversioned
by contract, so only the `version` field of known major versions is trusted."""

import json
import re
from collections.abc import Iterable, Sequence
from pathlib import Path

from wscontext.adapters.base import (Event, Item, ParsedTranscript, SkillUse, SubagentRef, ToolUse,
                                     Turn, UserWords)

KNOWN_MAJOR_VERSIONS = frozenset({1, 2})
PROMPT_PREVIEW = 200
RESULT_LIMIT = 2000  # characters of a tool result kept in an Item
INPUT_VALUE_LIMIT = 80
TOKEN_KEYS = {"input_tokens": "input", "output_tokens": "output",
              "cache_read_input_tokens": "cache_read",
              "cache_creation_input_tokens": "cache_creation"}

# Line types and attachment types that hold Claude Code's internal state, not the
# conversation: API request records, queue and file-history entries, listings and snapshots,
# account and cost state, mode switches, a second copy of a title or a tool call, its own
# reminders, and per-hook run records.
BOOKKEEPING_PREFIXES = ("api-request", "file-history-")
BOOKKEEPING_TYPES = frozenset({"queue-operation", "last-prompt", "atis-latch", "tools-used",
                               "session-owner", "cost-state", "mode", "permission-mode",
                               "agent-name", "relocated", "call-started", "fork-context-ref"})
BOOKKEEPING_ATTACHMENTS = frozenset({
    "prompt_snapshot", "skill_listing", "deferred_tools_record", "deferred_tools_delta",
    "agent_listing_delta", "mcp_instructions_delta", "instructions", "nested_memory",
    "invoked_skills", "session_context", "environment", "model", "date", "auto_mode",
    "credential_org", "command_permissions", "remote_session_change", "silent_turn_reminder",
    "thinking_drop", "budget_usd", "hook_success", "async_hook_response",
    "total_tokens_reminder", "critical_system_reminder", "task_reminder",
    "agent_ask_notice"})
# What Claude was told beside the conversation: files and IDE state, messages and plan mode.
META_ATTACHMENTS = frozenset({
    "queued_command", "file", "edited_text_file", "hook_additional_context", "diagnostics",
    "selected_lines_in_ide", "opened_file_in_ide", "hook_system_message", "at_mention_reference",
    "compact_file_reference", "read_truncation_notice", "plan_mode", "plan_mode_exit",
    "task_status"})
TITLE_TYPES = frozenset({"ai-title", "summary", "custom-title"})
# A kind's name as it may be printed; the type strings come from the transcript.
_KIND_NAME = re.compile(r"[A-Za-z0-9_.:-]{1,60}")

# The stored shape (build plan WP1 gate). A field not named here is kept.
# Keep once: stored on the first line that carries the field and again when its value changes.
KEEP_ONCE = ("sessionId", "cwd", "gitBranch", "version", "entrypoint", "userType", "slug",
             "requestedModel", "advisorModel", "effort", "perTurnEffort", "thinkingDisplay",
             "permissionMode")
REDUCED_KINDS = frozenset({"prompt", "reply", "tool_result", "meta", "compaction"})
DROPPED_FIELDS = {
    "prompt": ("turnAttributionKey",),
    "reply": ("wireToolInputs", "serverClassifierRequest", "requestRef", "requestId",
              "wireIngestContext"),
    "tool_result": ("serverClassifierContext", "permissionDecision", "sourceToolAssistantUUID"),
    "meta": ("rendered", "renderedInHumanTurn", "renderedRole"),
}
DROPPED_ORIGIN_KEYS = ("body", "handbackReportText")  # on meta lines
CUT_MARK = "\n[wscontext: tool result cut at {kept} of {total} characters]"
_CUT_MARK = re.compile(r"\n\[wscontext: tool result cut at \d+ of \d+ characters\]\Z")


def _loads(line: str) -> dict | None:
    try:
        obj = json.loads(line)
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def _prompt_text(message: dict) -> str | None:
    """The text of a human prompt, or None when the message is a tool result or not text."""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            return None
        texts = [b.get("text", "") for b in content
                 if isinstance(b, dict) and b.get("type") == "text"]
        return "\n".join(texts) if texts else None
    return None


_DROPPED_TAGS = re.compile(
    r"<(ide_opened_file|ide_selection|system-reminder|command-message|local-command-stdout)>"
    r".*?</\1>", re.DOTALL)
_KEPT_TAGS = re.compile(r"</?(?:command-name|command-args)>")


# A typed command, and how the text of a skill begins on the line after its start.
_COMMAND_NAME = re.compile(r"<command-name>\s*/?([^<\s]+)\s*</command-name>")
_COMMAND_ARGS = re.compile(r"<command-args>(.*?)</command-args>", re.DOTALL)
_SKILL_TEXT = "Base directory for this skill:"


def prompt_without_wrappers(text: str) -> str:
    """A prompt with Claude Code's wrapper blocks removed: IDE context, system reminders and
    command echoes go with their content; the text of `command-name` and `command-args` stays,
    so a slash command reads `/name args`. Stdlib only: the hook calls it."""
    text = _KEPT_TAGS.sub(" ", _DROPPED_TAGS.sub(" ", text))
    return " ".join(text.split())


def is_clear(text: str) -> bool:
    """Whether a prompt is Claude Code's own `/clear` line: it opens a session and asks nothing."""
    return ("<command-name>/clear</command-name>" in text
            and prompt_without_wrappers(text).startswith("/clear"))


def count_prompts(turns: Iterable[Turn]) -> int:
    """How many turns a person asked for. Claude Code's own `/clear` line does not count, nor does a
    line of wrapper blocks alone, such as a command's output. A reply proves a prompt all the
    same: one that is only an image has no text and leaves its reply on the turn before."""
    count = 0
    for turn in turns:
        text = next((i.text for i in turn.items if i.kind == "prompt"), "")
        if (prompt_without_wrappers(text) and not is_clear(text)
                or any(i.kind in ("text", "tool_call") and i.text for i in turn.items)):
            count += 1
    return count


# Blocks in a typed prompt that the user did not type: pasted text, shell mode, placeholders.
_PASTED = re.compile(
    r"<(pasted_content|bash-input|bash-stdout|bash-stderr)\b[^>]*>.*?</\1\b[^>]*>"
    r"|\[Pasted text #\d+[^\]]*\]|\[Image(?: #\d+|: source:[^\]]*)\]", re.DOTALL)
# How a line that Claude Code wrote begins; decides only where a line carries no `origin`.
_AUTOMATIC_STARTS = ("<task-notification>", "[SYSTEM NOTIFICATION", "[Request interrupted",
                     "This session is being continued", "Another Claude session sent")
_ANSWER_TRAILERS = ('". You can now continue with', '". Read the answers carefully')
_ANSWER_EXTRAS = ('" selected preview:', '" user notes:')
RECOMMENDED = " (Recommended)"


def _origin(obj: dict) -> object:
    origin = obj.get("origin")
    return origin.get("kind") if isinstance(origin, dict) else None


def _is_automatic(obj: dict, text: str) -> bool:
    origin = _origin(obj)
    if obj.get("isCompactSummary") or origin not in (None, "human"):
        return True
    text = _DROPPED_TAGS.sub(" ", text).lstrip()
    # an interruption is Claude Code's line whatever its origin says
    return text.startswith("[Request interrupted" if origin else _AUTOMATIC_STARTS)


def _typed_text(obj: dict, text: str) -> str:
    """What the user typed in a prompt; "" for an automatic message or a slash command."""
    if _is_automatic(obj, text):
        return ""
    text = _DROPPED_TAGS.sub(" ", text).strip()
    if text.startswith(("<command-name>", "<command-args>")):
        return ""
    return _PASTED.sub(" ", text).strip()


def _picked(answer: str, labels: list[str], multi: bool) -> str | None:
    """The answer as picked from the option labels, "(Recommended)" removed; None when the
    user typed it. A multiple choice answer is its labels joined by commas."""
    if answer in labels:
        return answer.removesuffix(RECOMMENDED)
    if multi:
        for label in sorted(labels, key=len, reverse=True):
            if answer.startswith(label + ", "):
                rest = _picked(answer[len(label) + 2:], labels, multi)
                if rest is not None:
                    return f"{label.removesuffix(RECOMMENDED)}, {rest}"
    return None


def _answers(given: dict, content: str, timestamp: str | None) -> list[UserWords]:
    """One entry for each question of an AskUserQuestion call that its result answers. The
    result is prose holding `"question"="answer"`; the known questions delimit the answers, so
    quotation marks inside one do not end it. A stored result that was cut ends in "…"."""
    cut = _CUT_MARK.search(content)
    if cut:
        content = content[:cut.start()]
    questions = given.get("questions")
    found = []  # (marker start, answer start, question)
    for q in questions if isinstance(questions, list) else ():
        if isinstance(q, dict) and isinstance(q.get("question"), str):
            marker = f'"{q["question"]}"="'
            at = content.find(marker)
            if at >= 0:
                found.append((at, at + len(marker), q))
    found.sort(key=lambda f: f[0])
    end = max(content.rfind(t) for t in _ANSWER_TRAILERS)
    ends = [f[0] for f in found[1:]] + [end + 1 if end >= 0 else len(content)]
    out = []
    for (_, start, q), stop in zip(found, ends):
        segment = content[start:stop].rstrip().removesuffix(",")
        for extra in _ANSWER_EXTRAS:
            if extra in segment:
                segment = segment[:segment.index(extra) + 1]
        close = segment.rfind('"')
        if cut and stop == len(content) and not segment.endswith('"'):
            answer = segment + "…"
        else:
            answer = segment[:close] if close >= 0 else segment
        if not answer.strip():
            continue
        options = q.get("options")
        labels = [o["label"] for o in (options if isinstance(options, list) else ())
                  if isinstance(o, dict) and isinstance(o.get("label"), str)]
        picked = _picked(answer, labels, bool(q.get("multiSelect")))
        if picked is None and q.get("multiSelect"):  # picked labels beside typed words
            for label in labels:
                answer = answer.replace(label, label.removesuffix(RECOMMENDED))
        out.append(UserWords(timestamp, answer if picked is None else picked,
                             q["question"], picked is None))
    return out


def _objects(path: Path) -> list[dict]:
    """A transcript's lines as objects; [] for a file of an unknown format version."""
    objs = []
    for line in path.read_bytes().decode("utf-8", errors="replace").splitlines():
        obj = _loads(line) if line.strip() else None
        if obj is not None:
            objs.append(obj)
    version = next((o["version"] for o in objs if isinstance(o.get("version"), str)), None)
    return objs if _major(version) in KNOWN_MAJOR_VERSIONS else []


def _result_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b["text"] for b in content
                         if isinstance(b, dict) and isinstance(b.get("text"), str))
    return ""


def _input_summary(value: object, whole: bool = False) -> tuple[str, bool]:
    """A tool call's input as text, and whether a value was cut. whole=True cuts nothing."""
    if not isinstance(value, dict):
        return "", False
    parts = []
    cut = False
    for key, val in value.items():
        shown = val if isinstance(val, str) else json.dumps(val, ensure_ascii=False)
        if not whole:
            shown = shown.replace("\n", " ")
            if len(shown) > INPUT_VALUE_LIMIT:
                shown = shown[:INPUT_VALUE_LIMIT] + "..."
                cut = True
        parts.append(f"{key}={shown}")
    return ", ".join(parts), cut


def _major(version: object) -> int | None:
    if isinstance(version, str) and version.split(".")[0].isdigit():
        return int(version.split(".")[0])
    return None


def entry_kind(obj: dict, sidechain: bool = False) -> str:
    """The kind of one transcript line: prompt, reply, tool_result, meta, subagent,
    compaction, title, bookkeeping or unknown. A type or attachment type not named here is
    unknown. sidechain=True classifies a subagent file's lines by shape, as `parse` does;
    in a main transcript a sidechain line is `subagent`."""
    kind = obj.get("type")
    if not isinstance(kind, str):
        return "unknown"
    if kind in BOOKKEEPING_TYPES or kind.startswith(BOOKKEEPING_PREFIXES):
        return "bookkeeping"
    if kind in TITLE_TYPES:
        return "title"
    if obj.get("isSidechain") and not sidechain:
        return "subagent"
    if kind == "assistant":
        return "reply"
    if kind == "user":
        message = obj.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if obj.get("isCompactSummary"):
            return "compaction"
        if isinstance(content, list) and any(
                isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            return "tool_result"
        return "meta" if obj.get("isMeta") else "prompt"
    if kind == "system":
        return "compaction" if obj.get("subtype") == "compact_boundary" else "meta"
    if kind == "attachment":
        attachment = obj.get("attachment")
        sub = attachment.get("type") if isinstance(attachment, dict) else None
        if sub in BOOKKEEPING_ATTACHMENTS:
            return "bookkeeping"
        if sub in META_ATTACHMENTS:
            return "meta"
    return "unknown"


def measure(path: Path, sidechain: bool = False) -> dict[str, int]:
    """Sizes of a transcript file by entry kind; reads only and returns no content.

    `<kind>` is the bytes of its lines (newline included), `<kind> lines` their count and
    `<kind>.<field>` the bytes of one top-level field as `"field":value`, for every kind
    but bookkeeping. A line that is not a JSON object counts as unknown."""
    sizes: dict[str, int] = {}
    for line in path.read_bytes().splitlines(keepends=True):
        obj = _loads(line.decode("utf-8", errors="replace"))
        kind = "unknown" if obj is None else entry_kind(obj, sidechain)
        sizes[kind] = sizes.get(kind, 0) + len(line)
        sizes[f"{kind} lines"] = sizes.get(f"{kind} lines", 0) + 1
        if obj is None or kind == "bookkeeping":
            continue
        for key, value in obj.items():
            n = len(json.dumps({key: value}, ensure_ascii=False,
                               separators=(",", ":")).encode()) - 2
            sizes[f"{kind}.{key}"] = sizes.get(f"{kind}.{key}", 0) + n
    return sizes


def _kind_name(obj: dict) -> str:
    """A line's type as `entry_kind` read it: `type`, or `attachment:<type>`."""
    name = obj.get("type")
    if name == "attachment":
        attachment = obj.get("attachment")
        sub = attachment.get("type") if isinstance(attachment, dict) else None
        name = f"attachment:{sub}" if isinstance(sub, str) else name
    if not isinstance(name, str):
        return "(no type)"
    return name if _KIND_NAME.fullmatch(name) else "(unreadable type)"


def _version_key(version: str) -> list[int]:
    return [int(n) for n in re.findall(r"\d+", version)]


def unknown_entries(paths: Iterable[Path]) -> dict[str, dict]:
    """What `entry_kind` does not know in the transcript files, main and subagent alike:
    per kind `count`, `bytes` and the newest Claude Code `version` that wrote it (None: no
    version seen). A line that carries no version takes the last one before it, as the stored
    shape keeps a version only where it changes.

    A file of an unknown major version, which `parse` does not read, counts as a whole under
    `format <major>`; so does a conversation that names no version, under `format without a
    version`. A line that is not a JSON object is left out: a running copy may end in one."""
    found: dict[str, dict] = {}

    def add(name: str, count: int, size: int, version: str | None) -> None:
        row = found.setdefault(name, {"count": 0, "bytes": 0, "version": None})
        row["count"] += count
        row["bytes"] += size
        if version and (row["version"] is None or _version_key(version) > _version_key(row["version"])):
            row["version"] = version

    for path in paths:
        try:
            lines = path.read_bytes().splitlines(keepends=True)
        except OSError:
            continue
        objs = [(obj, len(line)) for line in lines
                if (obj := _loads(line.decode("utf-8", errors="replace"))) is not None]
        version = next((o["version"] for o, _ in objs if isinstance(o.get("version"), str)), None)
        if _major(version) not in KNOWN_MAJOR_VERSIONS and (
                version is not None
                or any(entry_kind(o, sidechain=True) in ("prompt", "reply") for o, _ in objs)):
            major = _major(version)
            add("format without a version" if version is None else
                f"format {major}" if major is not None else "format (unreadable version)",
                len(lines), sum(map(len, lines)),
                version if major is not None else None)
            continue
        for obj, size in objs:
            if isinstance(obj.get("version"), str) and _major(obj["version"]) is not None:
                version = obj["version"]
            if entry_kind(obj, sidechain=True) == "unknown":
                add(_kind_name(obj), 1, size, version)
    return found


def _cut(block: dict, max_chars: int) -> bool:
    """Cut a tool_result block's text to `max_chars`, ending it with a visible mark."""
    content = block.get("content")
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        texts = [b for b in content if isinstance(b, dict) and isinstance(b.get("text"), str)]
        text = "\n".join(b["text"] for b in texts)
    else:
        return False
    if len(text) <= max_chars or _CUT_MARK.search(text):
        return False
    kept = text[:max_chars] + CUT_MARK.format(kept=max_chars, total=len(text))
    if isinstance(content, str):
        block["content"] = kept
    else:
        # the text blocks become one, where the first was; other blocks stay in place
        first = texts[0]
        block["content"] = [{**b, "text": kept} if b is first else b
                            for b in content if b is first or b not in texts]
    return True


def _reduce_entry(obj: dict, kind: str, max_chars: int) -> bool:
    """Drop the fields the stored shape leaves out of one line of `kind`; True when it changed."""
    changed = False
    for key in DROPPED_FIELDS.get(kind, ()):
        if key in obj:
            del obj[key]
            changed = True
    message = obj.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
    if kind == "reply":
        for block in blocks:
            if block.get("type") == "thinking" and "signature" in block:
                del block["signature"]
                changed = True
        usage = message.get("usage") if isinstance(message, dict) else None
        if isinstance(usage, dict) and set(usage) - set(TOKEN_KEYS):
            message["usage"] = {k: v for k, v in usage.items() if k in TOKEN_KEYS}
            changed = True
    elif kind == "tool_result":
        if "toolUseResult" in obj:
            result = obj["toolUseResult"]
            # The adapter reads only `agentId` here. An object is kept, even empty, on a line
            # with its own `agentId`: without it the line's own id would be read instead.
            if isinstance(result, dict) and ("agentId" in result or "agentId" in obj):
                slim = {"agentId": result["agentId"]} if "agentId" in result else {}
                if slim != result:
                    obj["toolUseResult"] = slim
                    changed = True
            else:
                del obj["toolUseResult"]
                changed = True
        if max_chars:
            for block in blocks:
                if block.get("type") == "tool_result" and _cut(block, max_chars):
                    changed = True
    elif kind == "meta":
        origin = obj.get("origin")
        for key in DROPPED_ORIGIN_KEYS if isinstance(origin, dict) else ():
            if key in origin:
                del origin[key]
                changed = True
    return changed


def owner_ids(data: bytes) -> set[str]:
    """The account and organization IDs on the transcript's `session-owner` lines."""
    ids: set[str] = set()
    for line in data.splitlines():
        if b"session-owner" not in line:
            continue
        obj = _loads(line.decode("utf-8", errors="replace"))
        if obj is not None and obj.get("type") == "session-owner":
            ids.update(v for k in ("accountUuid", "organizationUuid")
                       if isinstance(v := obj.get(k), str))
    return ids


def reduce(data: bytes, tool_result_max_chars: int = 0) -> bytes:
    """The stored shape of a transcript, line by line: bookkeeping and repeated titles go,
    named fields go, keep-once fields stay where they first appear or change. Each tool
    result's text is cut at `tool_result_max_chars` unless it is 0. Unparseable lines,
    unknown kinds and unnamed fields pass through; unchanged lines keep their bytes.

    Parsing the result gives the same turns, items, tokens and subagents as the original.
    Each output line depends only on the lines before it, so a prefix of a transcript
    reduces to a prefix of its reduced copy. Sidechain lines are reduced by their shape."""
    out: list[bytes] = []
    stored: dict[str, object] = {}  # keep-once field -> the value last written
    titles: dict[object, dict] = {}  # title line type -> the title line last written
    for line in data.splitlines(keepends=True):
        body = line.rstrip(b"\r\n")
        try:
            obj = json.loads(body)
        except ValueError:
            obj = None
        if not isinstance(obj, dict):
            out.append(line)
            continue
        kind = entry_kind(obj, sidechain=True)
        changed = False
        if kind == "bookkeeping":
            continue
        if kind == "title":
            title = {k: v for k, v in obj.items() if k not in KEEP_ONCE}
            if titles.get(obj["type"]) == title:
                continue
            titles[obj["type"]] = title
        elif kind in REDUCED_KINDS:
            changed = _reduce_entry(obj, kind, tool_result_max_chars)
            for key in KEEP_ONCE:
                if key in obj and key in stored and stored[key] == obj[key]:
                    del obj[key]
                    changed = True
        for key in KEEP_ONCE:
            if key in obj:
                stored[key] = obj[key]
        if changed:
            line = json.dumps(obj, ensure_ascii=False,
                              separators=(",", ":")).encode() + line[len(body):]
        out.append(line)
    return b"".join(out)


class ClaudeCodeAdapter:
    """Parses a Claude Code transcript from the store's raw copy, which is already
    redacted. Reads only, writes nothing: callers render `Turn.items`, never persist them."""

    def detect(self, lines: Sequence[str]) -> bool:
        for line in lines:
            obj = _loads(line)
            if obj and obj.get("type") in {"user", "assistant", "summary", "system"} \
                    and ("message" in obj or "sessionId" in obj or "leafUuid" in obj):
                return True
        return False

    def parse(self, path: Path, sidechain: bool = False, whole: bool = False) -> ParsedTranscript:
        """sidechain=True parses a subagent file: every line belongs to it, so none is
        skipped as a sidechain line. The main session (default) skips sidechain lines.
        whole=True keeps tool inputs and results as stored; the default shortens them."""
        text = path.read_bytes().decode("utf-8", errors="replace")
        out = ParsedTranscript()
        objs: list[dict] = []
        for line in text.splitlines():
            if not line.strip():
                continue
            obj = _loads(line)
            if obj is None:
                out.skipped_lines += 1
            else:
                objs.append(obj)
        for obj in objs:
            if isinstance(obj.get("version"), str):
                out.format_version = obj["version"]
                break
        out.supported = _major(out.format_version) in KNOWN_MAJOR_VERSIONS
        if not out.supported:
            return out
        out.events = [Event(str(o.get("type", "")), o.get("timestamp")) for o in objs]
        out.turns = self._turns(objs, sidechain, whole)
        out.subagents = self._subagents(path, objs, sidechain)
        return out

    def tool_uses(self, path: Path, sidechain: bool = False) -> list[ToolUse]:
        """Every tool call in transcript order, paired with its result by ID. Input and
        result are whole, not cut. Sidechain lines are skipped in a main transcript; an
        unsupported version gives []."""
        objs = _objects(path)
        uses: list[ToolUse] = []
        by_id: dict[str, ToolUse] = {}
        for obj in objs:
            message = obj.get("message")
            if (obj.get("isSidechain") and not sidechain) or not isinstance(message, dict):
                continue
            content = message.get("content")
            for block in content if isinstance(content, list) else ():
                if not isinstance(block, dict):
                    continue
                if obj.get("type") == "assistant" and block.get("type") == "tool_use":
                    given = block.get("input")
                    use = ToolUse(str(block.get("name", "unknown")),
                                  given if isinstance(given, dict) else {}, None,
                                  obj.get("timestamp"), obj.get("timestamp"))
                    uses.append(use)
                    if isinstance(block.get("id"), str):
                        by_id[block["id"]] = use
                elif obj.get("type") == "user" and block.get("type") == "tool_result":
                    use = by_id.get(block.get("tool_use_id"))
                    if use is not None:
                        use.result = _result_text(block.get("content"))
                        use.failed = bool(block.get("is_error"))
                        use.timestamp = obj.get("timestamp") or use.timestamp
                        told = obj.get("toolUseResult")
                        if isinstance(told, dict) and isinstance(told.get("agentId"), str):
                            use.agent_id = told["agentId"]
        return uses

    def skill_uses(self, path: Path) -> list[SkillUse]:
        """Every start of a skill in the main session, in transcript order. The skill's text is on a
        meta line of its own after the start: with the ID of the call when Claude used the skill,
        else right after the typed command. A typed command without that line is not a skill, and
        a call whose result is an error started none. An unsupported version gives []."""
        uses: list[SkillUse] = []
        called: dict[str, SkillUse] = {}  # Skill call ID -> its use
        typed: SkillUse | None = None  # a typed command whose next user line is not seen yet
        for obj in _objects(path):
            message = obj.get("message")
            if obj.get("isSidechain") or not isinstance(message, dict):
                continue
            content = message.get("content")
            blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
            if obj.get("type") == "assistant":
                typed = None
                for block in blocks:
                    given = block.get("input")
                    if (block.get("type") == "tool_use" and block.get("name") == "Skill"
                            and isinstance(given, dict) and isinstance(given.get("skill"), str)):
                        args = given.get("args")
                        use = SkillUse(given["skill"].removeprefix("/"),
                                       args if isinstance(args, str) else "", "",
                                       obj.get("timestamp"), False)
                        uses.append(use)
                        called[str(block.get("id"))] = use
                continue
            if obj.get("type") != "user":
                continue
            for block in blocks:
                if block.get("type") == "tool_result" and block.get("is_error"):
                    refused = called.pop(str(block.get("tool_use_id")), None)
                    if refused is not None:
                        uses = [u for u in uses if u is not refused]
            text = _prompt_text(message)
            if text is None:
                continue
            if not obj.get("isMeta"):
                name = _COMMAND_NAME.search(text)
                args = _COMMAND_ARGS.search(text)
                typed = SkillUse(name.group(1), args.group(1).strip() if args else "", "",
                                 obj.get("timestamp"), True) if name else None
                continue
            at = text.find(_SKILL_TEXT)
            if at < 0:
                continue
            use = called.get(str(obj.get("sourceToolUseID")))
            if use is None and typed is not None:
                use, typed = typed, None
                uses.append(use)
            if use is not None and not use.text:
                use.text = text[at:]
        return uses

    def user_words(self, path: Path) -> list[UserWords]:
        """Every sentence the user typed in the main session and every answered question, in
        transcript order and whole. A sentence sent while Claude worked counts too. Automatic
        messages, meta lines, slash commands, refused questions and pasted or wrapper blocks
        are left out. An unsupported version gives []."""
        words: list[UserWords] = []
        asked: dict[str, dict] = {}  # AskUserQuestion call ID -> its input
        for obj in _objects(path):
            if obj.get("isSidechain") or obj.get("isMeta"):
                continue
            message = obj.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            blocks = [b for b in content if isinstance(b, dict)] \
                if isinstance(content, list) else []
            if obj.get("type") == "assistant":
                for block in blocks:
                    if (block.get("type") == "tool_use" and block.get("name") == "AskUserQuestion"
                            and isinstance(block.get("id"), str)
                            and isinstance(block.get("input"), dict)):
                        asked[block["id"]] = block["input"]
                continue
            queued = obj.get("attachment")
            if (obj.get("type") == "attachment" and isinstance(queued, dict)
                    and queued.get("type") == "queued_command"
                    and queued.get("commandMode") == "prompt" and not queued.get("isMeta")):
                line, message = queued, {"content": queued.get("prompt")}
            elif obj.get("type") == "user" and isinstance(message, dict):
                line = obj
                for block in blocks:
                    given = asked.get(block.get("tool_use_id"))
                    if (given is not None and block.get("type") == "tool_result"
                            and not block.get("is_error")):
                        words += _answers(given, _result_text(block.get("content")),
                                          obj.get("timestamp"))
            else:
                continue
            text = _typed_text(line, _prompt_text(message) or "")
            if text:
                words.append(UserWords(obj.get("timestamp"), text))
        return words

    def _turns(self, objs: Iterable[dict], sidechain: bool = False,
               whole: bool = False) -> list[Turn]:
        turns: list[Turn] = []
        usage: dict[str, dict[str, int]] = {}  # message key -> usage, last write wins
        usages: list[dict[str, dict[str, int]]] = []
        for n, obj in enumerate(objs):
            if (obj.get("isSidechain") and not sidechain) or not isinstance(obj.get("message"), dict):
                continue
            message = obj["message"]
            if obj.get("type") == "user" and not obj.get("isMeta"):
                prompt = _prompt_text(message)
                if prompt is not None:
                    usage = {}
                    usages.append(usage)
                    turns.append(Turn(index=len(turns), prompt=prompt[:PROMPT_PREVIEW],
                                      started_at=obj.get("timestamp"),
                                      items=[Item("prompt", prompt)],
                                      automatic=_is_automatic(obj, prompt)))
                    continue
            if obj.get("type") == "user" and turns:
                self._result_items(obj, message, turns[-1], whole)
            if obj.get("type") == "assistant" and turns:
                turn = turns[-1]
                turn.ended_at = obj.get("timestamp") or turn.ended_at
                content = message.get("content")
                for block in content if isinstance(content, list) else ():
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "text" and isinstance(block.get("text"), str):
                        turn.items.append(Item("text", block["text"]))
                    elif block.get("type") == "tool_use":
                        name = str(block.get("name", "unknown"))
                        turn.tool_calls[name] = turn.tool_calls.get(name, 0) + 1
                        given, cut = _input_summary(block.get("input"), whole)
                        turn.items.append(Item("tool_call", given, name=name,
                                               tool_id=block.get("id"), truncated=cut))
                raw = message.get("usage")
                if isinstance(raw, dict):
                    # a message split over several lines repeats its usage; count it once
                    usage[str(message.get("id", f"line-{n}"))] = {
                        short: raw[key] for key, short in TOKEN_KEYS.items()
                        if isinstance(raw.get(key), int)}
        for turn, per_message in zip(turns, usages):
            if per_message:
                total: dict[str, int] = {}
                for counts in per_message.values():
                    for key, value in counts.items():
                        total[key] = total.get(key, 0) + value
                turn.tokens = total
        return turns

    def _result_items(self, obj: dict, message: dict, turn: Turn, whole: bool) -> None:
        content = message.get("content")
        for block in content if isinstance(content, list) else ():
            if isinstance(block, dict) and block.get("type") == "tool_result":
                body = _result_text(block.get("content"))
                kept = body if whole else body[:RESULT_LIMIT]
                turn.items.append(Item("tool_result", kept,
                                       tool_id=block.get("tool_use_id"), size=len(body),
                                       truncated=len(kept) < len(body)))
        result = obj.get("toolUseResult")
        if isinstance(result, dict) and isinstance(result.get("agentId"), str):
            turn.items.append(Item("subagent", agent_id=result["agentId"]))

    def _subagents(self, path: Path, objs: Iterable[dict],
                   sidechain: bool = False) -> list[SubagentRef]:
        ids: list[str] = []
        for obj in objs:
            result = obj.get("toolUseResult")
            if isinstance(result, dict):
                agent_id = result.get("agentId")
            else:  # a subagent file carries its own id on every line
                agent_id = None if sidechain else obj.get("agentId")
            if isinstance(agent_id, str) and agent_id and agent_id not in ids:
                ids.append(agent_id)
        refs = []
        for agent_id in ids:
            candidates = [path.parent / path.stem / "subagents" / f"agent-{agent_id}.jsonl",
                          path.parent / f"agent-{agent_id}.jsonl"]
            found = next((c for c in candidates if c.is_file()), None)
            refs.append(SubagentRef(agent_id, found))
        return refs
