# CI/CD and Release Process

This document describes the Git workflow and automated build/release process for aws-connect packages.

## Overview

We use a three-branch Git flow with automated RPM building and promotion:

- **`dev`** - Active development branch
- **`test`** - Testing/staging branch (builds RPMs automatically)
- **`main`** - Production/release branch (promotes tested packages)

## Version Management

**Single Source of Truth**: Version is maintained in [`aws_connect/__version__.py`](../aws_connect/__version__.py)

The version is automatically synced to [`aws-connect.spec`](../aws-connect.spec)
and [`setup.py`](../setup.py) by CI/CD workflows and helper scripts.

### Automatic Version Increment (Recommended)

The [Auto Bump Patch on Dev](workflows/auto-bump-dev.yml) GitHub action is the
only automatic version increment mechanism. No local setup is required.

- Each eligible push to `dev` increments the patch once, regardless of the number
  of commits pushed (e.g., `0.3.44` becomes `0.3.45`).
- Pushes changing only `.github/**` or `.gitignore` are ignored.
  Root-level `README.md`, `CONFIGURATION.md`,
  `AWS_PERMISSIONS.md`, and `LICENSE.md` are bundled Help resources, so changes to any participate in normal versioning, PR
  validation, package builds, and stable promotion through `dev` -> `test` ->
  `main`. Non-bundled `.github` documentation-only changes retain their skips.
- The action synchronizes all three version files and commits the result to
  remote `dev` as `github-actions[bot]`; its own commits do not cause another bump.
- Major and minor versions remain developer-controlled.

**Example workflow:**
```bash
# Make your changes
git add .
git commit -m "Add feature"

# Push to dev; GitHub Actions then increments the patch remotely
git push origin dev

# Wait for Auto Bump Patch on Dev to finish, then get its version commit
git pull --ff-only origin dev
```

The version changes **after** the push, not in your local working tree. Wait for
the action to finish and pull its commit before the next push or a release PR.

### Major and Minor Version Changes

To start a new release series at patch zero, deliberately set a **two-component**
version. The action adds `.0` instead of incrementing the previous patch:

| Current Version | Intended Release | Set `__version__` To | Action Result |
|-----------------|------------------|----------------------|---------------|
| `0.3.44` | Minor release `0.4.0` | `"0.4"` | `0.4.0` |
| `0.3.44` | Major release `1.0.0` | `"1.0"` | `1.0.0` |

1. Start from an up-to-date `dev`:
  ```bash
  git checkout dev
  git pull --ff-only origin dev
  ```

2. Edit `aws_connect/__version__.py`. For the minor release, use:
   ```python
  __version__ = "0.4"
   ```
  For the major release, use `__version__ = "1.0"` instead.

3. Synchronize the spec and setup versions (the script also updates the RPM
  changelog):
   ```bash
   python3 .github/scripts/sync_version.py
   ```

4. Commit all three files and push the release-series change to `dev`:
   ```bash
  git add aws_connect/__version__.py aws-connect.spec setup.py
  git commit -m "Start release series 0.4"
  git push origin dev
   ```
  For the major release, use the commit message `Start release series 1.0`.

5. Wait for **Auto Bump Patch on Dev** to succeed. It commits `0.4.0` (or `1.0.0`)
  to all three files. Pull that commit:
   ```bash
  git pull --ff-only origin dev
   ```

6. Open the release PR **from `dev` to `test`** using this normalized version.
  After testing the built packages, open the PR **from `test` to `main`** to
  promote them. Do not make another eligible push to `dev` until the release PR
  has merged into `test` if you need patch zero: an open PR follows `dev`, and
  the next push increments it to `.1`.

**Do not set `0.4.0` or `1.0.0` before pushing to `dev` when you want that exact
release.** A three-component version is always treated as a normal patch bump,
so those inputs become `0.4.1` and `1.0.1`. The temporary two-component version
must be normalized by the action before testing or releasing packages.

## Git Workflow

### 1. Development Phase

```bash
# Create feature branch from dev
git checkout dev
git pull origin dev
git checkout -b feature/my-feature

# Make changes and commit
git add .
git commit -m "Add my feature"

# Push and create PR to dev
git push origin feature/my-feature
```

Create a Pull Request to `dev` branch. After review and merge, the feature is in `dev`.

### 2. Testing Phase

When ready to test, create a PR from `dev` to `test`:

```bash
git checkout dev
# Wait for the version action to finish before pulling
git pull --ff-only origin dev
```

Open the PR directly from **`dev` to `test`**, not from an intermediate release
branch. PR validation enforces this branch flow.

**What happens on merge to `test`:**
- `.github/workflows/build-packages.yml` triggers automatically
- Builds a Windows 11 single-file executable using PyInstaller on Windows runners
- Builds a macOS app bundle using PyInstaller on macOS runners
- Publishes a separate GitHub pre-release as each desktop platform passes
- Submits the verified source to Fedora Copr and Ubuntu Launchpad when enabled
- Comments on PR with build status

### 3. Production Release

After testing is complete, promote to production:

```bash
git checkout test
git pull --ff-only origin test
```

Open the PR directly from **`test` to `main`**. PR validation rejects other source
branches.

**What happens on merge to `main`:**
- `.github/workflows/promote-packages.yml` triggers automatically
- Promotes available tested desktop packages without rebuilding them
- Creates one GitHub Release per app version (e.g., `v0.2.18`)
- Adds later platform builds to that release without replacing earlier downloads
- Submits Linux source builds to the stable Copr and Launchpad channels when enabled
- Comments on PR with release link

