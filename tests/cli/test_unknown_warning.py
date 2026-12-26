import json
import os
import time

from cli_support import spawned, world  # noqa: F401

from wscontext.adapters import claude_code
from wscontext.stats.data import recent_unknown

PROMPT = {"type": "user", "version": "2.1.357", "sessionId": "s",
          "message": {"role": "user", "content": "add a retry"}}
INVENTED = [{"type": "brand-new-entry", "sessionId": "s"},
            {"type": "attachment", "sessionId": "s", "attachment": {"type": "brand_new_attachment"}}]


def put(store, name: str, *objs, days_old: float = 0):
    path = store.raw / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(o) + "\n" for o in (PROMPT, *objs)))
    written = time.time() - days_old * 86400
    os.utime(path, (written, written))
    return path


def entries(world, capsys) -> dict:
    checks = json.loads(world.ctx(capsys, "--json", "doctor")[1])["checks"]
    return next(c for c in checks if c["check"] == "transcript entries")


def test_doctor_and_stats_warn_until_the_kinds_are_known(world, capsys, monkeypatch):
    (world.repo / ".wscontext").mkdir(exist_ok=True)
    (world.repo / ".wscontext" / "config.toml").touch()  # doctor checks entries only when set up
    assert entries(world, capsys)["status"] == "ok"
    assert "unknown transcript" not in world.ctx(capsys, "stats")[1]
    put(world.store, "sessions/2026-01-01-new.jsonl", *INVENTED)
    check = entries(world, capsys)
    assert check["status"] == "warn" and "update wscontext" in check["fix"]
    for part in ("brand-new-entry (1)", "attachment:brand_new_attachment (1)", "%",
                 "Claude Code 2.1.357"):
        assert part in check["detail"]
    warned = [x for x in world.ctx(capsys, "stats")[1].splitlines() if "unknown transcript" in x]
    assert len(warned) == 1 and "brand-new-entry" in warned[0] and "update wscontext" in warned[0]

    monkeypatch.setattr(claude_code, "BOOKKEEPING_TYPES",
                        claude_code.BOOKKEEPING_TYPES | {"brand-new-entry"})
    monkeypatch.setattr(claude_code, "META_ATTACHMENTS",
                        claude_code.META_ATTACHMENTS | {"brand_new_attachment"})
    assert entries(world, capsys)["status"] == "ok"
    assert "unknown transcript" not in world.ctx(capsys, "stats")[1]


def test_only_recent_sessions_and_their_subagents_are_read(world):
    put(world.store, "sessions/2026-01-01-old.jsonl", {"type": "too-old"}, days_old=15)
    put(world.store, "subagents/old/a.jsonl", {"type": "of-an-old-session"})
    put(world.store, "sessions/2026-01-01-pc20260101T000000Z-new.jsonl", {"type": "snapshot-only"})
    for n in range(20):
        put(world.store, f"sessions/2026-01-01-s{n}.jsonl", days_old=1)
    put(world.store, "sessions/2026-01-01-over.jsonl", {"type": "over-the-limit"}, days_old=2)
    put(world.store, "subagents/s3/a.jsonl", {"type": "from-a-subagent"})
    found = recent_unknown(world.store)
    assert set(found["kinds"]) == {"from-a-subagent"}
    assert 0 < found["share"] < 1 and found["version"] == "2.1.357"
