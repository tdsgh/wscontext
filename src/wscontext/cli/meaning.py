"""`ctx meaning add|remove`: search by meaning, for the whole machine.

The plugin launcher changes the packages, because Windows cannot replace `ctx.exe` while it runs.
It calls this module before that (`--step check`, only for `add`; a failure stops it) and after it
(`--step done`)."""

import argparse

from wscontext.cli.output import Reply, error
from wscontext.config import Config
from wscontext.index import embed

# the wheels of the `meaning` group are 44 to 63 MB, by system; the model is the pinned one's files
PACKAGES_MB = 65
MODEL_MB = 67


def add_arguments(parser) -> None:
    parser.add_argument("action", choices=["add", "remove"],
                        help="install search by meaning for every repository on this machine, or remove it")
    parser.add_argument("--step", choices=["check", "done"], help=argparse.SUPPRESS)


def _check() -> Reply:
    if not embed.runtime_supported():
        return error("search by meaning does not work on this system: a package it needs does not exist "
                     "for it. Nothing was changed, and `ctx find` searches by words.", False)
    downloads = []
    if not embed.runtime_installed():
        downloads.append(f"up to {PACKAGES_MB} MB of Python packages")
    if not embed.snapshot(embed.spec_for(Config().search.model)):
        downloads.append(f"a search model of {MODEL_MB} MB")
    if not downloads:
        return Reply("Nothing to download: search by meaning and its model are on this machine.")
    return Reply(f"Search by meaning downloads {' and '.join(downloads)}.")


def _added() -> Reply:
    if not embed.runtime_installed():
        return error("the packages of search by meaning are not installed; run `ctx meaning add` again",
                     False)
    try:
        embed.download(Config())
    except Exception as e:  # any network or cache failure: the packages stay, a second `add` goes on
        return error("the packages are installed, but the search model could not be downloaded "
                     f"({type(e).__name__}: {e}). Run `ctx meaning add` again.", False)
    return Reply("Search by meaning is installed, for every repository on this machine. "
                 "`ctx find` now uses it.")


def _removed() -> Reply:
    folder = embed.model_folder(embed.spec_for(Config().search.model))
    left = (f"The model stays in {folder}, and its large file may be in the folder `blobs` next to it. "
            "Other programs can use the same folders. Delete the model when none does."
            if folder.is_dir() else "There is no model on this machine.")
    return Reply(f"Search by meaning is not installed. `ctx find` searches by words.\n{left}")


def run(args, store, config: Config) -> Reply:
    if args.step is None:
        return error(f"run `ctx meaning {args.action}` through the plugin's `ctx`, with no other option",
                     args.json)
    if args.step == "check":
        return _check()
    return _added() if args.action == "add" else _removed()