## RPM Package Naming

Copr builds packages for Fedora 44 and 45 on x86_64 in both channels, and
Fedora Rawhide on x86_64 in the test channel only. GitHub does not build or
distribute RPMs.

Package naming convention:
```
aws-connect-{version}-{release}.fc{44,45}.noarch.rpm
```

Example:
```
aws-connect-0.2.18-1.fc44.noarch.rpm
aws-connect-0.2.18-1.fc45.noarch.rpm
```

## DEB Package Naming

Launchpad builds separate packages for Ubuntu 24.04, 26.04, and 26.10 from
source submitted by the [PPA workflow](LAUNCHPAD.md).

Package naming convention:
```
aws-connect_{version}+ppa{run}.{attempt}~{ubuntu-series-version}_all.deb
```

Example:
```
aws-connect_0.4.52+ppa5.2~24.04_all.deb
aws-connect_0.4.52+ppa5.2~26.04_all.deb
aws-connect_0.4.52+ppa5.2~26.10_all.deb
```

## Windows Package Naming

Single-file executables are built for Windows 11.

Package naming convention:
```
aws-connect-{version}-{release}-windows11.exe
```

Example:
```
aws-connect-0.2.18-1-windows11.exe
```

## macOS Package Naming

App bundles are built for macOS.

Package naming convention:
```
aws-connect-{version}-{release}-macos.app.zip
```

Example:
```
aws-connect-0.2.18-1-macos.app.zip
```
```

## Local Development and Testing

### Automated Test Gates

- PRs to `dev` and `test` run the complete headless pytest suite on Python 3.12 and 3.15
  for source, test, packaging, bundled Help documentation, or test/build configuration changes. Both matrix
  jobs run independently (`fail-fast: false`) and upload version-specific reports.
  Branch-flow checks are unchanged; unbundled `.github` docs retain their skips.
- Each PR matrix job installs `.[test,dev]` and checks Black formatting plus
  all configured Ruff rules (`E4`, `E7`, `E9`, `F`, `I`) before pytest. The `dev`
  extra bounds Black to its accepted major version and pins Ruff;
  Black's accepted major version and the shared 120-character/Python 3.12 targets live
  in `pyproject.toml`. Checks include `.github/scripts`, the extensionless
  launcher, and the Python PyInstaller spec. Changes to these checked paths,
  including the root launcher, trigger PR validation. Native/frozen package test
  dependencies and runtime dependencies remain unchanged.
- The `test` ruleset requires `enforce` and the stable, non-matrix `validate`
  check. Python tests run under `validate-python`; `validate` aggregates branch
  enforcement, filtering, and the matrix outcome. Failed, cancelled, or missing
  results fail the gate. A successful doc-only filter allows the intentional
  skipped Python matrix. Keep the required check name independent of versions.
- Python 3.12 is the runtime minimum for source/pip, RPM, and DEB packages.
  RPM/DEB builds retain their distribution-provided Python and Qt/AWS libraries.
  Console login uses a refreshable AWS CLI credential provider when those SDKs
  lack native login/CRT support; do not force SDK upgrades in native package jobs.
- Version-bump and weekly dependency jobs also use Python 3.15.
- PR validation installs `libegl1`, `libgl1`, `libxkbcommon0`, `libglib2.0-0t64`,
  `libdbus-1-3`, and `libfontconfig1` before importing pip-installed PyQt6.
  `QT_QPA_PLATFORM=offscreen` does not remove these shared-library requirements.
- Fedora RPM builds (including test-channel Rawhide) install explicit test BuildRequires and execute
  `%check` using `%pytest`. Tests import the installed buildroot package, not
  the checkout. JUnit output goes to `~/rpmbuild/test-results/pytest-results.xml`
  so it survives successful RPM build-directory cleanup.
  Installed-buildroot checks require all four Help documents inside the package.
- Launchpad builds each Ubuntu source package with `debhelper` and `pybuild`.
  The build runs headless pytest with each distribution's Qt and AWS SDK.
  Debian packaging installs into `/usr/lib/python3/dist-packages` and
  `/usr/bin`, not `/usr/local`. The GitHub workflow only prepares and uploads
  source. For installation checks, use a DEB from the matching PPA series.
- Windows and macOS use Python 3.15 and run tests before PyInstaller freezing.
  Frozen requirements install `boto3[crt]>=1.41.0` for native console login;
  source installations can request the same optional dependencies with `.[login]`.
  Windows explicitly propagates `$LASTEXITCODE`. Scheduled frozen builds inherit
  the same interpreter and test gates.
- Each job uploads uniquely named JUnit artifacts with `if: always()`, retained
  for 30 days. PR validation uploads `coverage.xml` and writes branch coverage
  to each matrix job's run summary. There is no coverage threshold.
  Failed assertions, collection errors, or Qt crashes
  fail the test/build step. Do not use `continue-on-error`, a unittest fallback,
  `--nocheck`, or shell pipelines that hide the failure.
- Release creation retains its successful-build dependency checks. An upload or
  informational PR comment cannot turn a failed test/build into a successful job.

Local test commands and scope are in [Testing.md](../tests/Testing.md). For native
RPM checks, install the spec's BuildRequires and use `rpmbuild -ba aws-connect.spec`.
`setup.py` stages the canonical `README.md`, `CONFIGURATION.md`,
`AWS_PERMISSIONS.md`, and `LICENSE.md`
under `aws_connect/docs` when building wheels. RPM/DEB installs inherit those
resources; PyInstaller explicitly includes the same layout for frozen builds.
Editable installs map to the canonical sources without maintaining copies.
These are user-facing guides for overview/usage, configuration, and permissions,
plus the verbatim GNU AGPLv3 license. Overview links to the
[installation wiki](https://github.com/NyxAidios/AWS-Connect/wiki/Installation).
Help shows License before
the final About tab; implementation and build decisions stay in developer guides.
Package metadata declares `AGPL-3.0-only`; Python distributions include the license
in their metadata, and RPM also installs it using `%license`.
The frozen spec selects `hicolor/1024x1024/apps/aws-connect.png` from the icon
asset directory on Linux, `aws-connect.ico` on Windows, and `aws-connect.icns`
on macOS. It also bundles the PNG as `aws-connect.png` at the resource root for
Qt's fallback lookup on all platforms. Source-mode PNG fallback reads the same
hicolor asset relative to the application module.

Windows/macOS freezing filters boto3/botocore service-data directories to
`ec2`, `ecs`, `eks`, `rds`, `s3`, `ssm`, `sts`, `sso`, `sso-oidc`, and `signin`, retaining
their complete models plus shared SDK metadata and certificates. `awscrt` stays
bundled for native login; `ssm` supports app-owned port-forward session creation.
A source-only QtGui hook removes unused platform and
image plugins before native dependency discovery; native Windows/Cocoa and
offscreen platforms, PNG/ICO/ICNS/SVG support, styles, platform themes,
accessibility, and TLS plugins remain. Unused Qt translation catalogs are
omitted. Linux freezing, native Linux dependencies, bytecode optimization, and
symbol-stripping settings are unchanged. Keep the allowlist/hook and their
executable regressions aligned when adding services or image formats.

The source archive includes tests and their build-script fixtures; installed
application packages do not include the test suite. `aws_connect/project` is
also source-only: its spec, hooks, requirements, and desktop/icon assets remain build
inputs in source archives, but are excluded from installed package data.
Native and frozen builds copy their required desktop/icon assets explicitly.
Linux RPM/DEB staging reads the PNGs in
`aws_connect/project/assets/icons/hicolor/<size>/apps/aws-connect.png` and
preserves each path relative to `hicolor`, installing every supplied size as
`/usr/share/icons/hicolor/<size>/apps/aws-connect.png` with mode `0644`.
The approved `scalable/apps/aws-connect.svg` from that same hicolor source
tree is also installed unchanged at
`/usr/share/icons/hicolor/scalable/apps/aws-connect.svg` with mode `0644`.
Missing PNGs or the approved SVG fail staging; RPM's file list includes both.
On openSUSE, `hicolor-icon-theme` owns all of the shared icon directories.
Keep it as a build and runtime requirement so the OBS directory-ownership
check passes and the installed directories retain their owner.
Other SVGs are not installed. The SVG check permits editable text and editor
metadata; both Linux staging regressions verify the exact PNG-plus-SVG file set,
contents, permissions, and missing-asset failures.

### Verification Limits

Offline unit/Qt and SDK-model tests do not certify live AWS permissions, a real
terminal emulator, or frozen-binary startup. Native runners remain necessary for
Windows/macOS and distribution-specific dependencies. The PR matrix exercises
the Python 3.12 minimum and Python 3.15; distro jobs exercise their native SDK
and Qt versions rather than replacing them with the latest PyPI libraries.

For openSUSE and Arch Linux, see [Publishing with OBS](#publishing-opensuse-and-arch-packages-with-obs).
The local `build-helper.sh build-all` builds Fedora 44, 45, and Rawhide using the same
native Python/Qt/AWS dependencies and RPM test gate as CI. Artifacts are
stored under `rpmbuild/fedora44`, `rpmbuild/fedora45`, and `rpmbuild/fedorarawhide`.

### Prerequisites

```bash
# For local RPM builds
sudo dnf install rpm-build rpmdevtools python3-devel python3-setuptools

