"""The Python steps of `ctx meaning`. What the launcher does between them is in test_plugin_package.py."""

import pytest

from wscontext.cli.main import main
from wscontext.config import Config
from wscontext.index import embed

SPEC = embed.spec_for(Config().search.model)


@pytest.fixture(autouse=True)
def outside_a_repository(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)


def _model() -> None:
    folder = embed.model_folder(SPEC) / "snapshots" / SPEC.revision
    folder.mkdir(parents=True)
    for name in (SPEC.model_file, "config.json", "tokenizer.json"):
        (folder / name).write_text("x")


def step(capsys, action: str, name: str) -> tuple[int, str, str]:
    code = main(["meaning", action, "--step", name])
    return code, *capsys.readouterr()


@pytest.fixture
def downloads(monkeypatch) -> list:
    calls: list = []
    monkeypatch.setattr(embed, "download", lambda config: calls.append(config.search.model))
    return calls


@pytest.mark.parametrize("runtime, model, says, silent", [
    (False, False, ["65 MB of Python packages", "67 MB"], []),
    (True, False, ["67 MB"], ["packages"]),
    (False, True, ["65 MB of Python packages"], ["67 MB"]),
    (True, True, ["Nothing to download"], ["MB"]),
])
def test_the_check_names_only_what_is_missing(monkeypatch, capsys, downloads, runtime, model, says, silent):
    monkeypatch.setattr(embed, "runtime_supported", lambda: True)
    monkeypatch.setattr(embed, "runtime_installed", lambda: runtime)
    if model:
        _model()
    code, out, _ = step(capsys, "add", "check")
    assert code == 0 and all(s in out for s in says) and not any(s in out for s in silent)
    assert downloads == []


def test_the_check_fails_on_an_unsupported_system(monkeypatch, capsys, downloads):
    monkeypatch.setattr(embed, "runtime_supported", lambda: False)
    code, out, err = step(capsys, "add", "check")
    assert code == 1 and out == "" and "does not work on this system" in err and "Nothing was changed" in err
    assert downloads == []


def test_the_last_step_of_add_fetches_the_model(monkeypatch, capsys, downloads):
    monkeypatch.setattr(embed, "runtime_installed", lambda: True)
    code, out, _ = step(capsys, "add", "done")
    assert code == 0 and "is installed" in out and downloads == [Config().search.model]


def test_a_failed_model_download_says_what_to_run(monkeypatch, capsys):
    def offline(config):
        raise OSError("network is unreachable")

    monkeypatch.setattr(embed, "runtime_installed", lambda: True)
    monkeypatch.setattr(embed, "download", offline)
    code, out, err = step(capsys, "add", "done")
    assert code == 1 and out == "" and "unreachable" in err and "Run `ctx meaning add` again" in err


def test_the_last_step_of_add_does_not_claim_packages_that_are_not_there(monkeypatch, capsys, downloads):
    monkeypatch.setattr(embed, "runtime_installed", lambda: False)
    code, _, err = step(capsys, "add", "done")
    assert code == 1 and "not installed" in err and downloads == []


def test_remove_names_the_folder_of_the_model_and_leaves_it(capsys):
    assert "no model on this machine" in step(capsys, "remove", "done")[1]
    _model()
    code, out, _ = step(capsys, "remove", "done")
    folder = embed.model_folder(SPEC)
    assert code == 0 and str(folder) in out and "Other programs can use" in out and folder.is_dir()


def test_without_the_launcher_the_command_changes_nothing(capsys, downloads):
    for argv in (["meaning", "add"], ["meaning", "remove", "--json"]):
        assert main(argv) == 1
    assert "no other option" in capsys.readouterr().err and downloads == []
