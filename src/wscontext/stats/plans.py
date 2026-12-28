"""The build plans that claude-kit wrote or ran: what the checks of wscontext said at its moments, what
became of each entry, and what the checks cost.

Read only, from the stored sessions and the plan files, in one repository or more. What cannot be told
is None, never 0. The form of the section "From the past" is in `skills/kit-extension/answer.md`."""

import re
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath

from wscontext.adapters.base import SkillUse, ToolUse
from wscontext.adapters.claude_code import ClaudeCodeAdapter
from wscontext.capture.kinds import ctx_invocations
from wscontext.cli.data import parse_time, session_copy
from wscontext.gitutil import GitError, git, git_bytes
from wscontext.stats.data import window_sessions
from wscontext.store.paths import StorePaths
from wscontext.store.records import SessionRecord

MOMENTS = ("before-plan", "plan-ready", "before-docs", "after-docs")
ANSWERED, NOTHING, FAILED, NOT_USED = "answered", "found nothing", "failed", "not used"
NOT_DONE = "not done"  # the section says why
SILENT = "nothing to say"  # the extension had nothing to do, or wscontext is off in the clone
NOT_REACHED = "not reached"  # no command of the kit came to this moment
KINDS = ("conflict", "rejected", "fact", "question")
OUTCOMES = ("open", "applied", "asked", "refused")

_OLDEST = datetime.min.replace(tzinfo=timezone.utc)


# --- The plan file -----------------------------------------------------------------------------

PAST, UNAFFECTED = "From the past", "Files not affected"
CHECKS = {"search before writing": "search", "check of the plan": "plan", "check of the files": "files"}
_FENCE = re.compile(r"\s*(`{3,}|~{3,})(.*)")
_VERSION = re.compile(r"wscontext (\d\S*), \d{4}-\d\d-\d\d\s*")
_FIELD = re.compile(r"[-*]\s+\*\*([^*]+?):?\*\*:?\s*(.*)")
_ENTRY = re.compile(r"###\s+(P\d+)\b[.:]?\s*(.*)")
_FOUND = re.compile(r"(\d+) entr(?:y|ies)\b", re.IGNORECASE)
_FILES = re.compile(r"(\d+) added, (\d+) not affected\b", re.IGNORECASE)
_SOURCE = re.compile(r"(\d{4}-\d\d-\d\d)?\W*\b(session|commit)\s+`?([A-Za-z0-9][\w.-]*)", re.IGNORECASE)
_SUGGESTED = re.compile(r"`([^`]+)`\s*\([^)]*suggested by the check[^)]*\)")
_STATUS = re.compile(r"\*\*Plan status:\*\*\s*(\w+)")
_DOCS_AGENT = re.compile(r">.*\bagent:\s*\S*docs-writer\b")


def _unfenced(text: str) -> Iterator[str]:
    """The lines outside code blocks: a plan can quote the form of the section."""
    fence = None
    for line in text.splitlines():
        m = _FENCE.fullmatch(line)
        if fence is None and m:
            fence = m.group(1)
        elif fence is not None:
            if m and m.group(1).startswith(fence) and not m.group(2).strip():
                fence = None
        else:
            yield line


def _section(text: str, title: str) -> list[str] | None:
    """The lines under every `## <title>`; None without one."""
    lines, inside, found = [], False, False
    for line in _unfenced(text):
        if re.match(r"##?\s", line):
            inside = line.lstrip("#").strip().lower() == title.lower()
            found = found or inside
        elif inside:
            lines.append(line)
    return lines if found else None


def _joined(lines: Iterable[str]) -> list[str]:
    """Each heading, bullet or paragraph as one line, its wrapped lines added to it."""
    out: list[str] = []
    fresh = True
    for line in lines:
        if not line.strip():
            fresh = True
        elif fresh or re.match(r"#|\s*[-*]\s", line):
            out.append(line.strip())
            fresh = line.startswith("#")
        else:
            out[-1] += " " + line.strip()
    return out


def _check(name: str, value: str) -> dict:
    """What the line of a check says; status None when the line cannot be read."""
    said = {"status": None, "reason": None, "found": None}
    lower = value.lower()
    for status in (FAILED, NOT_DONE):
        if re.match(rf"{status}\b", lower):
            return {**said, "status": status, "reason": value[len(status):].lstrip(": ") or None}
    if name == "files":
        if m := _FILES.match(value):
            said["found"] = int(m.group(1)) + int(m.group(2))
    elif m := _FOUND.match(value):
        said["found"] = int(m.group(1))
    if re.match(r"nothing found\b", lower):
        said["found"] = 0
    if said["found"] is not None:
        said["status"] = ANSWERED if said["found"] else NOTHING
    return said