# For container-based builds (recommended)
sudo dnf install podman
```

### Helper Script

Use the build helper script for common tasks:

```bash
# Check version consistency
.github/scripts/build-helper.sh version

# Sync version from __version__.py to spec file
.github/scripts/build-helper.sh sync-version

# Build RPM for your current system
.github/scripts/build-helper.sh build-local

# Build RPMs for Fedora versions using containers
.github/scripts/build-helper.sh build-all

# Clean build artifacts
.github/scripts/build-helper.sh clean
```

### Manual Local RPM Build

```bash
# Sync version
python3 .github/scripts/sync_version.py

# Setup RPM build environment
rpmdev-setuptree

# Create source tarball
VERSION=$(grep '^Version:' aws-connect.spec | awk '{print $2}')
tar --exclude='.git' --exclude='*.rpm' --exclude='rpmbuild' \
    --transform "s,^,aws-connect-${VERSION}/," \
    -czf ~/rpmbuild/SOURCES/aws-connect-${VERSION}.tar.gz .

# Build RPM
rpmbuild -ba aws-connect.spec

# Find built RPMs
find ~/rpmbuild/RPMS ~/rpmbuild/SRPMS -name "*.rpm"
```

For DEB packages and desktop executables, use the CI workflows which build in Ubuntu, Windows, and macOS environments.

Linux desktop integration uses:
- [aws_connect/project/assets/desktop/aws-connect.desktop](../aws_connect/project/assets/desktop/aws-connect.desktop)
- [aws_connect/project/assets/icons/README.md](../aws_connect/project/assets/icons/README.md)

## GitHub Actions Workflows

Package build jobs use `contents: read`; only their release-publishing job grants
`contents: write`. Promotion also grants `contents: write`. Both workflows grant
`pull-requests: write` for PR comments. `issues: write` alone does not authorize
those PR comments. The weekly caller also grants `pull-requests: write`, because
reusable workflows cannot elevate caller permissions; it retains `issues: write`
for failure-issue notifications. PR comments remain restricted to same-repository,
non-fork PRs. The weekly workflow passes no custom secrets to the reusable
workflow; it can use the built-in `GITHUB_TOKEN`.

Release workflows run on pushes to the protected `test` and `main` branches,
not PR merge refs. The shared [release merge check](workflows/verify-release-merge.yml)
requires the pushed SHA to be the exact merge commit of a same-repository
`dev` → `test` or `test` → `main` PR. It also supplies the verified PR number
for build and promotion comments. Direct pushes and branch sync back-merges
do not publish. Copr and Launchpad keep their existing branch-only environment rules.

### 1. Validate PR (`.github/workflows/validate-pr.yml`)

**Triggers:** PRs to `dev`, `test`, or `main`

**Actions:**
- Requires same-repository `dev` -> `test` and `test` -> `main` PRs. A branch
  with the same name in a fork does not qualify.
- On source-affecting PRs to `dev` or `test`, checks formatting with the configured Black major and
  Python lint with pinned Ruff, then runs headless pytest on Python 3.12 and 3.15
- On PRs to `dev` or `test`, Dependency Review reports newly introduced
  vulnerable dependencies without blocking merges. It uses the dependency
  graph and does not need AWS credentials or permission to comment on PRs.
- Checks version consistency between `__version__.py` and spec file
- Validates spec file syntax
- Checks Python syntax
- Tests package import

[Lint Workflows](workflows/lint-workflows.yml) runs separately on PRs to `dev`
or `test` that change workflow files, so it can diagnose errors even when
another workflow fails to start. It checks a pinned `actionlint` release's
SHA-256 digest before running it. The optional ShellCheck and Pyflakes
integrations are off; the workflow is not a required merge check.

### 2. Build Packages (`.github/workflows/build-packages.yml`)

**Triggers:** A `test` push from a verified `dev` → `test` merge, manual
dispatch on any branch, or the reusable weekly dependency workflow.

**Release-build actions:**
- Submits the pinned commit to [Copr](#publishing-fedora-packages-with-copr) when
  enabled, without building any RPM in GitHub Actions
- Builds Windows 11 single-file executable
- Builds macOS single-file executable
- Checks out one resolved source SHA across all build jobs and targets the test
  release tag at that commit
- Captures installed Python/Qt/AWS/CRT component versions separately on Windows and
  macOS immediately before freezing, using
  [`release_versions.py`](scripts/release_versions.py)
- Publishes each platform and its validated `dep-versions.json` independently
  under `vX.Y.Z-test.N-windows` or `vX.Y.Z-test.N-macos`, with a **Component
  Versions** table on each test release
- Retains Actions artifacts for 30 days; promotion uses published pre-releases
- Comments on PR with build results

#### Manual Branch Builds

Test `dev` or a feature branch without merging it into `test` or publishing a
release:

1. Push the branch to this repository.
2. Open **Actions > Build Packages > Run workflow** and select the branch.
3. Leave **ref** empty to build the selected branch. To build an older branch
  without the updated workflow, select `dev` instead and enter that source
  branch, tag, or commit SHA in **ref**.
4. Choose **platforms**: `windows-macos` (default), `windows`, or `macos`.
5. Open the run and download `exe-windows11` and/or `zip-macos` from **Artifacts**.
  Extract the artifact archive; the macOS artifact contains the app's own ZIP.

Build jobs run the full regression suite on their native runners before
packaging. Successful packages and test reports remain available for **30 days**,
including successful platforms when another platform fails. The preparation
job's summary records the resolved source ref/SHA and links to the run.

Manual builds use the Actions run number in package filenames. They do not
create releases or Git tags, restore release baselines, or reserve release build
numbers, even when run from `main`. These artifacts are
for testing only and cannot be promoted. PR and weekly dependency release builds
retain their normal publishing behavior.

With GitHub CLI, run the workflow from `dev` while checking out a feature branch:

```bash
gh workflow run build-packages.yml --ref dev -f ref=feature/my-feature -f platforms=windows-macos
gh run list --workflow build-packages.yml --event workflow_dispatch --limit 5
gh run watch RUN_ID
gh run download RUN_ID -n exe-windows11 -D downloads/windows
gh run download RUN_ID -n zip-macos -D downloads/macos
```

Replace `RUN_ID` with the run's ID. The updated workflow must first be pushed to
`dev` (or whichever workflow branch you select).

### 3. Promote Packages (`.github/workflows/promote-packages.yml`)

**Triggers:** A `main` push from a verified `test` → `main` merge, or manual
dispatch on `main`.

**Actions:**
- Selects the latest published test package for each available platform and
  requires its source commit to be in the promoted `main` history. A queued
  or failed macOS build does not block a verified Windows package, or vice versa.
- Requires exactly one nonempty binary and its matching manifest per selected
  platform. Never carries forward Linux assets from older releases.
- Creates the shared `vX.Y.Z` GitHub Release on first promotion. To add a later
  platform or dependency rebuild, run **Promote and Release Packages** on `main`
  again. Promotion only adds files it has not already published. A different
  file with the same asset name fails rather than invalidating checksummed
  WinGet or Homebrew downloads.
- Passes a non-dependency-only test package's exact source commit to stable Copr after
  successful promotion, if that commit has the Copr source recipe.
- Carries captured manifests forward unchanged as
  `dep-versions-windows.N.json` and `dep-versions-macos.N.json` and renders their
  **Component Versions** table in the notes. Linux uses system libraries.
- After a verified merge and stable promotion, submits the tagged sources
  to [OBS](#publishing-opensuse-and-arch-packages-with-obs) when enabled.
- Deletes only the test pre-releases that were promoted
- Comments on PR with release information

#### Submitting WinGet updates

Keep the reusable `NyxAidios.AWSConnect` metadata in the
[WinGet templates](winget/), not in versioned manifests. Template-only changes
do not bump the app version or rebuild its binaries. After `dev` → `test` →
`main` and Windows promotion, [Publish WinGet Manifest](workflows/publish-winget.yml)
fills in the version and release links, selects the highest Windows build of
that exact stable release, and verifies the download against GitHub's SHA-256.
It stores the generated `manifests/` tree as a 30-day Actions artifact. Don't
commit that output or replace an existing submission's hash for a same-version
rebuild.

**Preview and test before submitting.** Run **Publish WinGet Manifest** on
`main` with **preview_only** checked, or run:

```bash
gh workflow run publish-winget.yml --ref main -f preview_only=true
```

Preview skips the upstream catalog checks and never uses the submission token.
Download the `winget-X.Y.Z-*` artifact from the workflow run. Check that the
metadata URLs, including `PrivacyUrl`, work without signing in.

On a clean Windows 11 x64 test machine, enable local manifests once with
`winget settings --enable LocalManifestFiles` in an elevated terminal. Then run
as a standard user from the extracted artifact, replacing `X.Y.Z` with the
version under review:

```powershell
$manifest = 'manifests\n\NyxAidios\AWSConnect\X.Y.Z'
winget validate --manifest $manifest
winget install --manifest $manifest --scope user --silent --disable-interactivity
```

In a new terminal, run `aws-connect`, confirm the window opens, and close it.
Run `winget uninstall --id NyxAidios.AWSConnect --exact` and verify the command
is removed. Use a test machine without an existing installation or AWS credentials.

**Before the first version is merged into [microsoft/winget-pkgs](https://github.com/microsoft/winget-pkgs)**,
use the preview artifact to submit manually following
[Microsoft's checklist](https://github.com/microsoft/winget-pkgs/blob/master/doc/FirstContribution.md).
If updating the open submission to a new app version, replace the previous
version's directory on its branch. The upstream PR diff must contain only the
three manifest files for one version. For an `Internal-Error-PR`, see
[Microsoft's validation guide](https://github.com/microsoft/winget-pkgs/blob/master/doc/ValidationFailureGuide.md#internal-error-labels);
the WinGet team investigates these errors and a moderator can rerun validation.

**After the first version is merged upstream**, set up automatic PR submission
for later versions. GitHub release promotion never dispatches it on its own.

1. As `NyxAidios`, create an expiring
   [classic GitHub personal access token](https://github.com/microsoft/winget-create/blob/main/doc/token.md)
   with `public_repo` scope. The repository's `GITHUB_TOKEN` and fine-grained
   tokens cannot submit these cross-repository PRs via WinGetCreate.
2. In this repository's **Settings > Environments**, create `winget-stable`.
   Restrict deployments to the `main` branch and add the token as the
   **environment secret** `WINGET_CREATE_GITHUB_TOKEN`.

Once the workflow is on `dev` (the default branch) and `main`, and the Windows
package has been promoted, dispatch it on `main` with **preview_only** unchecked:

```bash
gh workflow run publish-winget.yml --ref main
```

The submit job sends the generated set to WinGetCreate for validation and PR
creation; it does not copy another version's upstream metadata. If the Windows
package is not yet attached, run again after Windows promotion. If the version
is already listed or has an open WinGet PR, the workflow reports a skip without
using the submission token. A successful submission links the PR in the run
summary; Microsoft still validates and merges it before it is available to users.

#### Publishing Fedora packages with Copr

| Same-repository PR | Copr project | GitHub environment |
|---|---|---|
| `dev` → `test` | [nyxaidios/AWS-Connect-test](https://copr.fedorainfracloud.org/coprs/nyxaidios/AWS-Connect-test/) | `copr-test` (`test` only) |
| `test` → `main` | [nyxaidios/AWS-Connect](https://copr.fedorainfracloud.org/coprs/nyxaidios/AWS-Connect/) | `copr-stable` (`main` only) |

Both use Fedora 44 and 45 on x86_64. Enable `fedora-rawhide-x86_64` in the
test project only; stable submissions do not target Rawhide. GitHub submits
an exact Git commit via `buildscm`.
Copr builds the SRPM from [its source recipe](../.copr/Makefile) and runs the
native `%check` suite with networking disabled in the binary buildroot. Copr
does not gate GitHub release publication.
Open or unmerged PRs, forks, manual GitHub builds, dependency-only releases, and
changes skipped by the release path filters do not publish to Copr. Older full
releases without the source recipe can still be promoted but cannot seed stable Copr.
The test and stable jobs declare their environments directly and share
[`build-copr.sh`](scripts/build-copr.sh). Only the submission step reads the
environment secret; the workflow does not inherit repository secrets.

To set up or renew the integration:

1. Verify the projects and chroots in Copr. In GitHub **Settings > Environments**,
   restrict `copr-test` to the `test` branch and `copr-stable` to `main`.
   Do not allow PR merge refs or put the credential in a repository-wide secret.
1. From a terminal where `gh api user --jq .login` returns `NyxAidios` and
   `copr-cli whoami` returns `nyxaidios`, load the configured Copr credentials
   into the two environment secrets without printing them:

   ```bash
   gh secret set COPR_CONFIG --repo NyxAidios/AWS-Connect --env copr-test < "$HOME/.config/copr"
   gh secret set COPR_CONFIG --repo NyxAidios/AWS-Connect --env copr-stable < "$HOME/.config/copr"
   ```

1. Set the repository Actions variable `COPR_ENABLED` to `true` after both
   environments and secrets are ready. Remove the variable to pause Copr jobs
   without affecting GitHub releases. No repository webhook is needed.
1. Merge a release-affecting PR to `test` and check **build-copr-test** in the
   package build and its linked Copr result. After promoting that release to
   `main`, verify **build-copr-stable** separately. Follow the [Fedora installation
   steps](https://github.com/NyxAidios/AWS-Connect/wiki/Installation#fedora-copr-repositories)
   once the build succeeds.

### 4. Weekly Dependency Build (`.github/workflows/weekly-dependency-build.yml`)

**Triggers:** Weekly schedule (Mondays 06:00 UTC) and manual `workflow_dispatch`

**Actions:**
- Skips dependency-only builds until a published stable release exists for the
  version on `main`, even when `force_build` is set.
- Checks PyPI for newer versions of key runtime dependencies (`PyQt6`,
  `PyQt6-Qt6`, `boto3`, `botocore`, `awscrt`) and the build **Python** version via
  [`check_dependency_versions.py`](scripts/check_dependency_versions.py).
- Builds (Windows + macOS, off `main`) **only when at least one of those
  versions changed** — this applies to scheduled *and* manual runs. After a stable release
  exists, a manual run can bypass the version-change check with `force_build`.
- Passes the checked source SHA and exact baseline release tag to the reusable
  build workflow; its pre-release uses the same build-captured manifest and
  **Component Versions** table as an ordinary build. It is marked dependency-only
  so promotion leaves the native Linux repositories alone.
- On dependency check or build failure, opens or comments on a
  `weekly-build-failure` issue.

> **Branch note:** GitHub always runs `schedule` triggers from the default
> branch (`dev`), so the *workflow file* comes from `dev`. The check job resolves
> **`main`** once and passes that exact SHA to every build job. Keep the workflows,
> [`check_dependency_versions.py`](scripts/check_dependency_versions.py), and
> [`release_versions.py`](scripts/release_versions.py) in sync between `dev` and
> `main`, since a scheduled run pairs `dev`'s workflow with `main`'s scripts.

**Remembering previous versions (build manifests):** manifests are versioned
release assets, not a PyPI scan or an Actions cache entry:

- **Capture:** schema version `1` records the original `build_tag`, installed
  component versions under the built platform, and the baseline's tag and
  platform versions. Each platform records its own Python,
  `PyQt6`, `PyQt6-Qt6`, `boto3`, `botocore`, and `awscrt` versions.
- **Baseline:** select the newest published, non-draft release by
  `published_at`, including pre-releases and all API pages. If it only shipped
  one platform, read the newest applicable earlier release for the other.
  Within a stable release, use the highest build number per platform.
- **Unavailable metadata:** if that release lacks a manifest, contains corrupt
  metadata, omits a required component such as CRT, or carries the old flat PyPI snapshot, show `N/A` for previous
  values and trigger a rebuild. No earlier release means an explicit empty
  baseline. GitHub/API/download failures fail the job rather than masquerading
  as missing versions.
- **Publish/promote:** publish the manifest with its exact build's binaries,
  then preserve it unchanged through promotion. There is no delayed upload to
  whichever test release happens to be newest, and no post-build PyPI scan.

PyPI is used only to decide whether a weekly rebuild is needed, comparing
available versions against both platforms without modifying the baseline.
Existing releases are not rewritten. A pre-fix test release must be rebuilt
before it can be promoted under the new validation rules; the first new build
may show `N/A` once, then subsequent releases have build-captured comparisons.

### 5. Sync Branches After Merge (`.github/workflows/sync-branches.yml`)

After a same-repository `dev` -> `test` merge, merges `test` back into `dev`.
After `test` -> `main`, merges `main` into `test`, then `test` into `dev`.
The repository's `GITHUB_TOKEN` handles these pushes by default. If rules block
that token from pushing, configure a repository-scoped GitHub App as described
below.

## Setting up GitHub for this repository

Manage this repository as `NyxAidios`. Git's SSH connection and the GitHub CLI
authenticate independently, so verify the account before using `gh`.

1. Verify `git remote get-url origin` is the destination repository, then push
   only the three branches. No tags or release assets are needed to start.

   ```bash
   git push --set-upstream origin dev
   git push --set-upstream origin test main
   ```

1. In **Settings > General**, set the default branch to `dev`. Keep
   **Automatically delete head branches** turned off so merging release PRs
   does not delete `dev` or `test`. Enable Issues and create the
   `weekly-build-failure` label for build notifications.

1. In **Settings > Actions > General**, enable Actions. With a selected
   allowlist, enable **Allow actions created by GitHub** and allow
   `dorny/paths-filter@v4`. Update that entry when its version changes. Make sure
   the account has access and minutes for GitHub-hosted Linux, Windows, and
   macOS runners.
   Leave the default workflow token permissions read-only; individual jobs
   request the permissions they need. Do not grant write tokens or secrets to
   fork PRs.

1. Set the [branch rules](#branch-protection-recommendations) the account
   supports. Leave `dev` writable by `GITHUB_TOKEN` for the version-bump job;
   it skips the initial push that creates `dev`. If enforcing rules that block
   the built-in token from back-merging into `test`, set up the App below.

1. Run **Build Packages** on `dev` with `platforms: windows-macos` to check the runners
   without creating a tag or release. For the first release, take a change that
   affects the source through `dev` -> `test`, verify the full test pre-release,
   then merge `test` -> `main`. Weekly dependency-only builds start once that
   version has a stable release. No AWS credentials are needed for CI.

### Public repository security settings

In **Settings > Advanced Security**, enable the dependency graph, Dependabot
alerts and security updates, secret scanning with push protection, and private
vulnerability reporting. The [security policy](SECURITY.md) directs reports to
GitHub's private advisory form.

Enable **CodeQL default setup** for **Python** and **GitHub Actions**. Triage
the baseline and check that analyses complete on release PRs before requiring
CodeQL results in a ruleset. Default setup does not scan fork PRs.

[Dependabot](dependabot.yml) checks Actions and Python manifests weekly on
`dev`. Verify the dependency graph includes the declarations from
[`setup.py`](../setup.py) and
[`requirements.txt`](../aws_connect/project/requirements.txt) before relying on
Dependency Review. Unpinned declarations do not identify all resolved
transitive packages shipped in the frozen builds.

### Optional GitHub App for protected branch sync

1. Signed in as `NyxAidios`, open [Developer settings > GitHub Apps](https://github.com/settings/apps)
   and create a private App. Turn off its webhook and grant repository
   **Contents: Read and write**.
1. Open the App's **Edit > Install App** page, click **Install** next to
   `NyxAidios`, and choose **Only select repositories > AWS-Connect**. Creating
   the App and setting Actions credentials do not install it. If it is already
   installed, use [Installed GitHub Apps](https://github.com/settings/installations)
   > **Configure** to confirm repository access and approve any pending
   permission change.
1. Under repository **Settings > Secrets and variables > Actions**, set
   `SYNC_APP_CLIENT_ID` as a repository **variable** using the App's Client ID,
   and `SYNC_APP_PRIVATE_KEY` as a repository **secret** using the complete
   newly generated PEM. If no App is needed, leave both unset.
1. Give the App an **Always allow** bypass on the `test` branch ruleset. Use
   this bypass only where the sync needs to push directly; it does not push
   to `main`. Select the installed App by name in GitHub rather than putting
   its ID in the import file.

### Optional Launchpad PPAs

The [Launchpad guide](LAUNCHPAD.md) covers creating the test and stable PPAs,
registering the dedicated signing key, and enabling automatic source uploads
for Ubuntu 24.04, 26.04, and 26.10. Each series has a separate upload job;
a failed transfer does not cancel the others. Check each job and its exact
source and binary versions in Launchpad. Rerun only failed uploads whose
source versions were not accepted. The PPA workflow is independent of the
Windows and macOS GitHub release.

### Publishing openSUSE and Arch packages with OBS

[OBS](https://build.opensuse.org/package/show/home:NyxAidios/aws-connect)
can use one source archive for openSUSE Tumbleweed, Slowroll, and Arch Linux.
Use these x86_64 repository paths in `home:NyxAidios`:

| Target | Base project | Base repository |
|---|---|---|
| openSUSE Tumbleweed | `openSUSE:Factory` | `snapshot` |
| openSUSE Slowroll | `openSUSE:Slowroll` | `standard` |
| Arch Linux | `Arch:Extra` | `standard` |

`Arch:Extra` already includes `Arch:Core`; do not use the retired Community
mirror. Do not enable i586 for this package: the required Python packages
are not available across all i586 targets. The shared RPM spec selects
openSUSE's `python-rpm-macros` and `python3-PyQt6` on SUSE only. Arch needs
its own file named `PKGBUILD`. Neither recipe downloads dependencies from PyPI.

#### Enable stable release uploads

1. Install the OBS command-line client (`sudo dnf install osc` on Fedora).
   In OBS package settings, or with
   `osc -A https://api.opensuse.org meta pkg -e home:NyxAidios aws-connect`,
   remove the `<scmsync>` element. This stops syncing but leaves the imported
   source revision (including `_scmsync.obsinfo` and any `.obscpio` files) in
   place. The uploader refuses to overwrite it. Keep the OBS package and
   finish the source migration before enabling automation.
   The [manual upload](#manual-obs-source-upload) can replace the imported
   sources in one commit without removing the old revision from history.
2. Generate a dedicated release key with an unused filename:

   ```bash
   ssh-keygen -t ed25519 -N '' -f "$HOME/.ssh/aws-connect-obs"
   ```

   Register **only** `aws-connect-obs.pub` with the openSUSE account that
   can maintain `home:NyxAidios/aws-connect`. Prefer a dedicated account
   with maintainer access limited to this package. The key must be
   noninteractive for `osc` in CI; do not reuse a personal SSH key or
   paste the private key into Git, chat, or logs.
3. In [GitHub Settings > Environments](https://github.com/NyxAidios/AWS-Connect/settings/environments),
   create `obs-stable` and allow only the `main` branch. Set the environment
   variable `OBS_USER` to the OBS username and the environment secret
   `OBS_SSH_KEY` to the private key. While authenticated as `NyxAidios` in
   `gh`, the secret can be uploaded directly from its file:

   ```bash
   gh secret set OBS_SSH_KEY --repo NyxAidios/AWS-Connect --env obs-stable \
     < "$HOME/.ssh/aws-connect-obs"
   ```

4. Once OBS and the environment are ready, set the repository Actions
   variable `OBS_ENABLED` to `true`. A verified `test` → `main` merge runs
   **Publish OBS** after stable promotion. It uses `osc` to commit the three
   source files from the exact published `vX.Y.Z` tag; OBS builds and publishes
   the binaries. The job summary links the package. Check each repository in
   OBS before treating the packages as installable.

Manual desktop promotions and weekly dependency rebuilds do not submit to
OBS. After correcting an upload failure, wait for the original promotion run
to finish, then rerun only its **Publish OBS** job. The uploader skips
identical or older submissions and refuses to replace different source files
for an existing version. Remove
`OBS_ENABLED` to pause uploads without changing the other release jobs.

#### Manual OBS source upload

1. From the GitHub checkout, fetch tags and choose a stable `vX.Y.Z` tag that
   contains this packaging support. Run:

   ```bash
   git fetch origin --tags
   tag=vX.Y.Z   # Replace with the published release tag.
   stage=$(mktemp -d)
   python3 .github/scripts/prepare_obs_source.py "$tag" --output "$stage/sources"
   ```

   The helper reads the recipes from the tag, not the working tree. It stages
   `aws-connect.spec`, the generated `PKGBUILD`, and one
   `aws-connect-X.Y.Z.tar.gz`. The Arch recipe checks the archive's SHA-256.
2. Check out the ordinary OBS package using `osc` and authenticate directly with OBS.
   Copy the three staged files into that OBS working copy:

   ```bash
   cd "$stage"
   osc -A https://api.opensuse.org checkout home:NyxAidios aws-connect
   cd home:NyxAidios/aws-connect
   cp -- "$stage/sources/PKGBUILD" "$stage/sources/aws-connect.spec" \
     "$stage/sources/aws-connect-${tag#v}.tar.gz" .
   osc addremove
   osc status
   ```

   If replacing a prior upload, remove the previous source archive by exact
   name with `osc rm`. When switching from SCM Sync, remove the old imported
   sources too, so the new revision contains only the three staged files.
   Review the staged files, then use
   `osc commit -m "Update AWS Connect to ${tag#v}"`.
3. Check each repository with `osc results` or in OBS. The openSUSE RPM runs
   the suite against the installed buildroot; Arch runs it in `check()`.
   Wait for both a successful build and repository publication before giving
   users installation instructions.

## Branch Protection Recommendations

To import [the `test` ruleset](rulesets/test.json) and
[the `main` ruleset](rulesets/main.json), upload each file separately under
**Settings > Rules > Rulesets > New ruleset > Import a ruleset**.

- `test` imports as **Disabled** with no bypass actors. Before enabling it,
  choose **Bypass list > Add bypass**, select the sync App by name, and leave
  its mode on **Always allow**. Then set enforcement to **Active** and click
  **Create**. If the App is not listed, confirm it is installed on
  `NyxAidios/AWS-Connect` with **Contents: Read and write** before enabling
  the ruleset.
- `main` imports as **Active** with an empty bypass list. Leave the list empty.

Tracking the files in Git does not enable either ruleset.

Both rulesets require PRs and block deletion and force pushes for actors without
bypass access. The files require zero approvals so one maintainer can merge;
raise the requirement if another reviewer is available. Leave `dev` outside
these rulesets so the version-bump job can push.

### For `test` branch:
- Require the `enforce` and `validate` checks from **Validate Pull Request**.
- Allow back-merges, which can require merge commits. If blocking direct pushes,
  grant the repository sync App the bypass above.

### For `main` branch:
- Require the `enforce` check from **Validate Pull Request** and require branches
  to be up to date before merging.
- Prevent direct pushes; the sync App does not need a bypass here.

## Troubleshooting

### Version mismatch between files

```bash
# Sync version from __version__.py (source of truth) to spec
python3 .github/scripts/sync_version.py
```

### Build fails in CI

Check the Actions tab for detailed logs. Common issues:
- Missing dependencies in spec file
- Python syntax errors
- Spec file syntax errors

### Artifacts not found during promotion

Promotion reads published test packages, not expiring Actions artifacts. Wait
for at least one test pre-release before merging `test` to `main`. If the
other platform publishes later, rerun promotion on `main` to add it.

## FAQ

**Q: Why build on merge to `test` instead of `main`?**
A: This makes test packages available on each channel before promoting to
stable. GitHub promotes the exact Windows and macOS binaries; Copr and
Launchpad build their own native packages.

**Q: Why not rebuild on `main`?**
A: GitHub promotes the exact Windows and macOS binaries to avoid introducing
differences. The native Linux channels build outside GitHub.

**Q: Can I build for just one distro?**
A: For Fedora, use the local build helper for your system or request an
individual Copr chroot from the Copr CLI.

**Q: How do I handle hotfixes?**
A: Create a hotfix branch from `main`, make changes, bump version, and follow the same PR workflow: hotfix → test → main.

**Q: Where can users download releases?**
A: The [installation wiki](https://github.com/NyxAidios/AWS-Connect/wiki/Installation)
links to GitHub Releases for Windows/macOS and to Copr and Launchpad for Linux.
