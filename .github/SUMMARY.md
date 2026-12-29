# CI/CD Setup Summary

## What Was Implemented

### 1. **Version Management Solution** ✅

**Problem:** Version maintained in three places (`__version__.py`, `aws-connect.spec`, and `setup.py`)

**Solution:** Single source of truth approach
- **Source of truth:** `aws_connect/__version__.py`
- **Auto-sync script:** `.github/scripts/sync_version.py`
- **Auto-increment workflow:** GitHub Actions bumps the patch once per eligible push to `dev`
- Pushes changing only `.github/**` or `.gitignore` do not bump versions
- Root-level `README.md`, `INSTALLATION.md`, `CONFIGURATION.md`,
    `AWS_PERMISSIONS.md`, and `LICENSE.md` are bundled Help resources;
    changes participate in versioning, PR validation, package builds, and stable
    promotion. Non-bundled `.github` documentation retains its skips.
- CI/CD automatically syncs the version to the spec and setup files
- Validation workflow ensures consistency

**Developer Experience:**
```bash
# Push to dev; the action then commits the patch increment remotely
git push origin dev

# Wait for Auto Bump Patch on Dev to finish, then pull its commit
git pull --ff-only origin dev
```

For a minor release from `0.3.44` to `0.4.0`, set `__version__ = "0.4"`.
For a major release to `1.0.0`, set `__version__ = "1.0"`. Run the sync script,
commit all three version files, and push to `dev`; the action adds patch zero.
Setting the full `0.4.0` or `1.0.0` instead produces `.1` on that push.
See [Major and Minor Version Changes](CICD.md#major-and-minor-version-changes)
for the complete release procedure.

### 2. **GitHub Actions Workflows** ✅

#### **auto-bump-dev.yml** - Automatic version increments
- Triggers on: Eligible pushes to `dev`
- Increments three-component patch versions, or adds `.0` to two-component versions
- Synchronizes and commits all three version files; ignores its own commits

#### **validate-pr.yml** - Pre-merge validation
- Triggers on: Any PR to `dev`, `test`, or `main`
- Enforces branch flow and reports dependency changes on PRs to `dev` and `test`
- Checks Python and publishes coverage for source changes on PRs to `dev` and `test`
- Validates version consistency
- Checks spec file syntax
- Verifies Python syntax
- Tests package imports

#### **lint-workflows.yml** - Workflow lint
- Checks workflow changes in PRs to `dev` or `test` with a checksum-verified `actionlint` release

#### **build-packages.yml** - Package building
 - Triggers on: Verified `dev` → `test` merge push, manual dispatch on any branch, or the weekly reusable-workflow caller
 - Builds for: **Fedora 44, Fedora 45**
 - Builds for: **Ubuntu 24.04 LTS** and **Ubuntu 26** (one DEB tested on 26.04 LTS and 26.10)
 - Builds for: **Windows 11** (single-file executable)
 - Builds for: **macOS** (app bundle)
 - Uses: Fedora and Ubuntu containers with Windows and macOS runners (desktop-focused)
 - Artifacts stored for 90 days for promotion
 - Comments on PR with build status
 - Manual builds default to Windows + macOS, with single-platform or all-package choices and an optional source ref
 - Manual packages and test reports last 30 days; run-number filenames, no release, tags, or release baseline
 - Download branch packages from the run's Artifacts section; see [Manual Branch Builds](CICD.md#manual-branch-builds)

#### **promote-packages.yml** - Release promotion
 - Triggers on: Verified `test` → `main` merge push, including bundled-Help-only changes, or manual dispatch on `main`
 - Requires all expected package downloads before replacing a stable release
 - Carries Linux packages forward only for marked dependency-only builds with a complete same-version stable set
 - Creates GitHub Release with version tag
 - Attaches all RPM, DEB, Windows EXE, and macOS app zip packages to release
 - Comments on PR with release link

#### **Copr jobs** in the package build and promotion workflows
- Optionally rebuilds the tested Fedora source RPM in the [test or stable Copr channel](CICD.md#publishing-fedora-packages-with-copr)
- Runs after a qualifying release PR merge, without changing GitHub release gates

Build/promotion PR comments use `pull-requests: write`; package build jobs use
`contents: read`, while release publishing uses `contents: write`. The weekly
reusable-workflow caller grants both write scopes, plus
`issues: write` for failure notifications. See [workflow permissions](CICD.md#github-actions-workflows).

### 3. **Developer Tools** ✅

#### **sync_version.py**
Synchronizes the spec and setup versions from `__version__.py` and updates the
RPM changelog.

#### **build-helper.sh**
Bash script for local development:
- Check version consistency
- Sync versions
- Build RPM locally
- Build RPMs for Fedora versions using containers
- Clean build artifacts

### 4. **Documentation** ✅

- **CICD.md** - Comprehensive CI/CD documentation
- **QUICKREF.md** - Quick reference guide
- **SUMMARY.md** - Implementation overview (this file)
- [README.md](../README.md) - App overview and everyday usage
- [INSTALLATION.md](../INSTALLATION.md) - Prerequisites, installation, and launch
- [CONFIGURATION.md](../CONFIGURATION.md) - AWS profiles/login and app preferences
- [AWS_PERMISSIONS.md](../AWS_PERMISSIONS.md) - Permissions and administrator setup
- [LICENSE.md](../LICENSE.md) - Verbatim GNU AGPLv3 license, also shown in Help
- **.gitignore** - Updated to ignore RPM build artifacts
- **aws_connect/project/assets/icons** - Source-only platform icon assets
- **assets/desktop** - Linux .desktop launcher
- **aws_connect/project/assets/icons/hicolor** - Linux PNG and approved SVG icons;
    the `<size>/apps/` and `scalable/apps/` paths are preserved under
    `/usr/share/icons/hicolor/`

## Git Flow

```
┌─────────────────────────────────────────────────────────────┐
│                        DEVELOPMENT                          │
│  ┌──────────┐   PR    ┌──────────┐                          │
│  │ feature/ │────────→│   dev    │                          │
│  └──────────┘         └──────────┘                          │
└──────────────────────────┬──────────────────────────────────┘
                           │ PR
                           ↓
┌─────────────────────────────────────────────────────────────┐
│                         TESTING                             │
│                     ┌──────────┐                            │
│                     │   test   │                            │
│                     └──────────┘                            │
│                          ↓                                  │
│              ┌────────────────────────┐                     │
│              │  build-packages.yml    │                     │
│              │  - Build Fedora 44 RPMs│                     │
│              │  - Build Fedora 45 RPMs│                     │
│              │  - Build Ubuntu DEBs   │                     │
│              │  - Build Windows EXE   │                     │
│              │  - Build macOS app     │                     │
│              │  - Store artifacts     │                     │
│              └────────────────────────┘                     │
└──────────────────────────┬──────────────────────────────────┘
                           │ PR (after testing)
                           ↓
┌─────────────────────────────────────────────────────────────┐
│                       PRODUCTION                            │
│                     ┌──────────┐                            │
│                     │   main   │                            │
│                     └──────────┘                            │
│                          ↓                                  │
│              ┌───────────────────────┐                      │
│              │  promote-packages.yml │                      │
│              │  - Download packages  │                      │
│              │  - Create Release     │                      │
│              │  - Attach packages    │                      │
│              └───────────────────────┘                      │
│                          ↓                                  │
│                  GitHub Release vX.Y.Z                      │
│                          ↓                                  │
│                    📦 Users Download                        │
└─────────────────────────────────────────────────────────────┘
```

## File Structure

```
aws-connect/
├── .github/
│   ├── scripts/
│   │   ├── build-copr.sh         # Submit the tested Fedora SRPM to Copr
│   │   ├── build-helper.sh       # Local build helper
│   │   └── sync_version.py       # Version sync script
│   ├── workflows/
│   │   ├── auto-bump-dev.yml     # Increment patch on eligible dev pushes
│   │   ├── validate-pr.yml       # Pre-merge validation
│   │   ├── lint-workflows.yml    # Check workflow changes
│   │   ├── build-packages.yml    # Test releases and manual branch artifacts
│   │   └── promote-packages.yml  # Promote packages on main merge
│   ├── CICD.md                   # Full CI/CD documentation
│   └── QUICKREF.md               # Quick reference guide
├── aws_connect/
│   └── __version__.py            # 🎯 Single source of truth
├── aws-connect.spec           # Auto-synced from __version__.py
├── README.md                     # App overview and everyday usage
├── INSTALLATION.md               # User installation and launch
├── CONFIGURATION.md              # AWS and app configuration
├── AWS_PERMISSIONS.md            # Permissions and target-side setup
├── LICENSE.md                    # GNU AGPLv3 license
└── .gitignore                    # Updated for RPM artifacts
```

## RPM Package Compatibility

Packages are built for:

### Fedora 44
### Fedora 45
### Ubuntu 24.04 LTS
### Ubuntu 26.04 LTS and 26.10 (shared DEB)
### Windows 11
### macOS

## Key Benefits

1. **Single Source of Truth**: Version only needs updating in `__version__.py`
2. **No Rebuild on Release**: Promotes exact tested artifacts from test to production
3. **Desktop Focus**: Targets Fedora, Ubuntu, Windows, and macOS desktop distributions
4. **Automated**: No manual intervention needed for builds/releases
5. **Traceable**: Every release tied to a PR, every RPM to a git commit
6. **Developer Friendly**: Local build tools match CI/CD process

## Usage Examples

### For Developers

```bash
# Commit your changes and push to dev
git add .
git commit -m "Add feature"
git push origin dev

# Wait for the automatic patch increment, then pull
git pull --ff-only origin dev
```

For developer-controlled major/minor changes, follow the
[release-series procedure](CICD.md#major-and-minor-version-changes).

### For Release Managers

Wait for the version action and pull its commit, then open a PR directly from
`dev` to `test` to build packages. After testing, open a PR directly from `test`
to `main` to promote those packages. Intermediate release branches are rejected
by PR validation.

### For End Users

```bash
# Download the package from this repository's Releases page.
sudo dnf install ./aws-connect-0.2.18-1.fc45.noarch.rpm
sudo apt install ./aws-connect_0.2.18-1ubuntu2404_all.deb
# Or run the Windows executable:
# aws-connect-0.2.18-1-windows11.exe
# Or run the macOS app bundle:
# aws-connect-0.2.18-1-macos.app.zip
```

## Next Steps

Follow the [GitHub setup steps](CICD.md#setting-up-github-for-this-repository) to
publish the branches, configure Actions and branch rules, and verify the first
release through `dev` -> `test` -> `main`.
For Ubuntu APT repositories, see the [Launchpad setup guide](LAUNCHPAD.md).

## Maintenance

### Version Bump Checklist
- [ ] For a major/minor change, set a two-component version in `aws_connect/__version__.py`
- [ ] Run `python3 .github/scripts/sync_version.py` to sync the spec, changelog, and setup version
- [ ] Commit `aws_connect/__version__.py`, `aws-connect.spec`, and `setup.py` together
- [ ] Push to `dev`, wait for the action, and pull its normalized version commit
- [ ] Open `dev` -> `test`, then `test` -> `main` PRs; avoid another dev bump until the release PR merges into `test`

### Troubleshooting
- **Version mismatch**: Run `.github/scripts/sync_version.py`
- **Build fails**: Check Actions logs, verify spec file syntax
- **Missing artifacts**: Check artifact retention (90 days for test builds)

## Questions?

See full documentation in [CICD.md](CICD.md) or [QUICKREF.md](QUICKREF.md)