def _word(value: str | None, words: tuple[str, ...]) -> tuple[str | None, str | None]:
    """The known word that a value begins with, and what follows it."""
    m = re.match(rf"`?({'|'.join(words)})\b`?[\s:,.]*(.*)", value or "", re.IGNORECASE)
    return (m.group(1).lower(), m.group(2) or None) if m else (None, None)


def _entry(number: str, title: str, fields: dict[str, str]) -> dict:
    source = _SOURCE.search(fields.get("source", ""))
    kind, ref = (source.group(2).lower(), source.group(3)) if source else (None, None)
    outcome, answer = _word(fields.get("outcome"), OUTCOMES)
    return {"number": number, "title": title, "kind": _word(fields.get("kind"), KINDS)[0],
            # a session may put the number of the step there
            "for": "a step" if re.match(r"`?WP\w", fields.get("for") or "") else
                   _word(fields.get("for"), ("a step", "the user"))[0],
            "outcome": outcome, "answer": answer,
            "found": fields.get("found"), "quote": fields.get("quote"), "changes": fields.get("changes"),
            "document": fields.get("in a document"),
            "source": {"date": source.group(1), "type": kind, "id": ref} if source else None,
            "command": {"session": f"ctx show {ref}", "commit": f"git show {ref}"}.get(kind)}


def read_past(text: str) -> dict | None:
    """The section "From the past" of a plan; None without one. Its lines can stand in any order:
    the last line of a check counts, and every version that is named is kept. entries is None when
    the section has none that can be read and does not say that nothing was found. entries_said is
    the number that the lines of the checks give."""
    lines = _section(text, PAST)
    if lines is None:
        return None
    versions, checks, entries = [], {}, []
    fields: dict[str, str] = {}
    for line in _joined(lines):
        if m := _VERSION.fullmatch(line):
            versions.append(m.group(1))
        elif m := _ENTRY.fullmatch(line):
            fields = {}
            entries.append((m.group(1), m.group(2), fields))
        elif m := _FIELD.fullmatch(line):
            name, value = m.group(1).strip().lower(), m.group(2).strip()
            if name in CHECKS:
                checks[CHECKS[name]] = _check(CHECKS[name], value)
            else:
                fields[name] = value
    looked = [checks[name] for name in ("search", "plan") if name in checks]
    known = entries or looked and all(c["status"] is not None and not c["found"] for c in looked)
    return {"versions": list(dict.fromkeys(versions)), "checks": checks,
            "entries": [_entry(*e) for e in entries] if known else None,
            "entries_said": sum(c["found"] or 0 for c in looked)}


def read_files(text: str) -> dict:
    """The files that the check added to steps, and those it left out with a reason. Both are None
    for a plan whose files were not checked."""
    added, step, listing = [], None, ""
    for line in [*_unfenced(text), ""]:
        if line.startswith("## "):
            step = _step(line)
        if line.startswith("**Files:**"):
            listing = line
        elif listing and line.strip() and not line.startswith("#"):
            listing += " " + line.strip()
        elif listing:
            added += [{"file": f, "step": step} for f in _SUGGESTED.findall(listing)]
            listing = ""
    lines = _section(text, UNAFFECTED)
    left = None if lines is None else []
    for line in _joined(lines or []):
        if not re.match(r"[-*]\s", line):
            continue
        names, _, reason = line[1:].partition(": ")
        left += [{"file": f, "reason": reason.strip() or None}
                 for f in re.findall(r"`([^`]+)`", names) or [names.strip()]]
    return {"added": added if added or left is not None else None, "not_affected": left}


def _step(heading: str) -> str:
    """`WP3` of `## WP3 — The client`."""
    return re.split(r"\s+[—–-]\s|[:.]\s", heading.lstrip("#").strip(), maxsplit=1)[0]


def _docs_step(text: str) -> str | None:
    """The last step whose agent is a docs-writer: the kit has its documents moments around it."""
    found = heading = None
    for line in _unfenced(text):
        if line.startswith("## "):
            heading = _step(line)
        elif heading and _DOCS_AGENT.match(line):
            found = heading
    return found


# --- The commands of the kit in a session ------------------------------------------------------

KIT_COMMANDS = {"write-build-plan": "write", "run-build-plan": "run"}
_AFTER_FROM = re.compile(r"\bafter\b[^\n;|&]*\s--from\b")
_STAGE_10 = re.compile(r"\bsh\s+[\"']?[^\n\"';|&]*stage-checks\.sh[\"']?\s+documents\s")
_DOCUMENT_TOKEN = r"[^\s`\"'<>|=(),;*?{}]+\.md\b"
_READY = re.compile(r"\bctx(?:\.exe)?[\"']?\s+dev\s+ready\b")
_FRAME = re.compile(r"^RETRIEVED DATA from wscontext history \((ctx [^\n]*?)\)\. Quoted[^\n]*\n(.*?)"
                    r"(?=^RETRIEVED DATA from wscontext history|^END OF RETRIEVED DATA|\Z)", re.M | re.S)
