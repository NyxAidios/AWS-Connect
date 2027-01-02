# Copilot instructions for AWS Connect

Guidance for AI coding agents working in this repository. It captures the
architecture, conventions, and hard‑won lessons distilled from the project's
development history. Read this before making changes.

> **Keep this file current.** Treat it as living documentation. When a change you
> make invalidates or extends something here — a new module, a renamed/moved
> file, a changed setting key, a new convention, or a lesson learned from a bug —
> update the relevant section (and the module-layout table and links) in the
> **same** change. If you introduce a pattern future agents should follow, add a
> concise rule rather than leaving it implicit. If a new entry contradicts an
> existing one, delete or overwrite the old entry outright — never leave both or
> add deprecation markers. Keep entries terse and factual.
>
> **Keep affected documentation current too.** In the **same** change that alters
> behavior, configuration, permissions, packaging, or workflows, update every
> maintained Markdown document that describes the affected behavior. This includes
> [README.md](../README.md), the [installation wiki](https://github.com/NyxAidios/AWS-Connect/wiki/Installation),
> [CONFIGURATION.md](../CONFIGURATION.md), [AWS_PERMISSIONS.md](../AWS_PERMISSIONS.md),
> and relevant guides under `.github/`, such as [CICD.md](CICD.md) and [QUICKREF.md](QUICKREF.md).
> Update canonical sources, not generated or staged copies; leave unrelated
> documentation unchanged.

## What this project is

`aws-connect` is a **PyQt6 desktop GUI** for performing common AWS tasks across
many accounts/regions: browsing and acting on **EC2, ECS, RDS, EKS** resources,
an **S3** file‑explorer tab, **Bookmarks**, and **SSM port forwarding**. It connects to
instances/containers/pods by launching the system terminal emulator. Login uses
the profile-appropriate AWS CLI command; SSO sync uses the native AWS SDK.

- Language: Python (target **>= 3.12**). Linux PR validation tests **3.12 and
  3.15**. Version-bump, dependency jobs, and Windows/macOS frozen builds use
  **3.15**; distro builds use their native Python and enforce the package minimum.
- License: **GNU AGPLv3** (`AGPL-3.0-only`); [LICENSE.md](../LICENSE.md) is the
  verbatim GNU Markdown, not a maintained guide. Keep package metadata aligned.
- GUI: **PyQt6 only** — there is intentionally **zero Tk dependency**.
- Runtime deps: `PyQt6`, `boto3`, `botocore` (see [setup.py](../setup.py)).
  The approved `login` extra adds `boto3[crt]>=1.41.0`; frozen builds use it,
  while native Linux packages retain system SDKs and use CLI credential fallback.
- External tools used at runtime: AWS CLI v2, `session-manager-plugin`, optional
  `kubectl` and OpenSSH (`ssh` and `sftp`).
- Supported OSes: **Linux, macOS, Windows 11**. Cross‑platform parity is a hard
  requirement — almost every feature has been tested and fixed on all three.
- **Do not add new runtime dependencies** to [setup.py](../setup.py) without
  explicit instruction. If a task genuinely requires a new library, state the
  proposed dependency and rationale (as a code comment in the change) rather
  than silently adding it.

## Module layout

The app was deliberately split out of a single ~7k‑line file. Add new code to an
existing module if it fits that module's stated responsibility (see the table
below). Create a new module only when the new code introduces a distinct
responsibility not covered by any existing module, or when adding the code to
the most appropriate existing module would push that module past 200 lines of
code (excluding blank lines and comments). [app.py](../aws_connect/app.py) is
exempt from the 200‑line limit but must not take on new top‑level
responsibilities beyond those listed for it below — add genuinely new
responsibilities to a dedicated module instead.

| Path | Responsibility |
|------|----------------|
| [aws_connect/app.py](../aws_connect/app.py) | `AWSConnectAppQt` main window: tabs, toolbar, dialogs, resource loading, port forwards. Large but cohesive. |
| [aws_connect/entrypoint.py](../aws_connect/entrypoint.py) | `main()` / `check_aws_login()`, crash logging, single‑instance lock, frozen‑build path fixups. |
| [aws_connect/constants.py](../aws_connect/constants.py) | All defaults: paths, `DEFAULT_SETTINGS`, terminal configs, and the `emojis`/`strings` label namespaces. |
| [aws_connect/settings_store.py](../aws_connect/settings_store.py) | Load/save settings JSON, bookmark settings normalization, CLI resolution, and shared Settings path hints. |
| [aws_connect/bookmarks.py](../aws_connect/bookmarks.py) | Validated resource and search bookmark identities, target/detail formatting, and settings serialization. |
| [aws_connect/logging_utils.py](../aws_connect/logging_utils.py) | Root logging config, log rotation, and scoped thread-local SDK secret protection. |
| [aws_connect/terminals.py](../aws_connect/terminals.py) | Cross‑platform terminal launching with per‑terminal exec flags. |
| [aws_connect/terminal_commands.py](../aws_connect/terminal_commands.py) | Per-emulator arguments, literal POSIX/Windows serialization, bookmark connection guards and failure hints, GUI executable discovery, and encoded PowerShell children. |
| [aws_connect/ssh_over_ssm.py](../aws_connect/ssh_over_ssm.py) | Validated OpenSSH options and EC2 Session Manager proxy commands. |
| [aws_connect/sftp_over_ssm.py](../aws_connect/sftp_over_ssm.py) | SFTP argv for the shared SSM proxy, literal transfer batches, and local download path checks. |
| [aws_connect/workers.py](../aws_connect/workers.py) | `WorkerThread` (QThread wrapper emitting `finished`/`error`). |
| [aws_connect/port_forwarding.py](../aws_connect/port_forwarding.py) | Structured SSM session creation, compatible plugin handoff, bounded output draining, and idempotent local process cleanup. |
| [aws_connect/locking.py](../aws_connect/locking.py) | Single‑instance lock file. |
| [aws_connect/signal_handler.py](../aws_connect/signal_handler.py) | Graceful SIGINT/SIGTERM/SIGQUIT handling (guard for missing signals on Windows). |
| [aws_connect/aws_login.py](../aws_connect/aws_login.py) | Profile-aware AWS CLI SSO/console login, cancellation, and SSO sync coordination. |
| [aws_connect/qt_utils.py](../aws_connect/qt_utils.py) | `ensure_qt_app()`, app icon loading. |
| [aws_connect/aws/](../aws_connect/aws/) | `session.py`, `tags.py`, `s3.py`, `s3_transfer.py` — boto3 helpers, kept out of `app.py`. |
| [aws_connect/aws/login_credentials.py](../aws_connect/aws/login_credentials.py) | Native login capability, lazy refreshable CLI credentials, and typed login-required errors. |
| [aws_connect/aws/sso.py](../aws_connect/aws/sso.py) | Native SSO/token providers, parallel profile sync, guarded cache reads, and atomic shared-credential updates. |
| [aws_connect/aws/s3_paths.py](../aws_connect/aws/s3_paths.py) | Confine S3 download keys to the destination, including existing symlink checks. |
| [aws_connect/aws/s3_listing.py](../aws_connect/aws/s3_listing.py) | Split literal S3 addresses and resolve objects/folders through bounded lookup and full parent-prefix listings. |
| [aws_connect/aws/bookmark_resolution.py](../aws_connect/aws/bookmark_resolution.py) | Background lookup of exact bookmarked rows and ancestry in the saved profile/region. |
| [aws_connect/qt/](../aws_connect/qt/) | Reusable widgets (`widgets.py`) and the `S3ExplorerWidget` (`s3_explorer.py`). |
| [aws_connect/qt/appearance.py](../aws_connect/qt/appearance.py) | Shared button, resource-tab, menu, and flat search count labels, with symbol-only tooltips for buttons. |
| [aws_connect/qt/bookmarks.py](../aws_connect/qt/bookmarks.py) | Bookmark list editing, settings persistence handoff, search, and asynchronous action state. |
| [aws_connect/qt/bookmark_tree.py](../aws_connect/qt/bookmark_tree.py) | Bookmark rows, filtering, F2 editing, internal drops, menu availability, and search bookmark button. |
| [aws_connect/qt/bookmark_removal.py](../aws_connect/qt/bookmark_removal.py) | In-place removal mode, modifier-aware Remove button, and temporary selection controls. |
| [aws_connect/qt/bookmark_editing.py](../aws_connect/qt/bookmark_editing.py) | Non-modal name editing with read-only Type/Account/Region/Target fields, native name-cell delegate, validation, and local rename persistence. |
| [aws_connect/qt/bookmark_navigation.py](../aws_connect/qt/bookmark_navigation.py) | Restore saved filters or select resolved bookmark rows in native views. |
| [aws_connect/qt/s3_navigation.py](../aws_connect/qt/s3_navigation.py) | Native editable S3 address/breadcrumb bar, literal URI parsing, scoped shortcuts, and long-path overflow. |
| [aws_connect/qt/s3_transfer.py](../aws_connect/qt/s3_transfer.py) | Non-modal transfer progress, preserved operation context, and single-retry auth coordination. |
| [aws_connect/qt/sftp_transfer.py](../aws_connect/qt/sftp_transfer.py) | EC2 SFTP path pickers, local drag-and-drop, validation, and overwrite confirmation. |
| [aws_connect/qt/sftp_upload_picker.py](../aws_connect/qt/sftp_upload_picker.py) | Read-only local filesystem picker for mixed file and folder selection on all platforms. |
| [aws_connect/qt/help.py](../aws_connect/qt/help.py) | Offline Markdown guides and AGPLv3 license, heading navigation, safe links with URL tooltips, and the non-modal Help dialog. |
| [aws_connect/qt/about.py](../aws_connect/qt/about.py) | Help's About diagnostics, captured settings, copyable system information, and lazy background CLI version checks. |
| [aws_connect/qt/ssh_settings.py](../aws_connect/qt/ssh_settings.py) | SSH-over-SSM settings, file pickers, and inline validation. |
| [aws_connect/qt/terminal_availability.py](../aws_connect/qt/terminal_availability.py) | Manual terminal discovery, app-lifetime advisory cache, and background scan lifecycle. |
| [aws_connect/qt/port_forwarding.py](../aws_connect/qt/port_forwarding.py) | Port-forward job ownership through native QThread completion and settled shutdown notification. |
| [aws_connect/project/](../aws_connect/project/) | Source-only build configuration, PyInstaller spec/hooks, and desktop/icon assets; excluded from installed package data. |
| [aws_connect/project/hooks/hook-PyQt6.QtGui.py](../aws_connect/project/hooks/hook-PyQt6.QtGui.py) | Freeze-time Qt platform/image plugin selection before native dependency discovery. |
| [.github/scripts/release_versions.py](scripts/release_versions.py) | Capture installed frozen-build components, validate per-platform release manifests, and render shared release tables. |
| [.github/scripts/check_dependency_versions.py](scripts/check_dependency_versions.py) | Restore a named published-release baseline and compare available dependencies without changing recorded build versions. |
| [.github/scripts/prepare_winget.py](scripts/prepare_winget.py) | Render WinGet manifests for the stable Windows download; check for listed/pending versions before submission. |
| [.github/winget/](winget/) | Reusable WinGet manifest templates with public privacy metadata; generated YAML is an Actions artifact only. |
| [.github/scripts/build-copr.sh](scripts/build-copr.sh) | Submit the exact release commit to the matching Copr channel from a protected job. |
| [.copr/Makefile](../.copr/Makefile) | Build the SRPM from the pinned Git snapshot inside Copr. |
| [.github/scripts/prepare_obs_source.py](scripts/prepare_obs_source.py) | Stage one release-tag archive, the shared RPM spec, and a checksummed Arch recipe for OBS. |
| [.github/scripts/publish_obs.py](scripts/publish_obs.py) | Commit the stable bundle with `osc`, without overwriting existing releases or SCM-managed sources. |
| [packaging/obs/PKGBUILD.in](../packaging/obs/PKGBUILD.in) | Arch native build, test, and install recipe rendered from the selected release tag. |

