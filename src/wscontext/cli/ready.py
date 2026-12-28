"""`ctx dev ready`: whether wscontext may be asked in this clone, for the skill that extends
claude-kit. It writes nothing."""

import json
from importlib import metadata
from pathlib import Path

from wscontext.capture.state import setup_state
from wscontext.cli.output import Reply, error
from wscontext.config import Config
from wscontext.gitutil import GitError
from wscontext.store.paths import StorePaths


def add_arguments(parser) -> None:
    pass


def off(as_json: bool) -> Reply:
    """Also the answer outside a Git repository, where `main` has no store to hand to `run`."""
    return Reply(json.dumps({"state": "off"}) if as_json else "off", log=False)


def run(args, store: StorePaths, config: Config) -> Reply:
    try:
        state = setup_state(store)
    except GitError as e:
        reply = error(str(e), args.json)
        reply.log = False
        return reply
    if state != "on":
        return off(args.json)
    # the plugin's manifest; without the launcher, the installed package
    if args.plugin_root:
        manifest = Path(args.plugin_root) / ".claude-plugin" / "plugin.json"
        version = json.loads(manifest.read_text(encoding="utf-8"))["version"]
    else:
        version = metadata.version("wscontext")
    text = json.dumps({"state": "ready", "version": version}) if args.json else f"ready {version}"
    return Reply(text, log=False)