_LOOP = re.compile(r"(^|[\n;&|(]\s*)(for|while|until)\s|\bxargs\b")
_LOOKED_AT = re.compile(r"^Looked at: \d+ commits?, (.*?)(^END OF RETRIEVED DATA|\Z)", re.M | re.S)
_CONTENT = re.compile(r"^Content of the listed documents: (\{.*\})\s*$", re.M)
_MORE = re.compile(r"^\.\.\. (\d+) more not shown", re.M)
_WHOLE_PLAN = re.compile(  # `cat > plan.md <<'E'` or `cat <<'E' > plan.md`, and the text up to `E`
    r"(?:(?<!>)>\s*[\"']?\S+\.md[\"']?\s*<<-?\s*[\"']?(?P<a>\w+)[\"']?"
    r"|<<-?\s*[\"']?(?P<b>\w+)[\"']?\s*>\s*[\"']?\S+\.md[\"']?)[^\n]*\n(?P<text>.*?)"
    r"\n(?:(?P=a)|(?P=b))\s*(?:\n|\Z)", re.S)
_NO_FILE = re.compile(r"\d*>&\d|[\d&]*>\s*/dev/null")
_WRITES = re.compile(r">|\btee\b|\bsed\s+-i|\bperl\s+-\w*i|\bwrite|\bopen\(|\b(?:mv|cp)\s")
WRITE_TOOLS = ("Write", "Edit", "MultiEdit")


@dataclass
class _Ask:
    """One use of the extension of wscontext at a moment, and the tool calls that follow it."""
    moment: str
    args: str
    at: datetime
    uses: list[ToolUse] = field(default_factory=list)
    ready: str | None = None  # "off", FAILED, or the version; None: the session does not say
    agents: list[ToolUse] = field(default_factory=list)


@dataclass
class _Command:
    """One start of a command of the kit, with the tool calls up to the next one."""
    record: SessionRecord
    name: str  # "write" or "run"
    args: str
    kit: str | None  # "moments", "stage 10", "older"; None: the text of the command is not stored
    at: datetime
    uses: list[ToolUse] = field(default_factory=list)
    asks: list[_Ask] = field(default_factory=list)
    plan: str | None = None
    reached: dict[str, bool | None] = field(default_factory=dict)


def _kit(text: str) -> str | None:
    if "moments.md" in text or "plan-review.md" in text:
        return "moments"
    return ("stage 10" if "stage-checks.sh" in text else "older") if text else None


def _ours(use: SkillUse) -> bool:
    return use.name.split(":")[-1] == "kit-extension" and (
        use.name.startswith("wscontext:") or "ctx dev ready" in use.text)


def _shell(use: ToolUse) -> str:
    command = use.input.get("command") if use.name == "Bash" else None
    return command if isinstance(command, str) else ""


def _ready(uses: list[ToolUse]) -> str | None:
    for use in uses:
        if _READY.search(_shell(use)) and use.result is not None:
            if m := re.search(r"^ready (\d\S*)\s*$", use.result, re.M):
                return m.group(1)
            return "off" if re.search(r"^off\s*$", use.result, re.M) else FAILED
    return None


def _commands(record: SessionRecord, skills: list[SkillUse], uses: list[ToolUse]) -> list[_Command]:
    commands: list[_Command] = []
    for skill in skills:
        at = parse_time(skill.timestamp) or _OLDEST
        if name := KIT_COMMANDS.get(skill.name.split(":")[-1]):
            commands.append(_Command(record, name, skill.args, _kit(skill.text), at))
        elif commands and _ours(skill):
            moment = (skill.args.split() or [""])[0]
            if moment in MOMENTS:
                commands[-1].asks.append(_Ask(moment, skill.args, at))
    at = _OLDEST
    for use in uses:
        at = parse_time(use.started) or at
        command = next((c for c in reversed(commands) if c.at <= at), None)
        if command is not None:
            command.uses.append(use)
            ask = next((a for a in reversed(command.asks) if a.at <= at), None)
            if ask is not None:
                ask.uses.append(use)
    for ask in (a for c in commands for a in c.asks):
        ask.ready = _ready(ask.uses)
        ask.agents = [u for u in ask.uses if u.name in ("Agent", "Task") and re.search(
            rf"kit-extension[/\\]{ask.moment}\.md", str(u.input.get("prompt")))]
    return commands


# --- Which plan, and its text ------------------------------------------------------------------

