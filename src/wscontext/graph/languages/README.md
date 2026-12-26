# Language parts

Each language the graph reads is one part behind the contract in
[base.py](base.py): `LanguagePart` with `name`, `version`, `extensions`,
`load()`, `grammar(path)`, `extract(tree, source)`,
`resolve_import(imp, from_path, files)` and `is_test(path)`. The core
(`graph/*.py`) knows only that contract. The registry in
[\_\_init\_\_.py](__init__.py) is the only place that names a language module.

## Adding a language

- [ ] Add the grammar package to `[project] dependencies` in `pyproject.toml`.
      Check that `uv.lock` lists a wheel (cp313 or abi3) for macOS arm64 and
      x86_64, Linux x86_64 and aarch64, and Windows amd64. Run `uv lock` and
      `uv sync`.
- [ ] Write `src/wscontext/graph/languages/<lang>.py`:
  - [ ] A `LanguagePart` subclass and a module-level `PART = <Class>()`.
  - [ ] `name` matches the registry key and the `GraphConfig.languages` entry.
  - [ ] `version = 1`. Raise it whenever extraction, resolution or `is_test`
        changes, so that language's files reparse on the next refresh.
  - [ ] `extensions`: lower-case, with the dot, claimed by no other part.
  - [ ] `load()` imports `tree_sitter` and the grammar inside the function, never
        at module import, and raises `LanguageUnavailable` on any failure.
  - [ ] Override `grammar(path)` only when one language has several grammars
        (TSX next to TypeScript).
  - [ ] `extract` returns `FileFacts`: definitions with kind `function`,
        `class`, `method` or `type`, qualnames `Class.method` and
        `outer.inner`, 1-based lines, the start including decorators; imports
        as written, with the local names they create (`local`); calls by short
        name with the path before it (`via`) and the enclosing definition's
        qualname, or None at file level. Set `test` on a definition only when it is a
        test by in-file rules; leave it `False` when `is_test` covers the file.
  - [ ] `resolve_import` returns repository paths only, through `files`
        (`path in files`, `files.ending_with(suffix)`); an unresolved import
        returns `[]`.
  - [ ] `is_test` follows the language's own test-file conventions.
- [ ] Add one line to `REGISTRY` in `__init__.py`, and the name to the
      `GraphConfig.languages` default in `src/wscontext/config.py`. A settings
      file cannot change that list.
- [ ] Add sample files under `tests/fixtures/graph/<lang>/` that cover every
      construct the part extracts, including one file with a syntax error.
- [ ] Generate `tests/fixtures/graph/<lang>/expected.json` (sample path ->
      `asdict(parse.facts(part, source, path))`), then read every entry against
      the sample before keeping it.
- [ ] Write `tests/graph/languages/test_<lang>.py`: definitions, imports,
      local names, resolution, calls and their paths, links through an import
      (`uses` in `graph_support.py`), `is_test`, and a syntax error recorded as `error`.
- [ ] Run `.venv/bin/pytest tests/graph`. `test_language_contract.py` picks the
      new part up with no edit.
- [ ] Check the diff touches only the paths above. Another language's
      `expected.json` never changes.

## Changing or removing a language

- Changing extraction: update the part, raise its `version`, regenerate and
  re-read its `expected.json`, and name the change in the report.
- Removing a language: delete its module, registry line, fixtures, test file and
  grammar dependency, and take its name out of the `GraphConfig.languages`
  default.
- Raising `version`, or adding or removing a language, re-links every past
  commit on the next refresh.
