# Contributing

This file is a draft for a future public repository. It is not a promise that
the project is already open for contributions. The license is the GNU AGPL,
version 3 or later (`LICENSE`).

## What belongs here

PanelCAD is YAML-first CAD for industrial control panels. Changes should
keep the GUI, the CLI, and the JSONL agent on the same file format.

Do not add:

- API keys, webhooks, bot tokens, or update-feed URLs
- Customer names, customer drawings, panel photos, or job-specific IP plans
- Machine paths that include a person's username
- A license other than the one the copyright holder puts in `LICENSE`

Shop release values go in `release.local.env` or
`%USERPROFILE%\.panelcad\release.env`. Copy `release.local.env.example`.
Public packages are built with `python scripts/build-release.py --public`.

## Develop

Python 3.11+.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
./scripts/check
```

On Windows, `scripts\check.ps1`. Both set `QT_QPA_PLATFORM=offscreen`.
Both run `ruff check` before pytest.

## Checks

| Rule | What it stops | Enforced by |
| --- | --- | --- |
| Ruff `F401`, `E402`, `F811`, `RUF100` | An unused import, an import below the top of a file that is not already marked, a name defined twice while the first is unused, and a `# noqa` for a rule this gate does not run | `./scripts/check` and CI |
| Ruff `BLE001` | A new `except Exception` or `except BaseException` that neither re-raises nor logs the traceback. Catch the specific exception. Modules that already catch blindly are named in `per-file-ignores` until they are narrowed. | `./scripts/check` and CI |
| Ruff `F841` on `src/panelcad/settings.py` only | An assignment in the settings cache that never escapes the function. That is a missed `global`, and the cache clear is thrown away | `./scripts/check` and CI |

`examples/dol_starter.pcad.yaml` is the generic project to open. Customer
examples are not part of a public tree. Tests that need them skip when the
files are absent.

## Caches

| Rule | What it stops | Enforced by |
| --- | --- | --- |
| `panelcad.core.cache` (`memo`, `FingerprintCache`) and ruff `TID251` | A new `functools.lru_cache` or `functools.cache`. Those caches are not in `clear_all_caches()` and key on the arguments as given, which went stale when the key was an object id. Use `memo` or `FingerprintCache`. The key is a content fingerprint. | `./scripts/check` (`ruff check --select TID251`) and CI |

Existing `lru_cache` modules are named in `pyproject.toml` under `per-file-ignores` until they move.

## AI keys

Use your own key. `PANELCAD_AI_API_KEY`, `PANELCAD_AI_PROVIDER`, and
`PANELCAD_AI_MODEL` override Settings → AI. Tests use a scripted model and
do not call a network.

## License headers

PanelCAD is `AGPL-3.0-or-later`. A new source file may start with:

```
# SPDX-License-Identifier: AGPL-3.0-or-later
```

That line points at `LICENSE`. Do not mass-edit headers onto existing files.

## Reports

Security reports go through `SECURITY.md`. Other bugs can use the issue
tracker once one exists. Do not attach a customer drawing to a public issue.