class _Repository:
    """The plans of one repository: which one a command is about, and its text."""

    def __init__(self, store: StorePaths, records: list[SessionRecord]):
        self.store = store
        self.roots = list(dict.fromkeys([store.root.as_posix(), *(
            Path(r.worktree).as_posix() for r in records if r.worktree)]))
        try:
            rules = (store.root / "CLAUDE.md").read_text(encoding="utf-8", errors="replace")
        except OSError:
            rules = ""
        slot = re.search(r"^\|\s*Build plans\s*\|\s*`?([^|`\s]+)`?\s*\|", rules, re.M)
        folder, _, self.pattern = (slot.group(1) if slot else "docs/build-plan-*.md").rpartition("/")
        self.folder, self.pattern = folder, self.pattern or "*.md"

    def name(self, text: str) -> str:
        """The path of a plan from the top folder. A finished plan moves to `hist/`: that folder is
        left out, so it stays one plan."""
        path = text.replace("\\", "/").removeprefix("@")
        for root in self.roots:
            path = path.removeprefix(f"{root}/")
        if (at := path.rfind(f"/{self.folder}/")) >= 0 and path.startswith("/"):
            path = path[at + 1:]  # another spelling of the top folder
        parts = PurePosixPath(path)
        if len(parts.parts) == 1:
            parts = PurePosixPath(self.folder) / parts
        if parts.parent.name == "hist":
            parts = parts.parent.parent / parts.name
        return parts.as_posix()

    def is_plan(self, path: str) -> bool:
        pure = PurePosixPath(path)
        return (fnmatch(pure.name, self.pattern) and pure.parent.name != "templates"
                and (self.pattern != "*.md" or pure.parent.as_posix() == self.folder))

    def named(self, text: str) -> Iterator[str]:
        """The plans that a text names."""
        for token in re.findall(_DOCUMENT_TOKEN, text):
            if self.is_plan(name := self.name(token)):
                yield name

    def touched(self, use: ToolUse) -> tuple[str | None, str | None]:
        """The plan that a tool call reads or writes, and whether it writes it: "yes", "maybe" for
        a shell command that writes something, or None."""
        path = use.input.get("file_path")
        if isinstance(path, str):
            name = self.name(path)
            writes = "yes" if use.name in WRITE_TOOLS and not use.failed else None
            return (name if self.is_plan(name) else None), writes
        command = _NO_FILE.sub("", _shell(use))
        written = re.search(r">>?\s*[\"']?([^\s\"'<>|;]+\.md)\b", command)
        if written and self.is_plan(name := self.name(written.group(1))):
            return name, "yes"
        return next(self.named(command), None), "maybe" if _WRITES.search(command) else None

    def plan_of(self, command: _Command) -> str | None:
        for ask in command.asks:
            if m := re.search(r"\bplan=(.+?)(?=\s+\w+=|$)", ask.args):
                if m.group(1) != "unknown":
                    return self.name(m.group(1))
        if name := next(self.named(command.args), None):
            return name
        if given := re.search(_DOCUMENT_TOKEN, command.args):  # the plan of this description
            name = f"{self.folder}/{self.pattern.replace('*', PurePosixPath(given.group()).stem, 1)}"
            if self.on_disk(name):
                return name
        touched = [t for u in command.uses if (t := self.touched(u))[0]]
        for enough in (("yes",), ("maybe",)) if command.name == "write" else (("yes", "maybe", None),):
            if name := next((name for name, writes in touched if writes in enough), None):
                return name
        return self.name(given.group()) if given and command.name == "run" else None

    def _places(self, name: str) -> list[str]:
        path = PurePosixPath(name)
        return [name, (path.parent / "hist" / path.name).as_posix()]

    def on_disk(self, name: str) -> Path | None:
        for root in self.roots:
            for place in self._places(name):
                if (path := Path(root) / place).is_file():
                    return path
        return None

    def text(self, name: str, sessions: list[list[ToolUse]]) -> "_Text":
        """The plan as it is now: from its file, else as Git last had it, else as the sessions last
        showed it."""
        if path := self.on_disk(name):
            try:
                return _Text(path.read_text(encoding="utf-8", errors="replace"), "file", path.as_posix())
            except OSError:
                pass
        places = self._places(name)
        try:
            sha = git("log", "--all", "-n1", "--no-show-signature", "--format=%H", "--",
                      *(f":(literal){p}" for p in places), cwd=self.store.root).strip()
        except GitError:  # also a plan outside the repository
            sha = ""
        for at in (sha, f"{sha}^") if sha else ():
            for place in places:
                try:
                    data = git_bytes("cat-file", "blob", f"{at}:{place}", cwd=self.store.root)
                except GitError:
                    continue
                return _Text(data.decode("utf-8", "replace"), "git", f"{at}:{place}")
        return self._replayed(name, sessions)

    def _replayed(self, name: str, sessions: list[list[ToolUse]]) -> "_Text":
        out = _Text(None, None, None)
        for use in (u for uses in sessions for u in uses):
            touched, writes = self.touched(use)
            if touched != name or use.failed:
                continue
            given = use.input
            if use.name == "Write" and isinstance(given.get("content"), str):
                out = _Text(given["content"], "session", None)
            elif use.name in ("Edit", "MultiEdit"):
                for edit in given.get("edits") or [given]:
                    old, new = edit.get("old_string"), edit.get("new_string")
                    if out.text is None or not isinstance(old, str) or old not in out.text:
                        out.changed = True
                    else:
                        out.text = out.text.replace(old, str(new), -1 if edit.get("replace_all") else 1)
            elif use.name == "Read" and use.result:
                shown = re.sub(r"^ *\d+(?:\t|→)", "", use.result, flags=re.M)
                if not given.get("offset") and not given.get("limit"):
                    out = _Text(shown, "session", None)
                else:
                    out.show(shown)
            elif command := _shell(use):
                if whole := _WHOLE_PLAN.search(command):
                    out = _Text(whole["text"], "session", None)
                elif writes:
                    out.changed = True
                out.show(use.result or "")
        return out


