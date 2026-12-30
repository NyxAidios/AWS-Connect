# Testing

Python 3.12 or later is required.

Install the test-only tooling in a virtual environment:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[test]"
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest
```

On Windows, use `.venv\Scripts\python` and set `$env:QT_QPA_PLATFORM = "offscreen"`
in PowerShell before running pytest. Qt's platform plugins and shared libraries
must be available even for headless tests.
On Ubuntu, PyQt6 wheels need `libegl1`, `libgl1`, `libxkbcommon0`,
`libglib2.0-0t64`, `libdbus-1-3`, and `libfontconfig1`; offscreen mode does not
make these optional. Distribution-provided PyQt6 packages install their native
library dependencies automatically.

For focused checks, pass a test module or `-k` expression. To generate reports:

```bash
QT_QPA_PLATFORM=offscreen python -m pytest --junitxml=test-results/pytest.xml \
   --cov=aws_connect --cov-branch --cov-report=term-missing \
   --cov-report=xml:coverage.xml
```

The suite covers resource actions/loading, caching/refresh, column persistence,
Qt navigation/keyboard behavior, credential recovery, port forwards, terminals,
settings/platform helpers, S3 listing/transfers/path safety, SSO, and build/version
scripts. AWS, HTTP, CLI, and process calls are mocked; file operations use
temporary directories. No credentials or live AWS account are needed.

Frozen-payload regressions execute the spec and QtGui hook with Windows/macOS
collection fixtures and verify unchanged Linux behavior. They preserve required
SDK metadata, native/offscreen Qt platforms, icon formats, Help, and existing
optimization settings. A real SDK-model check creates clients, paginators, and
waiters from an isolated trimmed data tree without default model-search paths.
Actual frozen startup, authentication refresh, transfers, and code signatures
still require separate verification on native Windows/macOS runners.

Coverage reports establish a baseline, not a percentage gate. Retain a regression
for each fixed bug and update relevant tests with every behavior change. Pytest
runs the existing `unittest` tests; `QT_QPA_PLATFORM=offscreen python -m unittest
discover -s tests` remains available, but pytest also supplies automatic network
and configuration isolation.

Tests are mandatory during the Fedora and openSUSE RPM `%check`, Launchpad's
DEB build, Arch's `check()`, and the Windows and macOS builds. GitHub Actions
does not build Linux binaries. On source-affecting PRs to `dev` or `test`,
Linux PR validation tests Python 3.12 and
3.15 with version-specific report artifacts. JUnit reports are retained even
on failure. PR validation uploads coverage and shows it in the run summary.
See [CI/CD](../.github/CICD.md#automated-test-gates)
for build checks and environment limitations.

Qt worker fixtures must drain pending `QEvent.DeferredDelete` events during their
own cleanup while the owning controller is still retained. Leaving completed
mock QThreads for a later test's event loop can hang or crash with pip-installed
Qt even when the distribution's Qt passes. Test actual deletion after native
thread completion as well as result delivery.

Qt geometry tests must respect native style and font metrics. Polish the widget
and choose an initial width at least `minimumSizeHint().width()`, then reuse that
width across state changes. Keep alignment, containment, non-overlap, and stable
size assertions, and exercise both default and larger fonts. Check row alignment
using layout-item rectangles, which account for native button margins, and allow
at most one pixel between centers for odd/even height rounding.

## Formatting

Black is the only Python formatter; Ruff handles import sorting and linting.
Both use a 120-character line-length target and Python 3.12 compatibility in
[pyproject.toml](../pyproject.toml). The `dev` extra requires Black >=26.5.1,<27 and
pins Ruff. Black's `required-version = "26"` accepts any 26.x release; the
dependency requirement enforces the minimum during installation. Neither tool
is a runtime dependency or part of the test-only extra.
Ruff's configured checks cover basic syntax/style (`E4`, `E7`, `E9`), Pyflakes
correctness checks (`F`), and import sorting (`I`). CI uses the full configuration,
not an import-only command-line override.

For development, use the selected virtual environment's Python to install:

```bash
python -m pip install -e ".[test,dev]"
```

Use that environment in your editor too. For VS Code's Black Formatter extension,
set `black-formatter.importStrategy` to `fromEnvironment`; do not also enable
Ruff formatting. Keep Black's stable style and default AST safety checks:
do not use `--preview`, `--unstable`, or `--fast`.
Bug-fix releases can still produce small formatting differences. When adopting
a new Black major version, update the dependency range and `required-version`
together.

Apply import sorting first, then format:

```bash
python -m ruff check --select I --fix aws_connect tests .github/scripts setup.py \
   aws-connect aws_connect/project/aws-connect.spec
python -m black aws_connect tests .github/scripts setup.py \
   aws-connect aws_connect/project/aws-connect.spec
```

Verify without rewriting sources:

```bash
python -m black --check aws_connect tests .github/scripts setup.py \
   aws-connect aws_connect/project/aws-connect.spec
python -m ruff check aws_connect tests .github/scripts setup.py \
   aws-connect aws_connect/project/aws-connect.spec
```

These commands include hidden workflow scripts and explicitly name the
extensionless launcher and Python PyInstaller spec. The root `aws-connect.spec`
is RPM metadata, not Python. Scope routine formatting to changed files; keep any
initial project-wide formatting in a separate formatting-only change and rerun
the relevant tests. The line-length target is not a strict limit for every line.

PR validation runs both checks with the configured development tools before pytest
on Python 3.12 and 3.15. The source filter covers all checked Python paths,
including the root launcher.

PyInstaller supplies `Analysis`, `PYZ`, `EXE`, and `BUNDLE` when executing its
spec. Their undefined-name (`F821`) exceptions are limited to those four call
lines; other undefined names must still fail lint. Do not replace these with
global builtins or a file-wide `F821` ignore.

## Import Style

Follow [PEP 8's import groups](https://peps.python.org/pep-0008/#imports): standard
library, third-party, then local imports, separated by blank lines. `os` and
`sys` belong to the standard-library group but do not have to precede its other
modules. Ruff supplies consistent sorting within ordinary import blocks.

Ruff's `I,E402` import checks are included in the full PR lint gate. For a focused
import-only check from the repository root:

```bash
python -m ruff check --select I,E402 aws_connect tests .github/scripts setup.py \
   aws-connect aws_connect/project/aws-connect.spec
```

The root configuration targets Python 3.12 and identifies local imports. It
exempts the entrypoint's intentional late imports: crash logging and frozen/source
path setup must precede Qt and app loading. Preserve environment setup, lazy
imports, and conditional imports too; do not move them solely for style.
