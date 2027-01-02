# Quick Reference: Git Flow & CI/CD

## Version Management

### Automatic (Recommended)

GitHub Actions increments the patch remotely after each eligible push to `dev`;
no local setup is needed. Pushes changing only `.github/**` or `.gitignore`
are ignored, as are the action's own version commits. Root-level `README.md`,
`CONFIGURATION.md`, `AWS_PERMISSIONS.md`, and `LICENSE.md` are bundled Help
resources: changes participate in
versioning, PR validation, package builds, and stable promotion through the
normal branch flow. Non-bundled `.github` documentation retains its skips.

```bash
# For example, 0.3.44 becomes 0.3.45
git push origin dev

# Wait for Auto Bump Patch on Dev to finish, then pull the version commit
git pull --ff-only origin dev
```

### Major and Minor Releases

| Change | Set `__version__` To | After the Action |
|--------|----------------------|------------------|
| `0.3.44` to `0.4.0` | `"0.4"` | `0.4.0` |
| `0.3.44` to `1.0.0` | `"1.0"` | `1.0.0` |

```bash
git checkout dev
git pull --ff-only origin dev

# Set __version__ = "0.4" (or "1.0" for a major release)
vim aws_connect/__version__.py

# Sync the other two version files
python3 .github/scripts/sync_version.py

git add aws_connect/__version__.py aws-connect.spec setup.py
git commit -m "Start release series 0.4"
git push origin dev

# Wait for the action to commit 0.4.0 (or 1.0.0), then pull
git pull --ff-only origin dev
```

Setting `0.4.0` or `1.0.0` directly before pushing produces `0.4.1` or `1.0.1`.
Open the `dev` -> `test` release PR after normalization and avoid further eligible
pushes until it merges into `test`. Promote through `test` -> `main` after testing.
See [Major and Minor Version Changes](CICD.md#major-and-minor-version-changes).

## Git Workflow

```
feature/my-feature
       ↓ (PR)
      dev ──────────────────┐
       ↓ (PR)               │
      test ← Test builds    │
       ↓ (PR)               │  development
      main ← Stable builds  │  cycle
       ↓                    │
   Release vX.Y.Z           │
       ↓                    │
    Users ◄─────────────────┘
```

## Branch Flow

### Development → Testing
```bash
git checkout dev
# Wait for the version action to finish, then pull
git pull --ff-only origin dev
```
**Create PR:** `dev` → `test`
**On merge:** GitHub publishes Windows and macOS test packages independently; Copr and Launchpad build the test Linux packages.

### Testing → Production
```bash
git checkout test
git pull --ff-only origin test
```
**Create PR:** `test` → `main`
**On merge:** GitHub promotes available desktop packages to the same versioned release.
Rerun promotion on `main` to add a later build without replacing existing downloads.
Linux publishes to the stable Copr and Launchpad channels.

## Helper Commands

```bash
# Check version consistency
.github/scripts/build-helper.sh version

# Sync version
.github/scripts/build-helper.sh sync-version

# Build locally
.github/scripts/build-helper.sh build-local

# Build Fedora 44, 45, and Rawhide (requires podman)
.github/scripts/build-helper.sh build-all

# Clean artifacts
.github/scripts/build-helper.sh clean
```

## CI/CD Workflows

For a new GitHub repository, follow the [repository setup steps](CICD.md#setting-up-github-for-this-repository).

| Workflow | Trigger | Action |
|----------|---------|--------|
| **auto-bump-dev.yml** | Eligible push to `dev` | Increment patch or normalize a new release series to `.0` |
| **validate-pr.yml** | PR to dev/test/main | Enforce branch flow; on PRs to `dev` or `test`, review dependency changes and run Python checks for source changes |
| **lint-workflows.yml** | Workflow changes in PRs to `dev` or `test` | Check workflow syntax and expressions with `actionlint` |
| **build-packages.yml** | Verified `dev` → `test` merge push, or manual dispatch | Publish test packages, or download-only branch builds |
| **promote-packages.yml** | Verified `test` → `main` merge push, or manual dispatch on `main` | Create release, attach packages |
| **publish-winget.yml** | Manual dispatch on `main` after Windows promotion | [Preview generated WinGet manifests or submit an update PR](CICD.md#submitting-winget-updates) |
| **Copr jobs** in the package build and promotion workflows | Verified release merge push to `test` or `main` | Build the pinned source in the matching [Copr channel](CICD.md#publishing-fedora-packages-with-copr) |
| **sync-branches.yml** | Merge `dev` to `test` or `test` to `main` | Merge release branch changes back downstream |
| **weekly-dependency-build.yml** | Schedule or manual dispatch | Check dependencies and build Windows/macOS when a same-version stable release exists |
| **publish-ppa.yml** | Verified merge push to `test`/`main`, or manual source preparation | Prepare [Ubuntu PPA sources](LAUNCHPAD.md); on release merges, upload each series independently |

For Tumbleweed, Slowroll, and Arch Linux, [enable OBS uploads](CICD.md#enable-stable-release-uploads)
after stable promotion. GitHub sends the tagged sources; OBS builds and
publishes the binaries.

## Package Names

```
aws-connect-X.Y.Z-R.fc44.noarch.rpm
aws-connect-X.Y.Z-R.fc45.noarch.rpm
aws-connect_X.Y.Z+ppaN.A~UBUNTU_VERSION_all.deb
aws-connect-X.Y.Z-R-windows11.exe
aws-connect-X.Y.Z-R-macos.app.zip
```

## Common Scenarios

### Hotfix to Production
```bash
# 1. Create hotfix from main
git checkout main
git checkout -b hotfix/vX.Y.Z

# 2. Make fix, bump version, commit
vim <files>
vim aws_connect/__version__.py
git commit -am "Fix critical issue"

# 3. Follow normal flow: hotfix → test → main
```

### Testing a Feature Before Release

Push the feature branch, then use **Actions > Build Packages > Run workflow**.
Select that branch and leave **ref** empty, or select `dev` and set **ref** to
the feature branch if it does not yet have the updated workflow. Choose
`windows-macos` (default), `windows`, or `macos`.

```bash
gh workflow run build-packages.yml --ref dev -f ref=feature/my-feature -f platforms=windows-macos
gh run list --workflow build-packages.yml --event workflow_dispatch --limit 5
gh run watch RUN_ID
gh run download RUN_ID -n exe-windows11 -D downloads/windows
gh run download RUN_ID -n zip-macos -D downloads/macos
```

Replace `RUN_ID` with the run's ID. Packages also appear in its **Artifacts**
section. Manual builds run native regression tests, use the Actions run number
in filenames, and never create releases or tags. The updated workflow must be
on `dev` before using the CLI example. For a release, continue the normal
`dev` -> `test` -> `main` PR flow; branch artifacts cannot be promoted.

### Version Mismatch Fix
```bash
# Version in __version__.py is the source of truth
python3 .github/scripts/sync_version.py
git commit -am "Sync spec version"
```

## Artifact Retention

- **Manual branch packages and test reports:** 30 days
- **Build artifacts (test):** 90 days
- **Release artifacts (main):** Permanent (attached to GitHub Release)

## Links

- Full documentation: [CICD.md](CICD.md)
- Releases: [Repository releases](https://github.com/NyxAidios/AWS-Connect/releases)
- Actions: [Repository actions](../../../actions)