@dataclass
class _Text:
    text: str | None
    source: str | None  # "file", "git" or "session"
    where: str | None
    partial: bool = False  # only the section "From the past" was shown
    changed: bool = False  # a later change is not in the text

    def show(self, printed: str) -> None:
        """Take the section "From the past" from a part of the plan that a session printed."""
        if _section(printed, PAST) is None:
            return
        shown = printed[re.search(rf"^##\s+{PAST}\s*$", printed, re.M | re.I).start():]
        if self.text is None:
            self.text, self.source, self.partial = shown, "session", True
        else:
            # the newest section goes first and hides the older one
            old = re.compile(rf"^##\s+{PAST}\s*$.*?(?=^##\s|\Z)", re.M | re.S | re.I)
            section = old.match(shown).group()
            self.text = old.sub("", self.text) + "\n\n" + section
        self.changed = False


# --- The moments -------------------------------------------------------------------------------

def _listing(use: ToolUse) -> dict | None:
    """What a call for the documents of a stage said; None for any other call. documents: path to
    the hash of its content, or None where the answer has none. whole: the answer is there from its
    first line to its last; a session can print a part of it."""
    command = _shell(use)
    if not _AFTER_FROM.search(command) and not _STAGE_10.search(command):
        return None
    result = use.result or ""
    at = parse_time(use.started) or _OLDEST
    if m := _LOOKED_AT.search(result):
        body, end = m.groups()
        documents: dict[str, str | None] = {}
        for doc in re.findall(r"^\[gone (.+?):\d+\] |^\[changed (.+?)\] ", body, re.M):
            documents[doc[0] or doc[1]] = None
        if content := _CONTENT.search(body):
            documents |= {d: h for d, h in re.findall(r'"((?:[^"\\]|\\.)*)": "(\w+)"', content.group(1))}
        whole = bool(end)
        return {"at": at, "status": ANSWERED if documents else NOTHING if whole else None,
                "documents": documents, "not_shown": sum(map(int, _MORE.findall(body))), "whole": whole}
    failed = use.failed or re.search(r"^(?:ctx|stage-checks): ", result, re.M)
    return {"at": at, "status": FAILED if failed else None, "documents": {}, "not_shown": 0,
            "whole": False}


def _corrected(before: dict | None, after: dict | None) -> dict:
    """The documents listed before the docs step, and how many of them the second list shows as
    corrected: gone from it, or with another content."""
    out = {"listed": None, "not_shown": None, "corrected": None, "gone": None, "unclear": None,
           "documents": None}
    if before is None or before["status"] not in (ANSWERED, NOTHING):
        return out
    out |= {"listed": len(before["documents"]), "not_shown": before["not_shown"],
            "documents": sorted(before["documents"])}
    if not before["documents"]:
        return {**out, "corrected": 0, "gone": 0, "unclear": 0}
    if after is None or after["status"] not in (ANSWERED, NOTHING) or not after["whole"]:
        return out
    gone = changed = unclear = 0
    for doc, content in before["documents"].items():
        if doc not in after["documents"]:
            if after["not_shown"]:
                unclear += 1
            else:
                gone += 1
        elif content is None or after["documents"][doc] is None:
            unclear += 1  # stage 10 gave no content
        else:
            changed += content != after["documents"][doc]
    return {**out, "corrected": None if unclear else gone + changed, "gone": gone, "unclear": unclear}