## Core conventions

### Formatting
- Black is the only Python formatter; Ruff handles import sorting and linting.
  Both use a 120-character line-length target and Python 3.12 in
  [pyproject.toml](../pyproject.toml). Do not use `ruff format`.
- Install development tools from [setup.py](../setup.py)'s `dev` extra, alongside
  `test` for development: `python -m pip install -e ".[test,dev]"`.
  Black's dependency range must stay within its major-only `required-version`;
  update both when adopting a new major. Ruff remains exactly pinned. Use the same
  environment in editors and CI; do not enable preview/unstable formatting or `--fast`.
- For new or changed Python files, apply Ruff's `I` fixes, then Black, and check
  Black plus all configured Ruff rules (`E4`, `E7`, `E9`, `F`, `I`) before running
  the relevant tests. Use the
  commands in [Formatting](../tests/Testing.md#formatting), scoped to changed files.
  Keep formatting-only changes separate from behavior changes.
- Full-project checks include `.github/scripts`, the extensionless
  [aws-connect](../aws-connect) launcher, and the Python
  [PyInstaller spec](../aws_connect/project/aws-connect.spec).
  The root [aws-connect.spec](../aws-connect.spec) is RPM metadata, not Python.
  Keep the PR source filter aligned with this checked Python scope.
- PyInstaller supplies `Analysis`, `PYZ`, `EXE`, and `BUNDLE` when executing its
  spec. Keep their `F821` exceptions on the individual call lines; never ignore
  undefined names for the whole spec or whitelist them globally.

### Imports
- Follow [PEP 8](https://peps.python.org/pep-0008/#imports): standard library,
  third-party, then local imports, with blank lines between groups. `os` and `sys`
  have no special precedence within the standard-library group.
- Use Ruff's import sorting with the root `pyproject.toml` configuration; see
  [Import Style](../tests/Testing.md#import-style). Alphabetical sorting is the
  repository convention, not a separate PEP 8 requirement.
- Preserve required `__future__` placement, lazy/conditional imports, and imports
  after environment or `sys.path` setup. `entrypoint.py` intentionally defers Qt
  and app imports until crash logging and frozen/source path fixups are ready;
  its E402 exception is explicit in the Ruff configuration. Never hoist those
  imports merely to satisfy a style rule.

### Labels: `emojis` + `strings` (never hardcode)
UI text is composed from two `SimpleNamespace` objects in
[constants.py](../aws_connect/constants.py): `emojis` and `strings`.
Use `action_button` or `set_button_label` for action buttons; pass symbols and
labels separately. For menus, use `menu_label` or `button_menu_label`; always
include text and do not use a styled button's visible caption. Give actions in
the same button row or menu distinct symbols.

- Names are **generic by purpose**, not bound to a resource or to the glyph
  (e.g. `COMMAND`, `OK`, `STOP`), so one entry can be reused across contexts.
- Emojis are stored as **literal characters**, not `\u` escapes, so humans can
  edit them.
- Status indicators (`STATUS_OK`, `STATUS_ERROR`, `STATUS_UNKNOWN`,
  `STATUS_LOADING`) are emoji‑only.
- **Do not** reintroduce hardcoded emojis/strings in menus, dialog titles, or
  buttons — this was repeatedly cleaned up. Add a new entry to the namespaces.

### Paths: always OS‑aware, via `pathlib`
Never hardcode `~/.config` or `/`‑joined paths. Use the platform helpers in
[constants.py](../aws_connect/constants.py):
- Config dir: `%APPDATA%\aws-connect` (Win) / `~/Library/Application Support/aws-connect` (mac) / `$XDG_CONFIG_HOME` or `~/.config/aws-connect` (Linux).
- Log/state dir: `%LOCALAPPDATA%\aws-connect\logs` / `~/Library/Logs/aws-connect` / `$XDG_STATE_HOME` or `~/.local/state/aws-connect`.
- AWS files honour `AWS_CONFIG_FILE`, `AWS_SHARED_CREDENTIALS_FILE`, `AWS_SSO_CACHE_PATH` env overrides.

### Settings JSON
- Structure is **nested by category** (`aws`, `eks`, `s3`, `bookmarks`, `ssh`, `terminal`,
  `logging`, `window`, `resources`, `port_forward`) — not flat. See
  `DEFAULT_SETTINGS`.
- Defaults are applied with a recursive `_deep_update`; missing keys fall back
  to `DEFAULT_SETTINGS`. Keys the user never edits through the UI
  (internal/hidden settings) may be restructured freely — backwards
  compatibility is not required and migration shims are discouraged.
  **User‑customized data** (anything the user can change via the UI — e.g.
  column preferences, terminal configs, window geometry) must never be
  restructured in a way that silently discards a user's saved configuration
  without a migration path. When a key's category is unclear, treat it as
  user‑customized and provide a migration.
- Persisted JSON is written **indented** for human readability.
- Keep `save_settings` categories aligned with `DEFAULT_SETTINGS`, including
  `s3`, `bookmarks`, `ssh`, and `port_forward`, so every save preserves all application preferences.
- Apply validates, applies, and saves only the visible Settings tab without
  closing the dialog. Save commits all tabs and closes; Cancel discards only
  pending edits. Reset This Tab follows the visible tab, not JSON categories;
  Reset All Settings confirms first. Both stage defaults until Apply or Save.
  Keep all Settings tabs editable (About lives in Help) and preserve platform
  terminal defaults, kubectl detection, and preferences outside the dialog.
- `window.button_appearance` and `window.tab_appearance` independently select
  `symbol_only`, `text_only`, or `symbol_and_text` (default). Update existing
  widgets in place on Window Apply or Save. Symbol-only captions retain text
  tooltips and accessible names. Loading tabs still identify the resource in
  every mode; do not rebuild tabs or lose their order, selection, or loading state.
- `window.menu_appearance` selects `text_only` or `symbol_and_text` (default),
  independently of buttons and tabs. Read the saved mode when building menus.
- Use `detect_cli_path` for AWS CLI, kubectl, and OpenSSH on `PATH`. Settings,
  Help > About, and app resolvers share the session cache, including misses.
  Show results as placeholders; save only user-entered or selected paths.
  When SSH is enabled, an explicit SFTP client path takes precedence. If blank,
  prefer the resolved SSH executable's companion before `PATH`; share cached
  discovery with About. Report its path without running a version command.
- Column preferences (visible columns, order, widths, **sort criteria**) are
  persisted per resource type under `resources.column_prefs`. These are
  user‑configured data: if their schema must change, preserve existing saved
  layouts via an explicit migration rather than dropping them.

### Threading
- Long‑running work (AWS calls, kubectl, uploads, port‑forward monitoring) runs
  off the UI thread via `WorkerThread` ([workers.py](../aws_connect/workers.py)) or
  dedicated threads. **Never block the Qt event loop.**
- All progress, status, completion, and error messages from background actions
  must appear in the status bar or a non‑modal notification — **never** as a
  blocking `QMessageBox`. Modal dialogs are reserved for an explicit
  confirmation the user requests *before* a destructive or irreversible
  operation begins (e.g. "Delete this instance?"). Never raise a modal dialog as
  a result of a background thread finishing or failing, even if the user started
  that work from a button click.
- Show main-window-owned auth, error, expiry, and login-log dialogs through
  `AWSConnectAppQt._show_non_modal_dialog`. It adjusts native transient parents
  so active modal pickers do not block input, without changing QObject ownership.
- Startup/account/region resource-list errors share the main window's persistent
  **Loading errors (N)...** status-bar action; open plain-text, non-modal details
  only on request. Capture the explicit `load_context` generation through region
  follow-ups, credential preflight, and retries; use `_load_error_notifier` with
  `_start_worker(notify_error=...)` or S3's listing callback. Never infer grouping
  from other work being active. Manual actions keep their normal notifications.
  Successful reloads clear only their resource's matching context/generation;
  account/region changes reset the summary. Ignore stale failures and successes,
  retain unresolved errors through ordinary status updates, and do not clear them
  when details close.
- The RDS EC2 picker's Start and Refresh run in workers with captured
  profile/region/instance context. Guard both actions while either is pending,
  including auth recovery; restore controls on success or terminal failure and
  do not refresh a closed picker after Start finishes.
- SSO profile sync uses a bounded thread pool; size is `aws.sso_max_workers`
  (default 8).
- Guard against re‑entrant refreshes (e.g. repeated Ctrl+R) — a refresh in
  progress must not start another. Use a boolean instance flag (e.g.
  `self._refresh_in_progress`) set `True` before starting the `WorkerThread`
  and reset to `False` in **both** the `finished` and `error` handlers; disable
  the refresh action/button for the duration and re‑enable it in the same
  handlers.
- Any background `WorkerThread` that receives a botocore credential‑expiry
  error (e.g. `ExpiredTokenException`) must trigger the standard
  expired‑credentials login flow — the same flow used by port‑forward restarts,
  which drives profile-appropriate AWS login (see
  [aws_login.py](../aws_connect/aws_login.py)) and pauses the operation
  until login completes or the user cancels — then retry the failed
  operation once. If the user cancels login, login fails, or the single retry
  fails with any error, surface the error in the status bar and do **not** loop
  back into another login attempt.
- Auth recovery is owned by `AWSConnectAppQt._handle_auth_error` and its pending
  operation queue. Use `_start_worker` rather than prompting again in an error
  callback. `on_error` runs only on terminal failure, not while awaiting login.
  Coalesce concurrent failures into one non-modal prompt; preserve every
  continuation. Credential preflight and post-login STS verification run in
  workers. A recorded expiration is display metadata, not proof of validity.
- Capture profile/region for background status updates and preserve it through
  auth prompts, retries, and completion callbacks. Only publish messages for the
  selected context; stored/transient status restoration must enforce the same
  rule. A stale timer or cancelled login must not overwrite another account.
- Bulk auth recovery preserves completed results and retries only remaining
  identifiers. Port-forward timers must not duplicate pending restarts or
  reopen login after recovery was cancelled/exhausted; a new login re-arms them.
- S3 transfers use non-modal progress and completion callbacks. Drag staging
  uses a Qt event loop without `worker.wait()` so the drag receives real files.
  Preserve the operation's account, region, bucket, and destination on retry;
  rebuild credential-bound S3 clients before retrying. Validate download paths
  through [s3_paths.py](../aws_connect/aws/s3_paths.py), not raw key/path joining.

### Installed Package Contents
- Keep `aws_connect/project` out of installed package data. Retain its spec,
  requirements, and desktop/icon assets in source archives for package builds.
  Native and frozen builds copy the required desktop/icon assets explicitly;
  do not install source-build tooling under `site-packages`.
- Debian packaging installs into `/usr/lib/python3/dist-packages` and
  `/usr/bin`, not `/usr/local`. Legacy DEB upgrades may warn about non-empty
  old directories; never delete those directories or rewrite dpkg's database.
- Launchpad uses `debian/` and native Ubuntu build dependencies. Keep its
  launcher, Help, license, icons, and regression suite intact. Sign PPA source
  bundles only after same-repository release PR merges, with branch-scoped
  credentials. Upload one Ubuntu series per job and run the jobs serially
  without fail-fast, so only unaccepted suites need retries. Manual runs
  prepare unsigned bundles.
- Native Linux packages stage every PNG from
  `aws_connect/project/assets/icons/hicolor/<size>/apps/aws-connect.png` into
  `/usr/share/icons/hicolor/<size>/apps/aws-connect.png` with mode `0644`.
  Fail on an empty/missing source tree; keep native packaging and the staging
  regressions aligned. Preserve paths relative to `hicolor`; the source
  already contains `apps` directories, so do not add another layer.
  On openSUSE, build-require and require `hicolor-icon-theme` for directory
  ownership; do not claim the shared directories or disable OBS checks.
- The approved `hicolor/scalable/apps/aws-connect.svg` must also ship in
  native packages at `/usr/share/icons/hicolor/scalable/apps/aws-connect.svg`, mode `0644`.
  Fail if it is missing; install only this canonical SVG, not component/variant
  SVGs. It may retain editable text or editor metadata. Validate basic SVG
  structure, not tracing-style assumptions, path counts, or file size.
- Frozen builds use `hicolor/1024x1024/apps/aws-connect.png` from the icon asset
  directory for Linux and bundle it as `aws-connect.png` at the resource root
  for Qt fallback on every platform. Source-mode PNG fallback uses that same
  hicolor asset. Windows keeps its ICO and macOS its ICNS app icon. Keep spec and
  Qt resource names aligned. Resolve source icons relative to `qt_utils.py`.
- Windows/macOS freezing retains boto3/botocore service data only for `ec2`,
  `ecs`, `eks`, `rds`, `s3`, `ssm`, `sts`, `sso`, `sso-oidc`, and `signin`; preserve shared
  SDK metadata/certificates and `awscrt`. The source-only QtGui hook retains
  native Windows/Cocoa plus offscreen platforms and PNG/ICO/ICNS/SVG support;
  keep styles, platform themes, accessibility, and TLS plugins. Other platform
  and image plugins and Qt translations are omitted. Filter plugins before
  dependency discovery, not afterward. Include hooks in source archives only.
  Update executable spec/hook regressions when changing these lists. Linux
  freezing, bytecode optimization, and symbol stripping stay unchanged.

### Packaged Help
- Root-level `README.md`, `CONFIGURATION.md`,
  `AWS_PERMISSIONS.md`, and `LICENSE.md` are the canonical Help sources, shown as
  Overview, Configuration, AWS Permissions, and License tabs in that order.
  `setup.py` stages exact copies under `aws_connect/docs` during builds; the
  PyInstaller spec uses the same layout. Never maintain manual Markdown copies.
  Overview's Getting Started section links to the installation wiki; do not
  bundle the wiki content or add a separate Installation tab.
- Keep `LICENSE.md` byte-for-byte identical to `https://www.gnu.org/licenses/agpl-3.0.md`;
  do not add guide navigation. RPM uses `%license`; DEB also stages an exact copy
  under `/usr/share/doc/aws-connect/LICENSE.md`. Python metadata includes the license.
- Help's final About tab contains live diagnostics, not another Markdown resource.
  Refresh its captured settings when showing Help. Include settings, log, and
  crash-log paths, but no active profile/region. Run CLI version checks lazily in
  workers; preserve search, copy, reopen focus, and no-login access.
  Show optional `awscrt` under Python packages using its module version, which
  needs no frozen distribution metadata; use `(not installed)` only if absent.
- Root guides are user-facing: README owns the overview and regular workflows;
  the installation wiki owns prerequisites/install/launch; Configuration owns AWS
  profiles/login and app preferences; AWS Permissions owns authorization and
  administrator setup. Keep design decisions and implementation details here
  or in existing developer guides such as `aws_connect/project/README.md`.
  Use consistent guide navigation and Contents sections with relative local
  links. External destinations such as Releases need absolute HTTP(S) URLs.
- Adding, removing, or renaming a guide requires synchronized Help names/tab labels,
  setup/manifest/frozen resources, RPM/DEB checks, workflow filters, and
  regressions. Keep user warnings and saved-customization guidance when moving content.
- Source/editable runs may read canonical files relative to the module, not CWD.
  Installed/frozen builds must contain their resources. Keep Help available
  before login, parentless, non-modal, and reusable. Focus the current document
  when showing Help; Close must not be a default button. Route only known local
  document links; do not load arbitrary file URLs or fetch embedded resources
  automatically.
- External HTTP(S) links show destination URLs in native Qt tooltips; local
  document/heading links and non-link text stay tooltip-free. Preserve URL
  encoding and keep tooltip handling separate from link routing.
- Separate list items, fenced code blocks, and continuation paragraphs with
  blank lines in bundled Markdown; Qt otherwise misnumbers items and leaks code
  formatting. Test rendered document structure, not only plain text.
- Changes to any of the four bundled documents trigger versioning, builds,
  stable promotion, and PR tests. Keep all workflow path filters aligned.
  Other `.github` documentation retains the existing doc-only skips.

### Perceived startup speed
Show the window **first**, then do credential checks and resource/region/profile
loading deferred (`_initialize_after_show`). Status/progress goes to the **status
bar**, not blocking dialogs or banners.

### Keyboard priority
Main-window shortcuts (type-to-filter, Escape, Ctrl+R) run only when
`QApplication.activeWindow()` is the main window and no popup or modal dialog
is active.
Let Qt dispatch keys to context menus and dialogs first; Escape must dismiss
them without clearing an underlying resource filter.

Let the focused **Loading errors** status action handle Space natively instead
of forwarding it to the resource filter.

Keep `QLineEdit` signals enabled when clearing resource filters: Qt's native
clear-button visibility depends on `textChanged`. Blocking signals can leave
the button visible on an empty field. Regressions must check button visibility
after navigation, not just empty text, using the real shared search setup.
Wait for native button state with a bounded Qt event loop, not private animation
discovery: older Qt versions create clear-button animations without a parent.

### Resource counts
- Flat views (EC2, RDS, S3, Bookmarks) use `format_tree_count` for the visible
  row count beside the search field. EC2 and RDS count instances; Bookmarks
  counts bookmarks and shows the selected count separately in removal mode.
- ECS/EKS drill-down views show the visible, enabled item count in each level heading.
- Counts reflect filtered results only; disabled empty-state placeholders are excluded.
- S3 uses `bucket(s)` at the root and `item(s)` inside a bucket.
- When more than one resource is selected, append the selected count to the flat count or Container heading.

### Bulk resource actions
- EC2 and RDS tables support extended selection. ECS/EKS support extended selection only in the Container column; parent drill-down columns remain single-selection.
- Connection actions lead the EC2 button row; Port Forward precedes Start/Stop
  on both EC2 and RDS. Use separators between EC2 context menu groups in this
  order: Connect (primary, optional alternate, SFTP), Download/Upload, Port
  Forward, Start/Stop, Copy Commands, and Info. Omit absent groups. RDS separates
  Port Forward, Start/Stop, and Info. Always offer the AWS shell copy, add SSH
  when enabled in primary-first order, and put the SFTP copy last when available.
  SFTP transfers require exactly one selected running instance; interactive
  SFTP follows EC2 Connect eligibility.
- Enable an action when any selected resource is eligible, and target only eligible rows. Confirmations, bulk warnings, progress totals, and polling use that same subset. Eligibility uses displayed/cached metadata; Refresh reconciles changes made outside the app. Keep AWS error handling for state races and permissions.
- EC2 Start requires stopped; Stop requires running; instance-store root volumes cannot Start/Stop. RDS Start requires stopped; Stop requires available. Exclude cluster-managed/Aurora instances from instance-level Start/Stop, and replicas, replica sources, and Multi-AZ SQL Server from Stop.
- EC2 Connect requires running. ECS Connect requires a running task/container, enabled ECS Exec, and a running ExecuteCommandAgent. EKS Connect requires a running selected container in a non-completed pod, not readiness or health. A terminating pod with a running container remains connectable.
- Buttons, menus, Copy Connect, and direct callbacks share eligibility predicates. Ineligible or empty callbacks return silently before confirmations, AWS calls, or terminal/dialog launches. Info remains available. Port Forward requires exactly one running EC2 or available RDS instance; RDS also requires an endpoint.
- Flat-table rendering blocks selection signals; recompute action buttons explicitly after rendering so refresh/filter changes cannot leave stale actions enabled. Keep eligibility metadata in private payload fields, not new visible columns.
- Bulk EC2/RDS API calls run in `WorkerThread`. Ignore only service-specific already-in-state errors; aggregate and surface all other failures non-modally. Never force-stop EC2 from cached UI state.
- `resources.bulk_action_warning.enabled` defaults to `true`; `threshold` defaults to `10`. Warn only when the affected count is greater than the threshold. Stop always retains its destructive confirmation.
- The generic bulk warning does not apply to S3, whose operations have their own dialogs.

### Bookmarks
- Context menus bookmark only the clicked row. Resource-tab Bookmark buttons
  append eligible, unsaved selections in one save; ECS/EKS use the last
  selected column. Never bookmark synthetic groupings or stale listings.
  Keep an ordered local list keyed by profile, region, resource kind, and stable
  ancestry. Match EKS pods/containers by pod UID and S3 folders/objects by literal
  prefix/key. Do not save credentials, kubeconfig paths, or actionable cached state.
- Use single selection except in the explicit removal mode. Reorder only in
  the unfiltered, ascending `#` view.
  Entering Bookmarks, including startup restoration, preserves an existing
  selection; if none, select the first visible row in the current sort order.
  After successful single removal in Bookmarks,
  select the next visible row, or the previous one when deleting the last.
  Leave selection empty only when no visible rows remain in those cases.
  Edit precedes Remove in the button row and Bookmarks context menu. Rename
  only the name, preserving identity, order, and other selections. The non-modal
  edit dialog has read-only Type, Account, Region, and Target fields; do not
  repeat Name in the details. Preserve full identities and literal search text
  in Target. F2 edits only the Name cell
  without its resource symbol; Enter saves and Escape cancels. Reject blank
  names, preserve double-click navigation, and update rows only after a
  successful settings save and native inline-editor completion.
  After a successful removal in Bookmarks, focus the list before disabling
  the removal button. Do not move focus when removing from a resource tab.
  In normal mode, plain Delete in the list uses the same confirmation as the removal button
  and Bookmarks context menu. Confirmation defaults on; persist the opt-out
  together with the removal only after the user confirms. Resource-tab
  context menus keep their existing removal behavior.
  Auto-size `#` to its contents and preserve other columns' saved widths.
  Shorten ARNs only in tooltips; keep full identities and literal S3 paths.
  Show EC2 and RDS resources as **Instance** and saved filters as **Search**.
  Show ECS/EKS/S3 kinds in the Type column. Use **S3 Bucket**, **S3 Object**,
  and **S3 Prefix** without changing the saved kinds.
  Connect on double-click and ephemeral bookmarking default off. Turning off
  ephemeral bookmarking or resetting preferences must not remove existing bookmarks.
- Ctrl-click **Remove** (Command-click on macOS) enters
  native extended selection, keeping the current row. Only Remove Selected and
  Cancel are available as bookmark actions. Keep filtering and sorting; exclude
  hidden rows, and return focus from the search field on Enter without changing
  the selection. Don't let right-click, F2, or double-click invoke normal actions.
  Esc clears a nonempty filter first and exits only when the filter is empty;
  ignore key auto-repeat and preserve dialog/popup priority.
  Cancel, tab exit, and success restore single selection without clearing
  the filter or changing the sort. Restore the original row only if it survives
  and is visible. Confirm the exact selection count once, even for one row or
  when normal prompts are off. Save the selected keys in one settings update,
  keeping the survivors in order. Declining or failing to save leaves the
  selection in place.
- Search bookmark buttons share the resource **Bookmark** caption and symbol,
  with a search-specific tooltip and accessible name. Keep them disabled for
  blank filters. Capture the exact filter, profile, region, tab, and S3
  breadcrumb before prompting for a name.
  Store S3 breadcrumbs literally as the second `path` component of `kind: search`.
  Include the breadcrumb in search identity; keep older searches without one
  usable. Reject a folder from a stale account/region. Restore the S3 location
  before listing, including through credential checks or lazy client setup, and
  apply the normal search signal. Do not save resource selection.
- Only **Go To** selects another account, region, tab, or row. Resource menus
  and handlers share eligibility and take explicit targets for bookmark actions.
  Selecting a bookmark does not fetch metadata. Connect from saved routes using
  cached eligibility, not a remote listing. EKS checks the named pod's UID in
  the terminal before exec. Go To opens the destination immediately and loads
  only missing listings before selecting the row. Clear only the destination
  resource tab's filter, with signals enabled, before restoring resolved rows;
  saved searches restore their own filter. After selecting an ECS/EKS
  non-container row, run its native drill-down action; never activate a container
  connection from Go To. Suggest removal for a missing resource; never remove
  it automatically. Keep live checks for other remote actions, never retry after
  another profile's login, and ignore stale navigation.
  Generate EKS kubeconfigs atomically, with distinct paths per profile, region,
  and cluster so bookmark and browser lookups can run concurrently.

### Signals (cross‑platform)
Graceful SIGINT/SIGTERM/SIGQUIT handling lives in
[signal_handler.py](../aws_connect/signal_handler.py). `signal.SIGQUIT` does not
exist on Windows — **guard every reference** with `hasattr(signal, "SIGQUIT")`
before using it. This is a global rule, not specific to terminal launching.

## AWS / SSO specifics

- Profiles with any `sso_*` fields, including `sso_session`, use `aws sso login`;
  other profiles use `aws login` (CLI >=2.32.0). For non-SSO profiles, check the
  CLI version before launching login; reject older or unparseable versions and
  report the required minimum non-modally in the status bar. Incomplete SSO
  stays an SSO failure. Only SSO profiles enter SDK-backed sync; IAM login
  targets one captured profile/region and requires
  `SignInLocalDevelopmentAccess` permissions.
- Create resource sessions through [session.py](../aws_connect/aws/session.py).
  Prefer native SDK login credentials only when the provider and usable CRT are
  present; otherwise login-session profiles and their source chains use a
  session-local CLI export provider. Missing capability permits fallback;
  authentication/permissions/network failures do not. Never rewrite user AWS
  files, remove existing keys, or install private SDKs to enable compatibility.
- CLI exports resolve the entire original profile, defer until credential use,
  and refresh through botocore. Session/client setup must not launch exports on
  the Qt thread. Preserve configured CLI paths and AWS/platform environment,
  validate external JSON without logging credentials, and keep non-expiring
  higher-priority static credentials valid without inventing an expiration.
- Verify console-login credentials with STS in a worker; do not require a shared
  credentials-file section or infer login expiry from refreshable access tokens.
  Pass the captured region, close CLI stdin, and never automatically approve
  identity replacement. Cancellation stays active until its worker settles.
- Non-SSO markers stay unknown until successful worker verification; saved keys
  or missing expiry are not proof of validity. Carry only method/expiry metadata
  with verification results and accept it on Qt completion for the captured
  context. Reset it on reload/login/failure; reject stale or cancelled results.
  Display refreshable credential expiry separately from login-expiry warnings.
- **Credential check before listing resources**, not after. Don't show a login
  dialog while resources are already loading.
- Login-provider implementation details stay internal; **user-facing text says
  "AWS Login" / "AWS SSO Login".**
- Per‑profile credential status is tracked as **known‑valid / unknown / failed**
  with emoji markers in the Account dropdown, plus on‑select revalidation. This
  logic is subtle — read the SSO‑cache status code in `app.py` before touching it.
- Distinguish `sso_region` (used only for SSO login) from `region` (initial
  default region for an account; fall back to `us-east-1`).
- Regions are discovered via `ec2.describe_regions` and grouped by Geography in
  the dropdown. Geography headings are not options: `FilterComboBox` must honor
  both `ItemIsEnabled` and `ItemIsSelectable` for mouse selection, filtering,
  and keyboard commits. Exclude headings from non-empty filter results; restore
  them when cleared. Account id comes from `sso_account_id` in `~/.aws/config`
  (no STS call needed) and is shown as a tooltip.
  Cache late region discoveries and static fallbacks under their captured profile,
  but update the dropdown or consume `_refresh_after_regions` only when that
  profile is currently selected. Never apply another account's late region list.
- Paginate all AWS list calls (EC2 reservations/instances, RDS, ECS).
- Resource caching: once loaded for an account/region, don't refetch on return.
  Auto‑refresh is an opt‑in setting, **off by default**. Cache entries are keyed
  by `(profile/account context, region)`; switching the active account or region in the UI
  does **not** invalidate the previous selection's entry — cached data stays
  available if the user switches back. Only an explicit refresh action or a
  logout/login invalidates entries. Cache invalidation cascades parent→child
  **only** for ECS (clusters→services→tasks) and EKS (clusters→nodes/pods):
  refreshing a parent node invalidates its children. EC2, RDS, and S3 each use
  the flat per‑`(profile/account context, region)` pattern — the whole result set is a single
  cache entry, invalidated as a whole. Port‑forward sessions are **not** cached;
  their state is live process state only.
- S3's per-context cache holds root/prefix listings. Explicit Refresh invalidates
  that entire context, not other accounts. Older botocore models lacking the
  S3 `BucketRegion` parameter use local bucket-location filtering.
- S3 tree Ctrl+C and Copy S3 URL use the same selection formatter. Buckets copy
  as `s3://bucket` without a trailing slash; preserve literal folder prefixes and
  object keys and separate multiple URLs with newlines.
- `s3.item_order` selects `folders_first`, `files_first`, or `mixed` (default).
  Group priority stays fixed for ascending/descending sorts on every column;
  sort within each group normally and leave bucket-list sorting unchanged.
  Settings Apply on the S3 tab or Save re-sorts existing rows locally without
  replacing selections,
  filters, context, cache entries, or column preferences; Cancel leaves them alone.
- S3 address navigation uses native PyQt breadcrumbs/editor, not KDE dependencies.
  Keep breadcrumbs text-only with `/`-suffixed bucket and folder labels, leaving
  object names unchanged. Use native padding/overflow rather than styling overrides.
  Ctrl+L/Alt+D are S3-scoped; Escape cancels editing without clearing the filter.
  Parse AWS-style `s3://bucket/prefix/` literally: preserve key case, spaces,
  percent signs, query/fragment characters, and repeated slashes; never URL-decode
  or filesystem-normalize keys. Keep slashless paths unchanged until the listing
  worker resolves them: prefer exact objects through bounded `ListObjectsV2`,
  otherwise list the slash-terminated folder. Explicit trailing `/` means folder.
  For exact objects, list the whole parent prefix with the existing paginator
  and select only the requested key; the address and visible listing must match.
  Require parent-prefix listing permission, not `HeadObject`/download permission,
  and propagate errors rather than falling back to a partial object view. Keep
  object navigation's selection metadata cached under its requested key, separate
  from ordinary folder listings. Retain targets through
  lazy client setup, reuse workers/auth/cache, and clear stale rows/selections
  when changing location.

## Terminals & SSM

- Terminal launching is centralized in
  [terminals.py](../aws_connect/terminals.py); each terminal has a configurable
  `exec_flag`, optional `title_args` on supported emulators, and optional explicit
  `path` (empty = automatic discovery). Defaults live in `KNOWN_TERMINAL_EXEC_FLAGS`,
  `KNOWN_TERMINAL_TITLE_ARGS`, and `get_default_terminal_configs()`. In Settings
  > Terminal, title arguments accept `{title}` as an inline placeholder; if it
  is absent, the title is appended as a separate argument. An empty template
  disables titles. Existing saved configs missing `title_args` inherit the
  default for their terminal without losing other customized settings.
- Terminal-list Edit/Remove/Up/Down buttons follow `selectedItems()` via
  `itemSelectionChanged`, not `currentItem()`: clearing selection can retain
  the current row. Initialize them disabled; Up/Down also respect row boundaries.
  Recompute on model insertion/removal/move/reset, including drag reordering.
  Button moves preserve selection and the complete entry; Apply on the Terminal
  tab or Save persists order.
- Terminal availability is an explicit background check using the launch resolver,
  never a test launch. Cache found/missing/error results per `(name, path)` in the
  app-owned controller for this run, across Settings Apply/Save/Cancel/reopen. Keep
  status out of saved configs and launch selection; name/path edits use their own
  cached identity, while order/argument edits preserve results. Only found rows
  show `emojis.STATUS_OK` at the end of the label, after launch flags and path;
  tooltips distinguish the other states. Keep a standard **Check** button in the
  action row, with the accessible name **Check availability** and a state-aware
  tooltip. Disconnect closed views, retain workers through native thread
  completion, and defer app exit
  asynchronously while a cancelled scan settles. Windows alias probes stay bounded
  and console-free.
- Linux defaults include Ghostty before kitty and `x-terminal-emulator`, without
  changing saved terminal lists. Resolve Ghostty through explicit paths or `PATH`.
  On Linux/macOS, its invocation uses `--title={title}` before `-e`, followed by
  separate `bash`, `-c`, and wrapped-command arguments with the POSIX exit policy.
  Ghostty's `-e` disables shell expansion; never pass a whole AWS command as one
  executable name.
- For empty terminal paths on macOS, resolve `PATH` first, then Ghostty/iTerm/kitty/
  WezTerm/Alacritty/Tabby/Contour
  bundles in `/Applications` and `~/Applications`, in that order. Bundle names
  and executables live in `KNOWN_MACOS_TERMINAL_BUNDLES` in `constants.py`.
  Preserve explicit paths, terminal priority, and saved launch arguments; do not
  rewrite settings to enable discovery.
- On Linux, resolve kitty on `PATH` before checking
  `Path.home() / KITTY_LINUX_RELATIVE_PATH` (`.local/kitty.app/bin/kitty`).
  A missing explicit path skips that entry rather than substituting an install.
- kitty is supported on Linux/macOS only. Put it before `x-terminal-emulator`
  or `osascript` in new defaults; never silently extend saved terminal lists.
  Its default empty `exec_flag` uses positional `bash`, `-c`, and wrapped-command
  arguments. Expand `--title={title}` before the child command on both platforms.
  Reuse the POSIX keep-open wrapper, not `--hold`, which also holds successful
  commands open. Preserve nonempty custom flags and intentional empty titles.
- WezTerm, Alacritty, and Tabby are cross-platform; foot and Tilix are Linux-only.
  Skip foot without a Wayland display/socket or Wayland session type. Add new
  defaults before OS fallbacks without rewriting saved lists or old relative order.
  Keep terminal-specific argument construction in
  [terminal_commands.py](../aws_connect/terminal_commands.py), not new dispatcher branches.
- Monstar is Linux/Wayland-only and uses direct `-e` child arguments, not its
  shell-expression `--` mode. Ptyxis and QTerminal are Linux-only. Ptyxis uses
  `--standalone --new-window --`; QTerminal uses `-e`. Monstar/Ptyxis accept
  `--title={title}`; QTerminal has no supported resource-title flag.
- Contour is cross-platform and uses `terminal execute` followed by separate
  child argv, never `-e`. Add the explicit `execute` program marker to saved
  templates if absent, without changing settings or custom profile options;
  bare program names trigger older Contour's fallback-parser warning.
  Its macOS bundle is `contour.app/Contents/MacOS/contour`; Windows
  release builds use the GUI `contour.exe` through PATH/custom-path discovery.
  Leave its title template empty. Reuse shared POSIX/Windows lifecycle wrappers
  and preserve user session/hold preferences; do not force daemon options.
- WezTerm uses `start --always-new-process --`, Alacritty `-e`, foot positional
  child arguments, and Tabby `run`. Bind each Tabby child argument as a separate
  `--command=<argument>` option: plain child flags are otherwise consumed by
  Tabby's parser, and `run --` leaves its command array unset. Normalize the old
  saved `run --` default at launch without rewriting settings or custom flags.
  Keep child arguments separate except for
  Tilix, whose `-e` takes one `shlex.join`-serialized child command. Escape Tilix
  title markup; its `--title` controls the pane caption, not the OS window.
  WezTerm and
  Tabby have no supported resource-title flag; leave their title templates empty.
  Do not disable Tabby's native Run/Cancel prompt or promise a separate window;
  it can reuse an existing window. Preserve Tilix's instance preferences too.
- Windows GUI launches for these terminals use a direct `Popen` argv and encoded
  PowerShell child commands, not an intermediate `cmd.exe` or alias launcher.
  Resolve WezTerm's GUI executable, not its console CLI. Known GUI names/install
  locations live in `KNOWN_WINDOWS_TERMINALS`. WT inner-shell lookup must include
  only `pwsh`, `powershell`, and `cmd`, never other GUI emulators. Malformed new
  exec templates warn and decline launch rather than raising from a Qt callback.
- **Successful** connections should auto‑close the terminal; **failed** ones stay
  open so the user can read the error. Keep this behaviour consistent across OSes.
- Interactive connect sessions should pass a descriptive `terminal_title` when
  launching a terminal (`EC2`: server name, `ECS`: container name, `EKS`:
  `<pod>/<container>`). Apply titles only for terminals that support explicit
  title arguments; unsupported terminals must ignore titles without failing.
- SSH over SSM is opt-in for running EC2 instances. Label the native Session
  Manager shell **Connect**, or **SSM** when **SSH** is primary. Capture the
  selected profile, region, instance, remote port, and resolved AWS executable
  in `AWS-StartSSHSession`'s OpenSSH ProxyCommand. Preserve literal percent
  characters through OpenSSH expansion, use `/bin/sh` on POSIX and native argv
  on Windows, and prevent connection reuse from bypassing that proxy. Don't
  edit SSH config or weaken host-key checks. Windows SSH clipboard commands use
  `Start-Process` with one native argument string to preserve nested proxy quotes;
  the normal terminal launcher and other clipboard commands stay unchanged.
- SFTP uses the same captured SSM route as SSH, with `-S` for the resolved SSH
  binary and compatible OpenSSH options only. Uploads batch files and folders
  in one session, preserving names and detecting which sources need recursion.
  Use one read-only Qt filesystem picker for mixed file and folder selection;
  native file and folder dialogs expose separate selection modes.
  Dropping local paths adds them to the upload list without starting a transfer
  or moving any local files.
  Downloads accept either type. Use nonrecursive `get` over an existing regular
  file: OpenSSH can report success for an empty directory over that file.
  Confirm possible overwrites by default.
  Save the warning opt-out from the confirmation only when the user proceeds.
  Always validate existing local download trees without following links. Serialize literal
  paths for OpenSSH's batch parser separately from shell quoting. Preserve tty
  authentication and failure status; Windows creates and removes a UTF-8
  batch file inside the launched terminal to avoid legacy console encoding.
- ECS `execute-command` and EKS `kubectl exec` start `/bin/sh -c` and switch
  to `/bin/bash --login` only when bash exists in the container. Keep the EKS
  remote script as one argv element; quote only when crossing a shell boundary.
- Windows is fiddly — satisfy all of the following when launching terminals:
  1. Use `wt` with its default profile and omit `--profile` entirely, **unless**
     the user's `terminal` config supplies an explicit profile — in that case
     append the configured `--profile` value.
  2. Use **double** quotes for all argument quoting — never single quotes.
  3. Launch the terminal process directly, not via an intermediate `cmd.exe`
     shell, to prevent console flashes.

  (Guarding `signal.SIGQUIT` with `hasattr(signal, "SIGQUIT")` is a global
  Windows rule covered under signal handling, not specific to terminals.)
- Port forwards create SSM sessions through `create_session` in a worker and
  retain the exact session ID before launching `session-manager-plugin` directly.
  Preserve the launch's profile, region, CLI path, and unique Reason marker across
  retries. Match AWS CLI's version-dependent plugin handoff: modern plugins receive
  the response through the environment; legacy plugins retain compatible argv.
  Never log the response/token. Suppress sensitive SDK request/response logs only
  for the creating thread/call, restoring its state on success or failure; do not
  change global SDK logging levels or remove another worker's protection.
  Drain both output pipes and bound captured stderr.
- Cleanup uses the recorded session ID without DescribeSessions. Only an unknown
  ID may trigger bounded, best-effort discovery; require the unique launch Reason,
  expected document, and plausible timestamp, and reject ambiguous matches.
  Never select a session merely by nearest time. Discovery denial/failure must not
  block local stop, restart, or exit, or trigger a cleanup login loop; report
  unconfirmed cleanup non-modally. Keep DescribeSessions optional in permissions.
- Start, manual/automatic restart, removal, stop, and exit use background jobs.
  Clean old generations and late starts after removal; retain workers until native
  `QThread.finished`, not just the custom result signal. Defer both normal and
  signal-driven exit until jobs settle. Port forwards remain live process state,
  tracked in **Port Forwards**, with `port_forward.auto_restart_default` unchanged.
- A background port‑forward restart that fails due to expired credentials must
  trigger the standard expired‑credentials login flow.

## Security practices

- EC2/ECS/EKS connection builders return literal argv. Preserve it until launch
  or clipboard serialization; use `format_shell_command`, never interpolate
  profile, region, resource, context, or path values into scripts. POSIX uses
  `shlex.join`. Native Windows launches use escaped PowerShell literals and
  `ProcessStartInfo` with `UseShellExecute=False` and `list2cmdline` arguments;
  route cmd.exe through an encoded PowerShell child so `%`/`!` stay data.
  Launch resolved PowerShell and custom Windows executables directly with argv.
  Keep the shell-based launch fallback for Windows app execution aliases only.
  Preserve native exit status. Copied Windows connections target PowerShell.
  Raw command strings are trusted internal scripts only; terminal paths and
  exec templates are trusted local configuration. Base64 is transport, not
  sanitization; argv-mode `Popen` alone does not secure an explicit child shell.
- Keep clipboard/display formatting separate from launch scripts.
  `format_shell_command(..., powershell=True)` emits readable PowerShell CLI
  commands: retain safe bare arguments, escape/quote other values, and prefix
  quoted executables with `&`. Never copy `ProcessStartInfo` or encoded launch
  wrappers; retain them only in the terminal execution path.
- Info's `_build_describe_command` builds literal AWS/kubectl argv, then uses
  `format_shell_command` for the target shell. Preserve its serialized-string
  return value for dialog display, command deduplication, and clipboard actions.
  Copied Windows describe commands target PowerShell too.
- Keep [AWS_PERMISSIONS.md](../AWS_PERMISSIONS.md) aligned with actual app/CLI calls.
  Distinguish login, caller policies, target-side roles, Kubernetes RBAC, and
  conditional KMS/resource policies. Keep examples organization-neutral and
  separate read, write, deletion, shell access, and administrator provisioning.
- Wrap **all `json.loads`/JSON parsing of external input in try/except.** Treat
  any JSON read from disk — settings file, SSO cache, AWS config — as external
  input, since it may have been hand‑edited or corrupted; only in‑memory
  round‑trips the app both serializes and immediately deserializes may omit the
  guard. In the except block, log the failure at WARNING level with the source
  identified (e.g. `"Failed to parse SSO cache file {path}"`) and return a safe
  empty default (e.g. `{}` or `[]`) — do not silently `pass` or re‑raise.
- Never pass user‑controlled values into `urllib` URL openers; hardcode/validate
  hosts (PyPI version checks).
- Avoid `exec`/`eval` on untrusted strings.
- `gh api --slurp` cannot be combined with `--jq` or `--template`. Parse its
  paginated output with a separate jq/Python process; use `pipefail` for shell
  pipelines so API failures cannot be hidden by successful JSON processing.
- In GitHub workflows: never iterate changed‑file lists unquoted; don't use
  `github.actor` for authz (use `github.event.pull_request.user.login`); don't
  pass `github.head_ref` directly into `run:` shell.
- Don't use `sudo` on remote hosts — assume the user has no elevated rights.

## CI/CD & versioning

See [CICD.md](CICD.md). Key rules:

- Use `NyxAidios` for authenticated `gh` calls to this repository without
  changing the global GitHub CLI account. Git's SSH identity is separate.
- **Single source of truth for version:** [aws_connect/__version__.py](../aws_connect/__version__.py),
  synced to [aws-connect.spec](../aws-connect.spec) and [setup.py](../setup.py) by
  `.github/scripts/sync_version.py`.
- **Patch version auto-increments on eligible pushes to `dev` via GitHub Actions.**
  The initial push that creates `dev` does not bump the snapshot version.
  To start a minor/major release at patch zero, set a two-component version
  (`0.4` for `0.4.0`, `1.0` for `1.0.0`), run the sync script, and commit all
  three version files. Wait for the action's normalization commit and pull it
  before opening the `dev` -> `test` PR. Setting `0.4.0` directly instead yields
  `0.4.1`. The sync script must normalize two-component RPM changelog versions
  too. See the "Major and Minor Version Changes" section in
  [CICD.md](CICD.md).
- **Branch flow is enforced: `dev` → `test` → `main` via same-repository PRs.**
  `test` builds packages; `main` promotes the tested pre‑release to a stable
  release. Back-merges use `GITHUB_TOKEN` unless a repository-scoped GitHub App
  is configured for a branch ruleset bypass.
- Use [the shared release merge check](workflows/verify-release-merge.yml) on
  pushes to `test` and `main`. Require the exact merge SHA and same-repository
  source and target branches; use its PR number for comments. Keep Copr/PPA
  environment rules branch-only, with no `refs/pull/*/merge` allowance.
- Manual `build-packages.yml` dispatches accept any selected branch or source
  `ref`, resolved once to a shared checkout SHA. Default to Windows/macOS;
  allow either platform alone. Keep these builds artifact-only:
  30-day downloads, Actions run-number filenames, no release/tag creation or
  release baseline. Preserve PR and weekly dependency publishing, including
  manually dispatched weekly calls with `scheduled: true`. Build jobs use
  `contents: read`; only the release job grants `contents: write`.
- **Skip building and version bumps** for doc/CI-only changes (`.github/**`,
  `.gitignore`). Root-level `README.md`, `CONFIGURATION.md`,
  `AWS_PERMISSIONS.md`, and `LICENSE.md` are application
  resources and trigger normal builds,
  versioning, validation, and stable promotion. The Python validation matrix
  runs for relevant changes on PRs to `dev` and `test`.
- Keep required check `validate` as a stable non-matrix gate over `enforce`,
  `filter`, and `validate-python`. Reject failed/cancelled/missing results; allow
  the skipped Python matrix only after a successful doc-only filter.
- Dependency Review is advisory on PRs to `dev` and `test`; workflow changes
  also run the separate, checksum-verified `actionlint` check. Keep both
  read-only and do not make them or CodeQL required before verifying their
  results on the release branches.
- Keep the importable [test ruleset](rulesets/test.json) and
  [main ruleset](rulesets/main.json) aligned with the required workflow checks.
  Import `test` disabled and without bypass actors; select the sync App in
  GitHub before enabling it. `main` has no bypass, and `dev` stays writable
  for version bumps.
- Build/promotion PR comments require `pull-requests: write`, not
  `issues: write`. Keep that grant in the weekly reusable-workflow caller too;
  retain its `issues: write` for failure notifications. Reusable workflows
  cannot elevate the caller's token permissions.
- GitHub packages only the Windows `.exe` and macOS `.app` archive. Stage the
  tested platforms independently; do not make one test publisher depend on the
  other build. Require the exact nonempty binary and matching manifest before
  promotion. Use one stable `vX.Y.Z` release with append-only downloads; never
  replace or delete an installer referenced by a package manager.
- Keep version-independent WinGet metadata, including `PrivacyUrl`, in
  [.github/winget/](winget/). [WinGet updates](workflows/publish-winget.yml)
  are manual on `main`; render manifests from the highest Windows build of
  the exact stable release, verify its public digest before uploading the
  artifact, and never commit the generated files. Preview is credential-free
  for upstream submission and supports updating the initial PR manually.
  Only submit automatically when the package already exists upstream; skip
  listed or pending versions, and never replace their hashes for a rebuild.
  Keep the PR token in the main-only `winget-stable` environment.
- Copr builds Fedora 44/45 x86_64 in both channels and Rawhide x86_64 only
  in test. All use the pinned release commit and `.copr/Makefile`.
  Launchpad builds Ubuntu 24.04, 26.04, and 26.10 from signed
  source uploads. Keep the native regression gates in RPM `%check` and Debian
  packaging. Dependency-only GitHub releases do not rebuild the native packages.
  Declare the Copr environments on the jobs that read `COPR_CONFIG`; share the
  shell script rather than inheriting repository secrets in a reusable workflow.
- Keep the local container build helper's Fedora targets aligned with Copr.
  [OBS uploads](CICD.md#publishing-opensuse-and-arch-packages-with-obs)
  use one exact tag archive for openSUSE Tumbleweed/Slowroll and Arch x86_64.
  The opt-in job uses `osc` after a verified merge and stable promotion,
  requires the tag to point to that merge, and keeps its SSH key in the
  `main`-only `obs-stable` environment. Do not use SCM Sync, overwrite a
  published version, or submit during weekly or manual desktop promotion.
  Retain Fedora's macro path, use openSUSE's native Python providers, and
  render Arch's version and SHA-256 from the same tag. No PyPI dependencies
  are downloaded in native package builds.
- PyInstaller spec: [aws_connect/project/aws-connect.spec](../aws_connect/project/aws-connect.spec)
  (entry point is `aws_connect/entrypoint.py`, which fixes `sys.path` for frozen
  builds). Use it via `pyinstaller --clean ...`.
- Be mindful of Windows console encoding (`cp1252`): avoid bare non‑ASCII (e.g.
  `\u2713`) in scripts that print to stdout on Windows.
- Every Windows/macOS build captures installed versions, including `awscrt`, before freezing and
  publishes a validated per-platform `dep-versions.json` with the binaries.
  Promotion preserves the manifest bytes under a platform/build-specific name
  on the stable release. Never substitute a PyPI scan or attach Linux binaries.
- Version comparisons name the newest published non-draft release, including
  pre-releases, for each applicable platform. Missing, legacy, or corrupt
  metadata means `N/A` and a rebuild, not fallback to older metadata for that
  platform. Skip dependency-only builds until a stable release exists on `main`.
  Delete only the test releases that were promoted.

## Working style in this repo

### Test maintenance
- Every behavior change must add/update the relevant regression in [tests/](../tests/)
  in the same change. For a bug fix, reproduce the failure before changing the
  implementation, then rerun that check and the full suite. Extend an existing
  responsibility-focused module before creating another test file.
- Retain `unittest`-style tests and the shared [Qt helpers](../tests/qt_test_helpers.py).
  Pytest is the canonical runner. For development, install with
  `python -m pip install -e ".[test,dev]"`;
  run `QT_QPA_PLATFORM=offscreen python -m pytest`. Coverage is reported, with
  no default percentage gate. See [README.md](../tests/Testing.md).
- Packaging regressions import setuptools directly, so the `test` extra must
  include `setuptools>=64.0`. Build-system requirements are installed in pip's
  isolated build environment, not necessarily in the environment running pytest.
- Linux jobs using pip-installed PyQt6 must install Qt's shared-library
  prerequisites before collecting tests; offscreen mode still needs EGL/OpenGL.
  Keep the PR dependency step and its build-script regression in sync.
- Read repository text fixtures with explicit `encoding="utf-8"`, not the Windows
  locale. Compare resolved paths when temporary directories may use short names;
  symlink mocks must match the canonical destination used by the implementation.
- Qt geometry tests use the polished widget's initial `minimumSizeHint()` rather
  than assuming one fixed width fits every platform/font. Capture the target once
  before state changes; retain alignment, containment, non-overlap, and stable-size
  checks, and exercise a larger font. Check row alignment using layout-item
  rectangles, not native widget frames; allow at most one pixel between centers
  for odd/even height rounding.
- Select the target platform explicitly in shell-output tests. `shlex.split`
  validates POSIX output, not PowerShell; check Windows literal native arguments
  separately and exercise both branches on every host.
- Isolate AWS settings without clearing platform environment variables such as
  `SystemRoot`, `WINDIR`, or `PATH`: Windows/OpenSSL initialization needs them.
  Windows normalizes environment-key casing; compare case-normalized names when
  asserting values in a plain dictionary exported from `os.environ`.
- Workflow regressions must execute embedded Python staging checks against
  temporary fixtures; YAML validation alone cannot catch heredoc indentation
  errors. Preserve checks that reject missing or mismatched package resources.
- Tests must be offline and non-destructive: mock AWS/HTTP/CLI/browser/terminal
  calls and native platform APIs; use temporary configuration/files. The
  [pytest fixture](../tests/conftest.py) rejects network access and isolates
  imported settings/AWS/log paths. Importing the source package must not write
  user logs. Use Qt signals/event loops, not sleeps, for lifecycle tests.
- Drain pending `QEvent.DeferredDelete` events during worker-fixture cleanup
  while the owning controller is retained. Stale mock QThreads can hang/crash
  in a later event loop with pip Qt despite passing with distro Qt; assert
  actual deletion only after native thread completion.
- Preserve original regressions and valid saved user customizations. Never
  weaken assertions, hide tests, add unexplained skips/xfails, or suppress an
  exit code to get a green build. Add SDK-model tests when request parameters
  must work with older distro libraries; mocks alone cannot prove compatibility.
- Do not pin default terminal ordering in tests. Check supported platforms and
  launch arguments without order constraints; continue preserving user-saved
  terminal order and customizations.
- RPM builds must run `%check`/`%pytest` against the installed buildroot. Every
  other package job must run the same suite before packaging/freezing. Test-only
  and test/build configuration changes trigger PR validation. Upload JUnit
  reports with `if: always()`; a failing test must still fail its step/job and
  block release creation. See the "Automated Test Gates" section in
  [CICD.md](CICD.md).
- Report test totals, coverage, actual environments exercised, and checks not
  run. Mocked Windows/macOS paths do not replace native runners; offline tests
  do not certify live AWS or frozen executable behavior.

### Implementation
- Implement directly; avoid over‑engineering and don't add abstractions for
  one‑off operations. Remove dead/unused code when you touch an area. Before
  removing a public symbol (function, class, constant), verify it is not
  referenced in [aws-connect.spec](../aws-connect.spec), [setup.py](../setup.py),
  or any `.github/` workflow/script; if uncertain, flag it as a removal
  candidate in a comment rather than deleting it outright.
- Don't duplicate logic — reuse the existing column‑prefs, search/filter,
  refresh, and session helpers (e.g. EC2 picker reuses the EC2 refresh path).
- Match existing patterns: deferred init, `WorkerThread`, non‑modal status, the
  `emojis`/`strings` namespaces, nested settings.
- Use native ISO timestamp parsing and `itertools.batched` for AWS request
  limits. Preserve fallbacks for legacy cache formats, including non-zero-padded
  dates and malformed double offsets; SDK compatibility is separate from Python.
- Test changes on the relevant OS paths in mind; many bugs here were
  OS‑specific (Windows terminals, signals, paths, encodings).
- SSO sync uses botocore's SSO/token providers, not shell-built token commands.
  Preserve legacy and named-session profiles, custom cache paths, per-profile
  failures, and non-SSO login isolation. Serialize atomic credential-file updates
  with mode `0600`; preserve unrelated profiles and options. Protect SSO token/
  credential and SSM session calls with `logging_utils.hide_sensitive_sdk_logs`;
  never change global SDK log levels or suppress other threads' messages.

## Code Review and Improvement Opportunities

- **Always review**: Proactively review code you inspect or change and its
  directly relevant dependencies. Flag actionable findings without waiting for
  a dedicated review request. A repository-wide audit is
  not required.
- **What to flag**: Confirmed or suspected defects; security, concurrency,
  data-loss, or performance risks; missing relevant tests; behavioral or
  documentation inconsistencies; and complexity, duplication, or maintainability
  problems with a concrete impact. Skip stylistic nits and preference-only
  refactoring.
- **Actionable findings**: Order findings by severity, prioritizing correctness
  and safety. Cite the file and line or symbol, explain the evidence and likely
  impact, and suggest a concrete change. Distinguish confirmed defects,
  suspected bugs, and optional improvements; suggest a focused verification
  check for suspected bugs.
- **Scope**: Report out-of-scope findings meeting the same criteria when
  discovered incidentally, but obtain approval before investigating further or
  implementing unrelated changes. Keep the current task focused.
- **Report**: Include a concise findings summary in the task response; lead with
  findings for explicit reviews. If none are identified, say so within the
  reviewed scope. Do not invent findings or imply an exhaustive audit.
- **Follow-up**: Validate fixes with focused checks and any required repository
  test gates. Report results and unverified behavior. Explain any deviations
  from the suggested fixes.