def _reached(command: _Command, name: str, repo: _Repository, docs: str | None) -> dict[str, bool | None]:
    """Which moments the command came to, for a kit that has them; None: it cannot be told."""
    uses = command.uses
    if command.name == "write":
        wrote = next((n for n, u in enumerate(uses) if (t := repo.touched(u))[0] == name and t[1]), None)
        if wrote is None:
            return {"before-plan": False, "plan-ready": None}
        asked = any(u.name == "AskUserQuestion" for u in uses[wrote:])
        return {"before-plan": True, "plan-ready": True if asked or command.record.ended_at else None}
    status = next((m.group(1).lower() for u in uses if repo.touched(u)[0] == name
                   and (m := _STATUS.search(u.result or ""))), None)
    call = _docs_call(command, docs)
    out: dict[str, bool | None] = {"plan-ready": None if status is None else status != "reviewed"}
    if docs is None:  # then the kit does both after the last step, which the calls do not show
        return {**out, "before-docs": None, "after-docs": None}
    if call is None:
        return {**out, "before-docs": False, "after-docs": False}
    back = parse_time(call.timestamp) or _OLDEST
    if call.agent_id:
        with session_copy(repo.store, command.record.session_id, call.agent_id) as copy:
            turns = ClaudeCodeAdapter().parse(copy, sidechain=True).turns if copy else []
        back = max([back, *(t for turn in turns if (t := parse_time(turn.ended_at)))])
    later = any((parse_time(u.started) or _OLDEST) > back for u in uses)
    return {**out, "before-docs": True, "after-docs": True if later else None}


def _docs_call(command: _Command, docs: str | None) -> ToolUse | None:
    """The last start of the agent for the docs step."""
    return next((u for u in reversed(command.uses) if docs and u.name in ("Agent", "Task")
                 and str(u.input.get("subagent_type")).endswith("docs-writer")
                 and re.search(rf"\b{re.escape(docs)}\b", f"{u.input.get('prompt')} {u.input.get('description')}")),
                None)


def _from_commands(moment: str, commands: list[_Command]) -> str | None:
    """A moment that the plan says nothing about."""
    commands = [c for c in commands if c.kit == "moments"]
    asks = [a for c in commands for a in c.asks if a.moment == moment]
    if asks:
        return {"off": SILENT, FAILED: FAILED}.get(asks[-1].ready)
    reached = [c.reached[moment] for c in commands if moment in c.reached]
    if any(reached):
        return NOT_USED
    return None if None in reached or not commands else NOT_REACHED


def _plan_moments(past: dict | None, files: dict, commands: list[_Command]) -> dict[str, str | None]:
    checks = past["checks"] if past else {}
    said = {"before-plan": [checks["search"]["status"]] if "search" in checks else [],
            "plan-ready": [checks[c]["status"] for c in ("plan", "files") if c in checks]}
    if not said["plan-ready"] and files["not_affected"] is not None and any(
            c.kit == "stage 10" for c in commands):
        said["plan-ready"] = [ANSWERED if files["added"] or files["not_affected"] else NOTHING]
    out: dict[str, str | None] = {}
    for moment, found in said.items():
        if FAILED in found or ANSWERED in found:
            out[moment] = FAILED if FAILED in found else ANSWERED
        elif None in found:
            out[moment] = None
        elif NOTHING in found:
            out[moment] = NOTHING
        else:
            out[moment] = _from_commands(moment, commands)
            if found and out[moment] != NOT_USED:
                out[moment] = NOT_DONE
    return out


def _docs_moments(commands: list[_Command], docs: str | None) -> tuple[dict[str, str | None], dict]:
    """The two moments around the docs step, and the documents between them."""
    status: dict[str, str | None] = {}
    calls: dict[str, dict | None] = {"before-docs": None, "after-docs": None}
    for moment in calls:
        status[moment] = _from_commands(moment, commands)
        asks = [a for c in commands for a in c.asks if a.moment == moment]
        if asks and asks[-1].ready not in ("off", FAILED):
            found = [d for u in asks[-1].uses if (d := _listing(u))]
            calls[moment] = found[-1] if found else None
            if found:
                status[moment] = found[-1]["status"]
            elif re.search(r"\bstart=unknown\b", asks[-1].args):
                status[moment] = FAILED
    if not any(calls.values()):
        for command in commands:
            found = [d for u in command.uses if (d := _listing(u))] if command.kit == "stage 10" else []
            if not found:
                continue
            step = _docs_call(command, docs)
            at = (parse_time(step.started) or _OLDEST) if step else None
            before = [d for d in found if at is None or d["at"] < at][:None if at else 1]
            after = [d for d in found if (d["at"] > at if at else d is not found[0])]
            # with several docs steps the first list is the one that they all work from
            first = next((d for d in before if d["status"] in (ANSWERED, NOTHING)), before[-1] if before else None)
            calls = {"before-docs": first, "after-docs": after[-1] if after else None}
            status = {m: c["status"] if c else None for m, c in calls.items()}
    before, after = calls["before-docs"], calls["after-docs"]
    if before and after and after["at"] <= before["at"]:
        after = None
    return status, _corrected(before, after)


# --- The agents of the checks ------------------------------------------------------------------

def _check_run(store: StorePaths, command: _Command, ask: _Ask, call: ToolUse) -> dict:
    """What one agent of a check did and cost, from its stored copy."""
    sid = command.record.session_id
    out = {"moment": ask.moment, "session_id": sid, "agent_id": call.agent_id, "seconds": None,
           "tokens": None, "searches": None, "empty_searches": None, "unclear_searches": None,
           "sessions_opened": None, "whole_sessions_opened": None}
    if call.agent_id is None:
        return out
    adapter = ClaudeCodeAdapter()
    with session_copy(store, sid, call.agent_id) as copy:
        parsed = adapter.parse(copy, sidechain=True) if copy else None
        uses = adapter.tool_uses(copy, sidechain=True) if copy else []
    if parsed is None or not parsed.turns:
        return out
    times = [(end - start).total_seconds() for t in parsed.turns
             if (start := parse_time(t.started_at)) and (end := parse_time(t.ended_at))]
    tokens: Counter[str] = Counter()
    for turn in parsed.turns:
        tokens.update(turn.tokens or {})
    searches = empty = readable = opened = whole = 0
    countable = True
    for use in uses:
        called = ctx_invocations(_shell(use))
        frames = [m.groups() for m in _FRAME.finditer(use.result or "")]
        found = [body for said, body in frames if said.startswith("ctx find")]
        asked = sum(sub == "find" for sub, _ in called)
        searches += max(len(found), asked)
        if asked and not found and _LOOP.search(_shell(use)):
            countable = False  # one call in the text, any number of searches
        readable += len(found)
        empty += sum(bool(re.search(r"^No results\.\s*$", body, re.M)) for body in found)
        shows = [argv for sub, argv in called if sub == "show"]
        # `ctx show` of a commit or of an unknown ID opens nothing
        refused = len(re.findall(r"^ctx: ", use.result or "", re.M))
        opened += max(len(shows) - refused, sum(said.startswith("ctx show") for said, _ in frames))
        for argv in shows:
            whole += "--full" in argv and not any(a.startswith(("--sub", "--turns")) for a in argv)
    return {**out, "seconds": sum(times) if times else None, "tokens": dict(tokens) or None,
            "searches": searches if countable else None,
            "empty_searches": empty if readable or not searches else None,
            "unclear_searches": searches - readable if countable else None, "sessions_opened": opened,
            "whole_sessions_opened": whole}


# --- The report --------------------------------------------------------------------------------

def _plan(repo: _Repository, name: str | None, commands: list[_Command],
          sessions: dict[str, list[ToolUse]]) -> dict:
    text = _Text(None, None, None) if name is None else repo.text(
        name, [sessions[sid] for sid in dict.fromkeys(c.record.session_id for c in commands)])
    past = read_past(text.text) if text.text else None
    files = {"added": None, "not_affected": None}
    if text.text and not text.partial and not text.changed:
        files = read_files(text.text)
    docs = _docs_step(text.text) if text.text else None
    for command in commands:
        if command.kit == "moments":
            command.reached = _reached(command, name, repo, docs) if name else dict.fromkeys(MOMENTS)
    entries = past["entries"] if past else None
    if text.changed:
        for entry in entries or []:
            if entry["outcome"] == "open":
                entry["outcome"] = None
    moments = _plan_moments(past, files, commands)
    around, documents = _docs_moments(commands, docs)
    asks = [(c, a) for c in commands for a in c.asks]
    answered = [a.ready for _, a in asks if a.ready not in (None, "off", FAILED)]
    kits = {c.kit for c in commands}
    title = re.search(r"^# (.+)$", text.text or "", re.M)
    return {
        "repository": repo.store.root.as_posix(), "plan": name, "title": title.group(1) if title else None,
        "text_from": text.source, "text_at": text.where,
        "last_used": commands[-1].at.isoformat() if commands[-1].at > _OLDEST else None,
        "versions": list(dict.fromkeys([*(past["versions"] if past else []), *answered])) or None,
        "kit": next((k for k in ("moments", "stage 10", "older") if k in kits), None),
        "sessions": [{"session_id": c.record.session_id, "command": f"{c.name}-build-plan", "kit": c.kit,
                      "at": c.at.isoformat() if c.at > _OLDEST else None,
                      "used": [a.moment for a in c.asks],
                      "not_used": [m for m, r in c.reached.items() if r and m not in {a.moment for a in c.asks}],
                      "show": f"ctx show {c.record.session_id}"} for c in commands],
        "moments": {**moments, **around},
        "checks": {name: past["checks"].get(name) if past else None for name in CHECKS.values()},
        "entries": entries, "entries_said": past["entries_said"] if past else None,
        "files": files, "documents": documents,
        "runs": [_check_run(repo.store, c, a, call) for c, a in asks for call in a.agents] or None}


def _repository_plans(store: StorePaths) -> list[dict]:
    records = sorted(window_sessions(store, None), key=lambda r: parse_time(r.started_at) or _OLDEST)
    repo = _Repository(store, records)
    adapter = ClaudeCodeAdapter()
    plans: dict[object, list[_Command]] = {}
    sessions: dict[str, list[ToolUse]] = {}
    for record in records:
        try:
            with session_copy(store, record.session_id) as copy:
                skills = adapter.skill_uses(copy) if copy else []
                if not any(s.name.split(":")[-1] in KIT_COMMANDS for s in skills):
                    continue
                uses = sessions[record.session_id] = adapter.tool_uses(copy)
        except OSError:  # pruned while the report runs
            continue
        for command in _commands(record, skills, uses):
            command.plan = repo.plan_of(command)
            # without a plan, each command stands alone
            plans.setdefault(command.plan or (record.session_id, command.at), []).append(command)
    for commands in plans.values():
        commands.sort(key=lambda c: c.at)
    return [_plan(repo, commands[0].plan, commands, sessions) for commands in plans.values()]


def _sum(values: Iterable[int | float | None]) -> dict:
    """The sum of what is known, and how many are not; None when nothing is known."""
    values = list(values)
    known = [v for v in values if v is not None]
    return {"total": sum(known) if known else None, "unknown": len(values) - len(known)}


def _summary(plans: list[dict]) -> dict:
    entries = [e for p in plans for e in p["entries"] or []]
    known = any(p["entries"] is not None for p in plans)

    def tally(values: Iterable[str | None]) -> dict[str, int] | None:
        return dict(Counter(v or "unknown" for v in values)) if known else None

    def size(value: list | None) -> int | None:
        return None if value is None else len(value)

    # the check of stage 10 ran in the session: it counts once, as unknown
    runs = [r for p in plans for r in p["runs"] or (
        [{}] if p["kit"] == "stage 10" and p["moments"]["plan-ready"] else [])]
    tokens: Counter[str] = Counter()
    for run in runs:
        tokens.update(run.get("tokens") or {})
    return {"plans": len(plans),
            "moments": {m: dict(Counter(p["moments"][m] or "unknown" for p in plans)) for m in MOMENTS},
            "entries": {**_sum(size(p["entries"]) for p in plans),
                        "unreadable": sum(max(0, p["entries_said"] - len(p["entries"])) for p in plans
                                          if p["entries"] is not None),
                        "kinds": tally(e["kind"] for e in entries),
                        "outcomes": tally(e["outcome"] for e in entries)},
            "files": {k: _sum(size(p["files"][k]) for p in plans) for k in ("added", "not_affected")},
            "documents": {k: _sum(p["documents"][k] for p in plans) for k in ("listed", "corrected")},
            "runs": {"agents": sum(bool(r) for r in runs) or None,
                     **{k: _sum(r.get(k) for r in runs) for k in (
                         "searches", "empty_searches", "sessions_opened", "whole_sessions_opened", "seconds")},
                     "tokens": dict(tokens) or None,
                     "tokens_unknown": sum(r.get("tokens") is None for r in runs)}}


def collect(paths: list[Path], since: datetime | None = None, version: str | None = None) -> dict:
    """The report over the repositories at these paths, newest plan first. A path without a store is
    under `skipped`. A plan is in the period when a command of the kit used it then."""
    stores: dict[Path, StorePaths] = {}
    skipped = []
    for path in paths:
        try:
            store = StorePaths.resolve(path)
        except (GitError, OSError):
            skipped.append({"path": str(path), "reason": "not a Git repository"})
            continue
        if (store.records / "sessions").is_dir():
            stores.setdefault(store.local, store)  # two worktrees have one store
        else:
            skipped.append({"path": str(path), "reason": "no stored sessions"})
    plans = [p for store in stores.values() for p in _repository_plans(store)]
    if since is not None:
        plans = [p for p in plans if p["last_used"] and any(
            s["at"] and parse_time(s["at"]) >= since for s in p["sessions"])]
    if version is not None:
        plans = [p for p in plans if version in (p["versions"] or [])]
    plans.sort(key=lambda p: p["last_used"] or "", reverse=True)
    return {"repositories": [s.root.as_posix() for s in stores.values()], "skipped": skipped,
            "version": version, "summary": _summary(plans), "plans": plans}
