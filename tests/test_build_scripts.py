import ast
import hashlib
import importlib.util
import json
import re
import runpy
import shlex
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import tomllib
import unittest
import xml.etree.ElementTree as ET
from fnmatch import fnmatchcase
from io import StringIO
from pathlib import Path
from shutil import copyfile, copytree
from types import ModuleType
from unittest.mock import Mock, patch

from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[1]
HELP_DOCUMENTS = ("README.md", "CONFIGURATION.md", "AWS_PERMISSIONS.md", "LICENSE.md")


def load_script(name):
    spec = importlib.util.spec_from_file_location(f"test_script_{name}", ROOT / ".github" / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    with patch.object(sys, "path", [str(ROOT / ".github/scripts"), *sys.path]):
        spec.loader.exec_module(module)
    return module


class WinGetPromotionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.output = root / "output"
        self.summary = root / "summary"
        self.stage = root / "winget"
        self.manifest_dir = Path("manifests/n/NyxAidios/AWSConnect/0.4.55")
        self.winget = load_script("prepare_winget")
        self.release = {
            "tag_name": "v0.4.55",
            "draft": False,
            "prerelease": False,
            "published_at": "2026-12-30T09:00:00Z",
            "assets": [self.asset(2), self.asset(10)],
        }

    def asset(self, build):
        name = f"aws-connect-0.4.55-{build}-windows11.exe"
        return {
            "name": name,
            "size": 42,
            "digest": f"sha256:{build:064x}",
            "browser_download_url": f"https://github.com/NyxAidios/AWS-Connect/releases/download/v0.4.55/{name}",
        }

    def search_result(self, *titles):
        return {
            "incomplete_results": False,
            "total_count": len(titles),
            "items": [{"title": title, "number": index} for index, title in enumerate(titles, 1)],
        }

    def run_prepare(self, *responses, preview_only=False):
        argv = ["prepare_winget.py", "--version", "0.4.55", "--output", str(self.stage)]
        if preview_only:
            argv.append("--preview-only")
        with (
            patch.dict(
                self.winget.os.environ, {"GITHUB_OUTPUT": str(self.output), "GITHUB_STEP_SUMMARY": str(self.summary)}
            ),
            patch.object(sys, "argv", argv),
            patch.object(self.winget, "github_api", side_effect=responses),
            patch("sys.stderr", new_callable=StringIO) as stderr,
        ):
            return self.winget.main(), stderr.getvalue()

    def test_selects_highest_stable_windows_build_and_pins_its_sha256(self):
        self.release["assets"].append({"name": "aws-connect-0.4.55-11-macos.app.zip"})
        other_versions = self.search_result(
            "New version: NyxAidios.AWSConnect version 0.4.55.1",
            "Update: NyxAidios.AWSConnect to 0.4.54",
        )
        self.assertEqual(self.run_prepare(self.release, other_versions, [{"type": "dir", "name": "0.4.54"}]), (0, ""))
        outputs = dict(line.split("=", 1) for line in self.output.read_text(encoding="utf-8").splitlines())
        self.assertEqual(
            outputs,
            {
                "version": "0.4.55",
                "installer_url": self.asset(10)["browser_download_url"],
                "installer_sha256": "0" * 63 + "A",
                "manifest_dir": self.manifest_dir.as_posix(),
            },
        )
        manifests = {path.name: path.read_text(encoding="utf-8") for path in (self.stage / self.manifest_dir).iterdir()}
        installer = "NyxAidios.AWSConnect.installer.yaml"
        locale = "NyxAidios.AWSConnect.locale.en-US.yaml"
        self.assertEqual(manifests.keys(), {installer, locale, "NyxAidios.AWSConnect.yaml"})
        for manifest in manifests.values():
            self.assertIn("\nPackageVersion: 0.4.55\n", manifest)
            self.assertNotRegex(manifest, r"@[A-Z_]+@")
        self.assertIn(f"\n  InstallerUrl: {outputs['installer_url']}\n", manifests[installer])
        self.assertIn(f'\n  InstallerSha256: "{outputs["installer_sha256"]}"\n', manifests[installer])
        self.assertIn(
            "\nLicenseUrl: https://github.com/NyxAidios/AWS-Connect/blob/v0.4.55/LICENSE.md\n", manifests[locale]
        )
        self.assertIn(
            "\nReleaseNotesUrl: https://github.com/NyxAidios/AWS-Connect/releases/tag/v0.4.55\n", manifests[locale]
        )
        self.assertIn("\nPrivacyUrl: https://github.com/NyxAidios/AWS-Connect/wiki/Privacy-Policy\n", manifests[locale])

    def test_preview_renders_from_the_release_without_querying_upstream(self):
        self.assertEqual(self.run_prepare(self.release, preview_only=True), (0, ""))
        self.assertTrue((self.stage / self.manifest_dir / "NyxAidios.AWSConnect.yaml").is_file())

    def test_invalid_template_does_not_stage_manifests(self):
        templates = self.stage.with_name("templates")
        copytree(ROOT / ".github/winget", templates)
        path = templates / "NyxAidios.AWSConnect.installer.yaml.in"
        path.write_text(
            path.read_text(encoding="utf-8").replace("@INSTALLER_SHA256@", "@STALE_HASH@"), encoding="utf-8"
        )
        with patch.object(self.winget, "TEMPLATE_DIR", templates):
            code, error = self.run_prepare(self.release, preview_only=True)
        self.assertEqual(code, 1)
        self.assertIn(path.name, error)
        self.assertIn("placeholders", error)
        self.assertFalse(self.stage.exists())
        self.assertFalse(self.output.exists())

    def test_skips_existing_versions_without_enabling_the_submission_job(self):
        cases = (
            (
                "already has an open WinGet submission: https://github.com/microsoft/winget-pkgs/pull/1",
                (self.search_result("New version: NyxAidios.AWSConnect version 0.4.55"),),
            ),
            ("already in the WinGet catalog source", (self.search_result(), [{"type": "dir", "name": "0.4.55"}])),
        )
        for expected, responses in cases:
            with self.subTest(expected=expected):
                self.assertEqual(self.run_prepare(self.release, *responses), (0, ""))
                self.assertFalse(self.output.exists())
                self.assertFalse(self.stage.exists())
                self.assertIn(expected, self.summary.read_text(encoding="utf-8"))

    def test_skips_a_stable_release_that_does_not_have_a_windows_build(self):
        release = {**self.release, "assets": [{"name": "aws-connect-0.4.55-1-macos.app.zip"}]}
        self.assertEqual(self.run_prepare(release), (0, ""))
        self.assertFalse(self.output.exists())
        self.assertFalse(self.stage.exists())
        self.assertIn("Re-run after Windows promotion", self.summary.read_text(encoding="utf-8"))

    def test_rejects_prereleases_unverified_downloads_and_incomplete_searches(self):
        bad_digest = {**self.asset(10), "digest": None}
        bad_url = {**self.asset(10), "browser_download_url": "https://example.invalid/aws-connect.exe"}
        cases = (
            ("not a published stable release", ({**self.release, "prerelease": True},)),
            ("no verified public URL, size, or SHA-256", ({**self.release, "assets": [self.asset(2), bad_digest]},)),
            ("no verified public URL, size, or SHA-256", ({**self.release, "assets": [bad_url]},)),
            ("complete search", (self.release, {**self.search_result(), "incomplete_results": True})),
            (
                "initial submission must be merged",
                (self.release, self.search_result(), subprocess.CalledProcessError(1, ["gh", "api"])),
            ),
        )
        for expected, responses in cases:
            with self.subTest(expected=expected):
                code, error = self.run_prepare(*responses)
                self.assertEqual(code, 1)
                self.assertIn(expected, error)
                self.assertFalse(self.output.exists())
                self.assertFalse(self.stage.exists())

    def test_workflow_only_submits_on_manual_main_dispatch_after_preflight(self):
        workflow = (ROOT / ".github/workflows/publish-winget.yml").read_text(encoding="utf-8")
        triggers = workflow.split("\non:\n", 1)[1].split("\npermissions:", 1)[0].strip()
        self.assertEqual(re.findall(r"(?m)^\w+:", triggers), ["workflow_dispatch:"])
        self.assertIn("preview_only:", triggers)
        prepare, submit = workflow.split("\n  submit:\n", 1)
        self.assertIn("\"$GITHUB_REF\" != 'refs/heads/main'", prepare)
        self.assertIn("!inputs.preview_only && needs.prepare.outputs.artifact_id != ''", submit)
        self.assertNotIn("secrets.", prepare)
        self.assertIn("environment: winget-stable", submit)
        self.assertIn("WINGET_CREATE_GITHUB_TOKEN: ${{ secrets.WINGET_CREATE_GITHUB_TOKEN }}", submit)
        self.assertLess(prepare.index("sha256sum --check"), prepare.index("actions/upload-artifact"))
        self.assertIn("artifact-ids: ${{ needs.prepare.outputs.artifact_id }}", submit)
        self.assertLess(submit.index("actions/download-artifact"), submit.index("& $tool submit"))


class BuildScriptTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / ".github" / "scripts").mkdir(parents=True)
        self.sync = load_script("sync_version")
        self.inject = load_script("inject_build_number")
        self.dependencies = load_script("check_dependency_versions")
        self.versions = load_script("release_versions")
        self.promotion = load_script("promote_desktop")

    def _help_build_command(self, source_root=ROOT):
        from setuptools import Distribution

        with patch("setuptools.setup") as setup:
            runpy.run_path(str(source_root / "setup.py"), run_name="__main__")
        setup.assert_called_once()
        distribution = Distribution(
            {
                "packages": setup.call_args.kwargs["packages"],
                "package_dir": {"aws_connect": str(ROOT / "aws_connect")},
                "include_package_data": False,
                "exclude_package_data": setup.call_args.kwargs.get("exclude_package_data", {}),
                "cmdclass": setup.call_args.kwargs.get("cmdclass", {}),
            }
        )
        distribution.script_name = str(ROOT / "setup.py")
        command = distribution.get_command_obj("build_py")
        command.build_lib = str(self.root / "build")
        command.ensure_finalized()
        return command

    def test_release_workflows_grant_pr_comment_permissions(self):
        for name in ("build-packages", "promote-packages", "weekly-dependency-build"):
            with self.subTest(workflow=name):
                workflow = (ROOT / f".github/workflows/{name}.yml").read_text(encoding="utf-8")
                permissions = workflow.split("\npermissions:\n", 1)[1].split("\njobs:", 1)[0]
                self.assertRegex(permissions, r"(?m)^  pull-requests: write$")
                access = "read" if name == "build-packages" else "write"
                self.assertRegex(permissions, rf"(?m)^  contents: {access}$")
                if name == "build-packages":
                    for target in ("windows", "macos"):
                        release = re.search(
                            rf"(?ms)^  create-{target}-test-release:\n.*?(?=^  \S|\Z)", workflow
                        ).group()
                        self.assertIn("permissions:\n      contents: write\n      pull-requests: write", release)
                if name == "weekly-dependency-build":
                    self.assertRegex(permissions, r"(?m)^  issues: write$")

    def test_manual_package_builds_accept_selected_or_override_ref(self):
        workflow = (ROOT / ".github/workflows/build-packages.yml").read_text(encoding="utf-8")
        dispatch = workflow.split("  workflow_dispatch:\n", 1)[1].split("  workflow_call:\n", 1)[0]
        self.assertRegex(dispatch, r"(?m)^      ref:$")
        self.assertIn("default: ''", dispatch)
        self.assertRegex(dispatch, r"(?m)^      platforms:$")
        self.assertIn("type: choice", dispatch)
        self.assertIn("default: windows-macos", dispatch)
        self.assertIn("options: [windows-macos, windows, macos]", dispatch)
        prepare = re.search(r"(?ms)^  prepare:\n.*?(?=^  \S|\Z)", workflow).group()
        condition = prepare.split("    runs-on:", 1)[0]
        self.assertIn("github.event_name == 'workflow_dispatch'", condition)
        self.assertNotIn("github.ref ==", condition)
        self.assertIn("ref: ${{ inputs.ref || '' }}", prepare)
        self.assertIn("source_sha=$(git rev-parse HEAD)", prepare)

    def test_branch_build_job_routing_preserves_release_gates(self):
        workflow = (ROOT / ".github/workflows/build-packages.yml").read_text(encoding="utf-8")
        jobs = dict(re.findall(r"(?ms)^  ([\w-]+):\n(.*?)(?=^  \S|\Z)", workflow.split("\njobs:\n", 1)[1]))
        conditions = {}
        for name, job in jobs.items():
            condition = re.search(r"(?m)^    if: (.*(?:\n      .*)*)", job).group(1)
            conditions[name] = " ".join(condition.removeprefix(">-").split())
        context = {
            "github.event_name": "workflow_dispatch",
            "github.ref": "refs/heads/dev",
            "github.repository": "NyxAidios/AWS-Connect",
            "inputs.scheduled": False,
            "inputs.platforms": "windows-macos",
            "needs.prepare.outputs.pr-number": "",
            "needs.release-merge.outputs.pr-number": "",
            "vars.COPR_ENABLED": "true",
            **{f"needs.{name}.result": "success" for name in jobs},
            "needs.release-merge.result": "skipped",
        }

        def enabled(name, values):
            condition = conditions[name].replace("always()", "True").replace("!cancelled()", "True")
            condition = re.sub(
                r"(?<!['\"])\b(true|false)\b(?!['\"])", lambda match: match.group().capitalize(), condition
            )
            condition = re.sub(
                r"\b(?:github|inputs|needs|vars)\.[\w.-]+", lambda match: repr(values[match.group()]), condition
            )
            return eval(condition.replace("&&", " and ").replace("||", " or "), {"__builtins__": {}})

        for branch in ("dev", "feature/native-builds", "main"):
            for platforms, selected in (
                ("windows-macos", {"build-windows", "build-macos"}),
                ("windows", {"build-windows"}),
                ("macos", {"build-macos"}),
            ):
                values = {
                    **context,
                    "github.ref": f"refs/heads/{branch}",
                    "inputs.platforms": platforms,
                }
                with self.subTest(branch=branch, platforms=platforms):
                    self.assertEqual({name for name in jobs if enabled(name, values)}, {"prepare", *selected})
        for scheduled, event in ((False, "push"), (True, "schedule"), (True, "workflow_dispatch")):
            values = {
                **context,
                "github.event_name": event,
                "inputs.scheduled": scheduled,
                "inputs.platforms": "",
            }
            if not scheduled:
                values.update(
                    {
                        "needs.release-merge.result": "success",
                        "needs.release-merge.outputs.pr-number": "12",
                        "needs.prepare.outputs.pr-number": "12",
                    }
                )
            with self.subTest(event=event, scheduled=scheduled):
                expected = {
                    "prepare",
                    "build-windows",
                    "build-macos",
                    "create-windows-test-release",
                    "create-macos-test-release",
                }
                if not scheduled:
                    expected.update({"release-merge", "build-copr-test"})
                    self.assertFalse(enabled("build-copr-test", {**values, "vars.COPR_ENABLED": ""}))
                self.assertEqual({name for name in jobs if enabled(name, values)}, expected)
                for platform, other in (("windows", "macos"), ("macos", "windows")):
                    publish = f"create-{platform}-test-release"
                    self.assertIn(f"needs: [prepare, build-{platform}]", jobs[publish])
                    for result in ("failure", "cancelled", "skipped", ""):
                        with self.subTest(platform=platform, result=result):
                            self.assertFalse(enabled(publish, {**values, f"needs.build-{platform}.result": result}))
                            self.assertFalse(enabled(publish, {**values, "needs.prepare.result": result}))
                            self.assertTrue(enabled(publish, {**values, f"needs.build-{other}.result": result}))

        for number, result in (("", "success"), ("", "skipped"), ("12", "failure"), ("12", "cancelled")):
            values = {
                **context,
                "github.event_name": "push",
                "needs.release-merge.outputs.pr-number": number,
                "needs.release-merge.result": result,
            }
            with self.subTest(pr=number, result=result):
                self.assertFalse(enabled("prepare", values))
                self.assertFalse(enabled("build-copr-test", values))

    def test_copr_credentials_are_read_by_the_protected_job_not_a_reusable_workflow(self):
        for workflow, channel in (("build-packages", "test"), ("promote-packages", "stable")):
            with self.subTest(channel=channel):
                text = (ROOT / f".github/workflows/{workflow}.yml").read_text(encoding="utf-8")
                job = re.search(rf"(?ms)^  build-copr-{channel}:\n.*?(?=^  \S|\Z)", text).group()
                setup, publish = job.split("- name: Build and publish in Copr", 1)
                self.assertIn(f"\n    environment: copr-{channel}\n", setup)
                self.assertIn("\n    steps:\n", setup)
                self.assertNotIn("\n    uses:", setup)
                self.assertNotIn("secrets.COPR_CONFIG", setup)
                self.assertIn("COPR_CONFIG: ${{ secrets.COPR_CONFIG }}", publish)
                self.assertIn("bash .github/scripts/build-copr.sh", publish)

    def test_branch_builds_skip_release_metadata_and_keep_downloadable_artifacts(self):
        workflow = (ROOT / ".github/workflows/build-packages.yml").read_text(encoding="utf-8")
        for name in ("Restore release baseline", "Store release baseline"):
            step = workflow.split(f"- name: {name}\n", 1)[1].split("\n      - name:", 1)[0]
            self.assertIn("if: github.event_name != 'workflow_dispatch' || inputs.scheduled == true", step)
        prepare = workflow.split("\n  prepare:\n", 1)[1].split("\n  build-windows:\n", 1)[0]
        self.assertIn(
            "ARTIFACT_ONLY: ${{ github.event_name == 'workflow_dispatch' && inputs.scheduled != true }}", prepare
        )
        self.assertIn('BUILD_NUMBER="$GITHUB_RUN_NUMBER"', prepare)
        self.assertIn("git tag -l", prepare)
        self.assertIn('"$GITHUB_STEP_SUMMARY"', prepare)
        for name, artifact, interpreter in (
            ("windows", "exe-windows11", "python"),
            ("macos", "zip-macos", "python3"),
        ):
            job = re.search(rf"(?ms)^  build-{name}:\n.*?(?=^  \S|\Z)", workflow).group()
            with self.subTest(platform=name):
                self.assertIn(f"name: {artifact}", job)
                self.assertIn("retention-days: 30", job)
                self.assertLess(job.index(f"{interpreter} -m pytest tests"), job.index("pyinstaller --clean"))

    def test_installed_package_excludes_project_sources_and_assets(self):
        command = self._help_build_command()
        project = ROOT / "aws_connect/project"
        project_files = [str(path) for path in project.rglob("*") if path.is_file()]
        self.assertIn(str(project / "requirements.txt"), project_files)
        command.manifest_files = {"aws_connect": project_files}
        self.assertEqual(command.find_data_files("aws_connect", str(ROOT / "aws_connect")), [])

    def test_scalable_icon_has_valid_svg_root_and_viewbox(self):
        asset = ROOT / "aws_connect/project/assets/icons/hicolor/scalable/apps/aws-connect.svg"
        root = ET.parse(asset).getroot()
        self.assertEqual(root.tag, "{http://www.w3.org/2000/svg}svg")
        self.assertIn("viewBox", root.attrib)
        viewbox = [float(value) for value in re.split(r"[\s,]+", root.attrib["viewBox"].strip())]
        self.assertEqual(len(viewbox), 4)
        self.assertGreater(viewbox[2], 0)
        self.assertGreater(viewbox[3], 0)

    def test_opensuse_rpm_has_hicolor_directory_owners_in_build_and_install(self):
        spec = (ROOT / "aws-connect.spec").read_text(encoding="utf-8").split("%description", 1)[0]
        suse, fedora = spec.split("%if 0%{?suse_version}\n", 1)[1].split("%else\n", 1)
        self.assertRegex(suse, r"(?m)^BuildRequires:\s+hicolor-icon-theme$")
        self.assertRegex(suse, r"(?m)^Requires:\s+hicolor-icon-theme$")
        self.assertNotIn("hicolor-icon-theme", fedora)

    def test_linux_icon_staging_installs_all_sizes_in_hicolor_apps(self):
        source = "aws_connect/project/assets/icons/hicolor"
        copytree(ROOT / source, self.root / source)
        icons = sorted((self.root / source).glob("*/apps/aws-connect.png"))
        self.assertGreater(len(icons), 1)
        scalable_icon = self.root / source / "scalable/apps/aws-connect.svg"
        (scalable_icon.parent / "unrelated.svg").write_text("<svg />", encoding="utf-8")
        spec = (ROOT / "aws-connect.spec").read_text(encoding="utf-8")
        files = spec.split("%files", 1)[1].split("%changelog", 1)[0]
        self.assertIn("%{_datadir}/icons/hicolor/*/apps/aws-connect.png", files)
        self.assertIn("%{_datadir}/icons/hicolor/scalable/apps/aws-connect.svg", files)
        destination = self.root / "rpm/usr/share/icons/hicolor"
        script = (
            spec.split("python3 - <<'PY'\n", 1)[1]
            .split("\nPY", 1)[0]
            .replace('"%{buildroot}%{_datadir}/icons/hicolor"', repr(str(destination)))
        )
        command = [sys.executable, "-c", script]
        result = subprocess.run(command, cwd=self.root, capture_output=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        expected = {icon.relative_to(self.root / source): icon for icon in (*icons, scalable_icon)}
        self.assertEqual(
            {path.relative_to(destination) for path in destination.rglob("*") if path.is_file()}, expected.keys()
        )
        for path, original in expected.items():
            installed = destination / path
            self.assertEqual(installed.read_bytes(), original.read_bytes())
            if sys.platform != "win32":
                self.assertEqual(installed.stat().st_mode & 0o777, 0o644)

        empty_source = self.root / "missing-icons"
        empty_source.mkdir()
        missing_svg = self.root / "missing-svg"
        copytree(self.root / source, missing_svg / source)
        (missing_svg / source / "scalable/apps/aws-connect.svg").unlink()
        missing_pngs = self.root / "missing-pngs"
        svg_only = missing_pngs / source / "scalable/apps/aws-connect.svg"
        svg_only.parent.mkdir(parents=True)
        svg_only.write_bytes(scalable_icon.read_bytes())
        for directory in (empty_source, missing_svg, missing_pngs):
            with self.subTest(directory=directory.name):
                result = subprocess.run(command, cwd=directory, capture_output=True, encoding="utf-8")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("FileNotFoundError", result.stderr)

    def test_package_metadata_declares_agplv3_and_ships_license(self):
        with patch("setuptools.setup") as setup:
            runpy.run_path(str(ROOT / "setup.py"), run_name="__main__")
        self.assertEqual(setup.call_args.kwargs.get("license"), "AGPL-3.0-only")
        self.assertEqual(setup.call_args.kwargs.get("license_files"), ["LICENSE.md"])
        spec = (ROOT / "aws-connect.spec").read_text(encoding="utf-8")
        self.assertRegex(spec, r"(?m)^License:\s+AGPL-3\.0-only$")
        files = spec.split("%files", 1)[1].split("%changelog", 1)[0]
        self.assertRegex(files, r"(?m)^%license LICENSE\.md$")
        self.assertEqual((ROOT / "debian/docs").read_text(encoding="utf-8").splitlines(), ["LICENSE.md"])
        self.assertIn("License: AGPL-3.0-only", (ROOT / "debian/copyright").read_text(encoding="utf-8"))
        self.assertIn("dh_compress -XLICENSE.md", (ROOT / "debian/rules").read_text(encoding="utf-8"))

    def test_build_py_stages_canonical_help_documents(self):
        command = self._help_build_command()
        command.run()
        outputs = [Path(output) for output in command.get_outputs()]
        for name in HELP_DOCUMENTS:
            with self.subTest(document=name):
                target = Path(command.build_lib) / "aws_connect" / "docs" / name
                self.assertTrue(target.is_file(), str(target))
                self.assertEqual(target.read_bytes(), (ROOT / name).read_bytes())
                self.assertEqual(outputs.count(target), 1)

    def test_build_py_packages_current_login_modules_without_extra_python_sources(self):
        command = self._help_build_command()
        command.run()
        expected = set()
        for package in command.packages:
            directory = Path(command.get_package_dir(package))
            expected.update(Path(*package.split(".")) / path.name for path in directory.glob("*.py"))
        actual = {path.relative_to(command.build_lib) for path in Path(command.build_lib).rglob("*.py")}
        self.assertEqual(actual, expected)
        for relative in ("aws_connect/aws_login.py", "aws_connect/aws/sso.py"):
            with self.subTest(module=relative):
                self.assertEqual((Path(command.build_lib) / relative).read_bytes(), (ROOT / relative).read_bytes())

    def test_editable_build_maps_docs_to_canonical_files_without_source_copies(self):
        command = self._help_build_command()
        command.editable_mode = True
        command.run()
        mapping = command.get_output_mapping()
        outputs = command.get_outputs()
        for name in HELP_DOCUMENTS:
            target = str(Path(command.build_lib) / "aws_connect" / "docs" / name)
            self.assertEqual(mapping[target], str(ROOT / name))
            self.assertEqual(outputs.count(target), 1)
            self.assertFalse(Path(target).exists())

    def test_missing_canonical_docs_fail_build_and_output_collection(self):
        (self.root / "setup.py").write_text((ROOT / "setup.py").read_text(encoding="utf-8"), encoding="utf-8")
        for name in HELP_DOCUMENTS:
            copyfile(ROOT / name, self.root / name)
        for name in HELP_DOCUMENTS:
            (self.root / name).unlink()
            command = self._help_build_command(self.root)
            for operation in (command.run, command.get_outputs, command.get_output_mapping, command.get_source_files):
                with self.subTest(document=name, operation=operation.__name__), self.assertRaises(FileNotFoundError):
                    operation()
            copyfile(ROOT / name, self.root / name)

    def _frozen_spec(self, platform, data=()):
        analysis = Mock(return_value=Mock(datas=list(data), binaries=[]))
        executable, bundle = Mock(), Mock()
        hooks = ModuleType("PyInstaller.utils.hooks")
        hooks.collect_submodules = Mock(return_value=[])
        with (
            patch.object(sys, "platform", platform),
            patch.dict(
                sys.modules,
                {
                    "PyInstaller": ModuleType("PyInstaller"),
                    "PyInstaller.utils": ModuleType("PyInstaller.utils"),
                    "PyInstaller.utils.hooks": hooks,
                },
            ),
        ):
            runpy.run_path(
                str(ROOT / "aws_connect/project/aws-connect.spec"),
                init_globals={
                    "Analysis": analysis,
                    "PYZ": Mock(),
                    "EXE": executable,
                    "BUNDLE": bundle,
                },
            )
        return analysis, executable, bundle

    def test_frozen_payload_keeps_required_services_and_shared_sdk_data(self):
        services = ("ec2", "ecs", "eks", "rds", "s3", "ssm", "sts", "sso", "sso-oidc", "signin")
        names = [
            f"botocore/data/{service}/2026-01-01/{model}"
            for service in services
            for model in (
                "service-2.json.gz",
                "service-2.sdk-extras.json",
                "endpoint-rule-set-1.json.gz",
                "paginators-1.json",
                "waiters-2.json",
            )
        ]
        names.extend(
            [
                "botocore/data/_retry.json",
                "botocore/data/endpoints.json",
                "botocore/data/partitions.json",
                "botocore/data/sdk-default-configuration.json",
                "botocore/cacert.pem",
                "boto3/data/ec2/2016-11-15/resources-1.json",
                "boto3/data/s3/2006-03-01/resources-1.json",
                "aws_connect/docs/README.md",
                "aws_connect/docs/CONFIGURATION.md",
                "aws_connect/docs/AWS_PERMISSIONS.md",
                "aws_connect/docs/LICENSE.md",
                "aws-connect.png",
                "aws-connect.ico",
                "awscrt/_awscrt.pyd",
                "other_package/data/example.json",
                "other_package/translations/qtbase_fr.qm",
                "boto3/data/shared.json",
            ]
        )
        unused = [
            f"{package}/data/{service}/2026-01-01/service-2.json.gz"
            for package in ("botocore", "boto3")
            for service in ("dynamodb", "lambda", "iam", "s3control")
        ]
        unused.extend(
            [
                "PyQt6/Qt6/translations/qtbase_fr.qm",
                "PyQt6/Qt/translations/qtbase_de.qm",
            ]
        )
        for platform in ("win32", "darwin", "linux"):
            for separator in ("/", "\\"):
                with self.subTest(platform=platform, separator=separator):
                    retained = [(name.replace("/", separator), "source", "DATA") for name in names]
                    removed = [(name.replace("/", separator), "source", "DATA") for name in unused]
                    analysis, executable, _ = self._frozen_spec(platform, [*retained, *removed])
                    expected = [*retained, *removed] if platform == "linux" else retained
                    self.assertEqual(analysis.return_value.datas, expected)
                    self.assertEqual(executable.call_args.args[4], expected)
                    self.assertEqual(analysis.call_args.kwargs["optimize"], 0)
                    self.assertFalse(executable.call_args.kwargs["strip"])

    def test_trimmed_sdk_data_loads_real_clients_paginators_and_waiters(self):
        import botocore
        from botocore.loaders import Loader
        from botocore.session import Session

        source_root = Path(botocore.__file__).parent
        data = [
            (f"botocore/{path.relative_to(source_root).as_posix()}", str(path), "DATA")
            for path in (source_root / "data").rglob("*")
            if path.is_file()
        ]
        analysis, _, _ = self._frozen_spec("win32", data)
        for destination, source, _ in analysis.return_value.datas:
            target = self.root / destination
            target.parent.mkdir(parents=True, exist_ok=True)
            copyfile(source, target)
        loader = Loader(
            extra_search_paths=[str(self.root / "botocore/data")],
            include_default_search_paths=False,
        )
        services = {"ec2", "ecs", "eks", "rds", "s3", "ssm", "sts", "sso", "sso-oidc"}
        if "signin" in Loader().list_available_services("service-2"):
            services.add("signin")
        self.assertEqual(set(loader.list_available_services("service-2")), services)
        session = Session()
        session.register_component("data_loader", loader)
        for service in sorted(services):
            with self.subTest(service=service):
                client = session.create_client(
                    service,
                    region_name="us-east-1",
                    aws_access_key_id="testing",
                    aws_secret_access_key="testing",
                )
                close = getattr(client, "close", None)
                if close:
                    self.addCleanup(close)
                self.assertTrue(client.meta.service_model.operation_names)
                if service == "s3":
                    client.get_paginator("list_objects_v2")
                    client.get_waiter("object_exists")
                elif service == "ec2":
                    client.get_paginator("describe_instances")
                    client.get_waiter("instance_running")
                elif service == "rds":
                    client.get_paginator("describe_db_instances")
                    client.get_waiter("db_instance_available")
                elif service == "ssm":
                    start = client.meta.service_model.operation_model("StartSession")
                    self.assertIn("Reason", start.input_shape.members)
                    self.assertTrue({"SessionId", "StreamUrl", "TokenValue"} <= set(start.output_shape.members))
                    terminate = client.meta.service_model.operation_model("TerminateSession")
                    self.assertEqual(set(terminate.input_shape.members), {"SessionId"})

    def test_frozen_gui_hook_filters_plugins_before_dependency_collection(self):
        hook_path = ROOT / "aws_connect/project/hooks/hook-PyQt6.QtGui.py"
        for platform in ("win32", "darwin", "linux"):
            prefix, extension = ("", ".dll") if platform == "win32" else ("lib", ".dylib")
            native = "qwindows" if platform == "win32" else "qcocoa"
            for separator in ("/", "\\"):
                with self.subTest(platform=platform, separator=separator):
                    retained = [
                        (f"/qt/plugins/{kind}/{prefix}{name}{extension}", f"PyQt6/Qt6/plugins/{kind}")
                        for kind, name in (
                            ("platforms", native),
                            ("platforms", "qoffscreen"),
                            ("imageformats", "qico"),
                            ("imageformats", "qicns"),
                            ("imageformats", "qsvg"),
                            ("imageformats", "qpng"),
                            ("styles", "qnative"),
                            ("platformthemes", "qnative"),
                            ("accessible", "qtaccessiblewidgets"),
                            ("tls", "qopensslbackend"),
                        )
                    ]
                    unused = [
                        (f"/qt/plugins/{kind}/{prefix}{name}{extension}", f"PyQt6/Qt6/plugins/{kind}")
                        for kind, name in (
                            ("platforms", "qminimal"),
                            ("platforms", "qvnc"),
                            ("platforms", "qcocoa" if platform == "win32" else "qwindows"),
                            ("imageformats", "qgif"),
                            ("imageformats", "qjpeg"),
                            ("imageformats", "qpdf"),
                            ("imageformats", "qwebp"),
                            ("imageformats", "qtiff"),
                            ("imageformats", "qtga"),
                            ("imageformats", "qwbmp"),
                        )
                    ]
                    retained = [tuple(part.replace("/", separator) for part in entry) for entry in retained]
                    unused = [tuple(part.replace("/", separator) for part in entry) for entry in unused]
                    imports, data = ["PyQt6.QtCore"], [("qtbase_fr.qm", "PyQt6/Qt6/translations")]
                    qt_hooks = ModuleType("PyInstaller.utils.hooks.qt")
                    qt_hooks.add_qt6_dependencies = Mock(return_value=(imports, [*retained, *unused], data))
                    with (
                        patch.object(sys, "platform", platform),
                        patch.dict(
                            sys.modules,
                            {
                                "PyInstaller.utils.hooks.qt": qt_hooks,
                            },
                        ),
                    ):
                        result = runpy.run_path(str(hook_path))
                    qt_hooks.add_qt6_dependencies.assert_called_once_with(str(hook_path))
                    self.assertEqual(result["hiddenimports"], imports)
                    self.assertEqual(result["datas"], data)
                    self.assertEqual(result["binaries"], [*retained, *unused] if platform == "linux" else retained)
                    analysis, _, _ = self._frozen_spec(platform)
                    self.assertEqual(
                        analysis.call_args.kwargs["hookspath"],
                        [] if platform == "linux" else [str(hook_path.parent)],
                    )
        manifest = (ROOT / "MANIFEST.in").read_text(encoding="utf-8")
        self.assertIn("recursive-include aws_connect/project/hooks *.py", manifest)

    def test_frozen_build_stages_docs_with_the_same_resource_layout(self):
        for platform, extension in (("linux", ".png"), ("win32", ".ico"), ("darwin", ".icns")):
            with self.subTest(platform=platform):
                analysis, executable, bundle = self._frozen_spec(platform)
                icon_dir = ROOT / "aws_connect/project/assets/icons"
                png_icon = icon_dir / "hicolor/1024x1024/apps/aws-connect.png"
                expected_icon = png_icon if platform == "linux" else icon_dir / f"aws-connect{extension}"
                self.assertEqual(executable.call_args.kwargs["icon"], str(expected_icon))
                data = [(Path(source), Path(destination)) for source, destination in analysis.call_args.kwargs["datas"]]
                self.assertIn((png_icon, Path(".")), data)
                if platform == "win32":
                    self.assertIn((icon_dir / "aws-connect.ico", Path(".")), data)
                if platform == "darwin":
                    self.assertEqual(bundle.call_args.kwargs["icon"], str(icon_dir / "aws-connect.icns"))
                for name in HELP_DOCUMENTS:
                    destination = Path("aws_connect/docs") / Path(name).parent
                    self.assertIn((ROOT / name, destination), data)
        manifest = (ROOT / "MANIFEST.in").read_text(encoding="utf-8")
        for name in HELP_DOCUMENTS:
            self.assertIn(f"include {name}", manifest)
        self.assertIn("include aws_connect/project/aws-connect.spec", manifest)

    def test_version_extraction_does_not_execute_source(self):
        (self.root / "aws_connect").mkdir()
        (self.root / "aws_connect" / "__version__.py").write_text(
            'raise RuntimeError("do not execute")\n__version__ = "1.2.3"\n'
        )
        with patch.object(self.sync, "__file__", str(self.root / ".github" / "scripts" / "sync_version.py")):
            self.assertEqual(self.sync.get_version_from_python(), "1.2.3")

    def test_spec_and_setup_sync_preserve_unrelated_content(self):
        spec = self.root / "app.spec"
        spec.write_text(
            "Name: aws-connect\nVersion: 0.1.0\nRelease: 1%{?dist}\n%check\n%pytest\n%changelog\n* Mon Jan 01 2024 Name <email> - 0.1.0-1\n"
        )
        setup = self.root / "setup.py"
        setup.write_text('setup(version="0.1.0", extras_require={"test": ["pytest"]})\n')
        with patch.dict(self.sync.os.environ, {"BUILD_NUMBER": "7"}), patch("builtins.print"):
            self.sync.update_spec_version_and_changelog(spec, "1.2.3")
            self.sync.update_setup_py_version(setup, "1.2.3")
            self.assertFalse(self.sync.update_spec_version_and_changelog(spec, "1.2.3"))
        self.assertIn("Version:   1.2.3", spec.read_text())
        self.assertIn("Release:   7%{?dist}", spec.read_text())
        self.assertIn("%check\n%pytest", spec.read_text())
        self.assertIn('extras_require={"test": ["pytest"]}', setup.read_text())

    def test_dev_auto_bump_normalizes_release_series_and_syncs_versions(self):
        workflow = (ROOT / ".github/workflows/auto-bump-dev.yml").read_text(encoding="utf-8")
        script = textwrap.dedent(
            workflow.split("python3 - <<'PY' >> \"$GITHUB_OUTPUT\"\n", 1)[1].split("\n          PY", 1)[0]
        )
        (self.root / "aws_connect").mkdir()
        version = self.root / "aws_connect" / "__version__.py"
        spec = self.root / "aws-connect.spec"
        setup = self.root / "setup.py"
        for current, expected in (
            ("0.3.44", "0.3.45"),
            ("0.4", "0.4.0"),
            ("1.0", "1.0.0"),
            ("0.4.0", "0.4.1"),
            ("1.0.0", "1.0.1"),
        ):
            with self.subTest(current=current):
                version.write_text(f'__version__ = "{current}"\n', encoding="utf-8")
                spec.write_text(
                    "Name: aws-connect\nVersion: 0.3.44\n%changelog\n" "* Mon Jan 01 2024 Name <email> - 0.3.44-1\n",
                    encoding="utf-8",
                )
                setup.write_text('setup(version="0.3.44")\n', encoding="utf-8")
                with (
                    patch.object(self.sync, "__file__", str(self.root / ".github/scripts/sync_version.py")),
                    patch.dict(self.sync.os.environ, {"BUILD_NUMBER": "", "GITHUB_OUTPUT": str(self.root / "output")}),
                    patch("builtins.print"),
                ):
                    self.assertEqual(self.sync.main(), 0)
                    result = subprocess.run(
                        [sys.executable, "-c", script],
                        cwd=self.root,
                        check=True,
                        capture_output=True,
                        encoding="utf-8",
                    )
                    self.assertEqual(result.stdout, f"version={expected}\n")
                    self.assertEqual(version.read_text(encoding="utf-8"), f'__version__ = "{expected}"\n')
                    self.assertEqual(self.sync.main(), 0)
                self.assertIn(f"Version:   {expected}", spec.read_text(encoding="utf-8"))
                self.assertIn(f" - {expected}-1", spec.read_text(encoding="utf-8"))
                self.assertIn(f'version="{expected}"', setup.read_text(encoding="utf-8"))

    def test_build_number_injection_only_changes_temporary_version(self):
        (self.root / "aws_connect").mkdir()
        version = self.root / "aws_connect" / "__version__.py"
        version.write_text('__version__ = "1.2.3"\n')
        with (
            patch.object(self.inject, "__file__", str(self.root / ".github" / "scripts" / "inject_build_number.py")),
            patch.dict(self.inject.os.environ, {"BUILD_NUMBER": "4"}),
            patch("builtins.print"),
        ):
            self.assertEqual(self.inject.main(), 0)
        self.assertEqual(version.read_text(), '__version__ = "1.2.3-4"\n')

    def test_missing_build_number_is_noop(self):
        with patch.dict(self.inject.os.environ, {"BUILD_NUMBER": ""}), patch("builtins.print"):
            self.assertEqual(self.inject.main(), 0)

    def test_packages_require_python312(self):
        setup = ast.parse((ROOT / "setup.py").read_text(encoding="utf-8"))
        requirements = [
            keyword.value
            for node in ast.walk(setup)
            if isinstance(node, ast.Call)
            for keyword in node.keywords
            if keyword.arg == "python_requires"
        ]
        self.assertEqual(len(requirements), 1)
        self.assertEqual(ast.literal_eval(requirements[0]), ">=3.12")
        spec = (ROOT / "aws-connect.spec").read_text(encoding="utf-8")
        self.assertRegex(spec, r"(?m)^BuildRequires:\s+python3-devel\s+>=\s+3\.12$")
        self.assertRegex(spec, r"(?m)^Requires:\s+python3\s+>=\s+3\.12$")
        debian = (ROOT / "debian/control").read_text(encoding="utf-8")
        self.assertRegex(debian, r"(?m)^\s+python3 \(>= 3\.12\),$")
        manifest = (ROOT / "MANIFEST.in").read_text(encoding="utf-8")
        self.assertIn("include aws-connect.spec", manifest)

    def test_native_login_dependencies_are_optional_for_system_sdk_packages(self):
        setup = ast.parse((ROOT / "setup.py").read_text(encoding="utf-8"))
        setup_call = next(
            node
            for node in ast.walk(setup)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "setup"
        )
        metadata = {keyword.arg: keyword.value for keyword in setup_call.keywords}
        requirements = ast.literal_eval(metadata["install_requires"])
        extras = ast.literal_eval(metadata["extras_require"])
        self.assertIn("boto3", requirements)
        self.assertIn("botocore", requirements)
        self.assertFalse(any("awscrt" in requirement or "[crt]" in requirement for requirement in requirements))
        self.assertEqual(extras["login"], ["boto3[crt]>=1.41.0"])
        self.assertEqual(extras["test"], ["pytest>=7", "pytest-cov>=4", "setuptools>=64.0"])
        self.assertFalse(any(requirement.startswith("setuptools") for requirement in requirements))
        frozen = (ROOT / "aws_connect/project/requirements.txt").read_text(encoding="utf-8").splitlines()
        self.assertIn("boto3[crt]>=1.41.0", frozen)
        self.assertIn(
            "include aws_connect/project/requirements.txt",
            (ROOT / "MANIFEST.in").read_text(encoding="utf-8"),
        )

    def test_copr_builds_fedora_packages_from_pinned_source(self):
        build = (ROOT / ".github/workflows/build-packages.yml").read_text(encoding="utf-8")
        promotion = (ROOT / ".github/workflows/promote-packages.yml").read_text(encoding="utf-8")
        script = (ROOT / ".github/scripts/build-copr.sh").read_text(encoding="utf-8")
        self.assertIn("buildscm \\\n", script)
        self.assertIn('--commit "$source_sha" --spec aws-connect.spec --method make_srpm', script)
        self.assertIn("COPR_SOURCE_SHA: ${{ needs.prepare.outputs.source_sha }}", build)
        self.assertIn("COPR_SOURCE_SHA: ${{ needs.promote-packages.outputs.copr_source_sha }}", promotion)
        self.assertIn("copr_source_sha: ${{ steps.promote.outputs.copr_source_sha }}", promotion)
        self.assertTrue((ROOT / ".copr/Makefile").is_file())
        self.assertIn("include .copr/Makefile", (ROOT / "MANIFEST.in").read_text(encoding="utf-8"))

    def test_obs_stages_both_recipes_from_one_tagged_archive(self):
        obs = load_script("prepare_obs_source")
        spec = (ROOT / "aws-connect.spec").read_bytes()
        template = (ROOT / "packaging/obs/PKGBUILD.in").read_bytes()
        version = re.search(rb"^Version:[ \t]+(\S+)", spec, re.MULTILINE)[1].decode("ascii")
        tag, commit = f"v{version}", "a" * 40
        archive = b"tagged archive bytes"
        output = self.root / "obs"
        with patch.object(
            obs,
            "git",
            side_effect=(
                commit.encode("ascii"),
                spec,
                f'__version__ = "{version}"\n'.encode("ascii"),
                template,
                archive,
            ),
        ) as git:
            obs.prepare_source(tag, output)
        git.assert_any_call("rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}")
        git.assert_called_with("archive", "--format=tar.gz", f"--prefix=aws-connect-{version}/", commit)
        self.assertEqual((output / "aws-connect.spec").read_bytes(), spec)
        self.assertEqual((output / f"aws-connect-{version}.tar.gz").read_bytes(), archive)
        pkgbuild = (output / "PKGBUILD").read_text(encoding="utf-8")
        self.assertIn(f"pkgver={version}\n", pkgbuild)
        self.assertIn(f"sha256sums=('{hashlib.sha256(archive).hexdigest()}')", pkgbuild)

    def test_obs_refuses_to_stage_a_mismatched_release(self):
        obs = load_script("prepare_obs_source")
        output = self.root / "obs"
        with (
            patch.object(obs, "git", side_effect=(b"a" * 40, b"Version: 1.2.3\n", b'__version__ = "1.2.4"\n')),
            self.assertRaisesRegex(ValueError, "does not match the app and RPM versions"),
        ):
            obs.prepare_source("v1.2.3", output)
        self.assertFalse(output.exists())

    def test_obs_stages_only_the_verified_merge_commit(self):
        obs = load_script("prepare_obs_source")
        output = self.root / "obs"
        with (
            patch.object(obs, "git", return_value=b"a" * 40) as git,
            self.assertRaisesRegex(ValueError, "does not point to the verified release commit"),
        ):
            obs.prepare_source("v1.2.3", output, expected_commit="b" * 40)
        git.assert_called_once_with("rev-parse", "--verify", "refs/tags/v1.2.3^{commit}")
        self.assertFalse(output.exists())

    def test_obs_publishes_only_new_stable_sources(self):
        obs = load_script("publish_obs")
        bundle = self.root / "bundle"
        bundle.mkdir()
        incoming = {"PKGBUILD": b"arch recipe", "aws-connect.spec": b"rpm recipe", "aws-connect-1.10.0.tar.gz": b"src"}
        for name, contents in incoming.items():
            (bundle / name).write_bytes(contents)

        for initial_version, same_bytes, expected in (
            ("1.9.0", False, "Submitted"),
            ("1.10.0", True, "already in OBS"),
            ("1.10.0", False, "Refusing to replace"),
            ("1.11.0", False, "newer release"),
        ):
            previous_archive = f"aws-connect-{initial_version}.tar.gz"

            def execute(command, *, cwd=None, **options):
                if command[0] == "ssh-keygen":
                    options["stdout"].write(b"fixture public key\n")
                    return Mock()
                verb, *arguments = command[6:]
                if verb == "api":
                    return Mock(stdout='<package name="aws-connect"/>')
                if verb == "checkout":
                    checkout = Path(arguments[arguments.index("--output-dir") + 1])
                    (checkout / ".osc").mkdir(parents=True)
                    for name, contents in (
                        incoming if same_bytes else {**{name: b"old" for name in obs.RECIPES}, previous_archive: b"old"}
                    ).items():
                        (checkout / name).write_bytes(contents)
                elif verb == "rm":
                    self.assertEqual(arguments, [previous_archive])
                    (cwd / previous_archive).unlink()
                elif verb == "commit":
                    self.assertEqual(
                        {path.name: path.read_bytes() for path in cwd.iterdir() if path.is_file()}, incoming
                    )
                return Mock()

            with self.subTest(initial_version=initial_version, expected=expected):
                with patch.object(obs.subprocess, "run", side_effect=execute) as command:
                    if expected == "Refusing to replace":
                        with self.assertRaisesRegex(ValueError, expected):
                            obs.publish(bundle, "obs-fixture", "fixture credential")
                    else:
                        self.assertIn(expected, obs.publish(bundle, "obs-fixture", "fixture credential"))
                operations = [call.args[0][6] for call in command.call_args_list if call.args[0][0] == "osc"]
                expected_upload = ["rm", "add", "commit"] if expected == "Submitted" else []
                self.assertEqual(operations, ["api", "checkout", *expected_upload])

    def test_obs_does_not_replace_a_package_still_managed_by_scm_sync(self):
        obs = load_script("publish_obs")
        bundle = self.root / "bundle"
        bundle.mkdir()
        for name in (*obs.RECIPES, "aws-connect-1.2.3.tar.gz"):
            (bundle / name).write_bytes(b"fixture")
        metadata = '<package name="aws-connect"><scmsync>https://example.invalid/repo</scmsync></package>'
        with (
            patch.object(obs.subprocess, "run", side_effect=[Mock(), Mock(stdout=metadata)]) as command,
            self.assertRaisesRegex(ValueError, "Disconnect SCM Sync"),
        ):
            obs.publish(bundle, "obs-fixture", "fixture credential")
        self.assertEqual(command.call_count, 2)

    def test_obs_upload_requires_the_protected_stable_promotion(self):
        workflow = (ROOT / ".github/workflows/promote-packages.yml").read_text(encoding="utf-8")
        _, publish = workflow.split("\n  publish-obs:\n", 1)
        gate, credentials = publish.split("- name: Commit the release sources to OBS", 1)
        self.assertIn("needs: [release-merge, promote-packages]", gate)
        for requirement in (
            "github.event_name == 'push'",
            "github.ref == 'refs/heads/main'",
            "vars.OBS_ENABLED == 'true'",
            "needs.release-merge.outputs.pr-number != ''",
            "environment: obs-stable",
            '--expected-commit "$GITHUB_SHA"',
        ):
            self.assertIn(requirement, gate)
        self.assertNotIn("secrets.", gate)
        self.assertIn("OBS_SSH_KEY: ${{ secrets.OBS_SSH_KEY }}", credentials)

    def test_copr_targets_rawhide_only_in_test_project(self):
        script = (ROOT / ".github/scripts/build-copr.sh").read_text(encoding="utf-8")
        routing = script.split("\ncase ", 1)[1].split("\nsource_sha=", 1)[0]
        routes = dict(re.findall(r"(?ms)^\s+(test|main)\)(.*?)\s*;;", "case " + routing))
        self.assertEqual(routes.keys(), {"test", "main"})
        for branch, project in (("test", "AWS-Connect-test"), ("main", "AWS-Connect")):
            with self.subTest(branch=branch):
                self.assertIn(f"project=nyxaidios/{project}", routes[branch])
                self.assertEqual("fedora-rawhide-x86_64" in routes[branch], branch == "test")
        self.assertIn("--chroot fedora-44-x86_64", script)
        self.assertIn("--chroot fedora-45-x86_64", script)
        self.assertEqual(script.count("fedora-rawhide-x86_64"), 1)

    def test_local_build_helper_matches_supported_fedora_targets(self):
        helper = (ROOT / ".github/scripts/build-helper.sh").read_text(encoding="utf-8")
        self.assertIn("for FEDORA_VERSION in 44 45 rawhide; do", helper)
        self.assertIn("docker.io/library/fedora:${FEDORA_VERSION}", helper)
        self.assertIn("/workspace/rpmbuild/fedora${FEDORA_VERSION}", helper)
        self.assertIn("rpmbuild -ba aws-connect.spec", helper)
        for package in (
            "python3-pip",
            "python3-wheel",
            "python3-build",
            "pyproject-rpm-macros",
            "python3-pytest",
            "python3-pyqt6",
            "python3-boto3",
            "python3-botocore",
        ):
            self.assertIn(package, helper)
        manifest = (ROOT / "MANIFEST.in").read_text(encoding="utf-8")
        self.assertIn("include .github/scripts/build-helper.sh", manifest)

    def test_linux_ci_covers_python312_and315(self):
        manifest = (ROOT / "MANIFEST.in").read_text(encoding="utf-8")
        validation = (ROOT / ".github/workflows/validate-pr.yml").read_text(encoding="utf-8")
        for name in (
            "auto-bump-dev",
            "build-packages",
            "lint-workflows",
            "promote-packages",
            "publish-ppa",
            "validate-pr",
            "verify-release-merge",
            "weekly-dependency-build",
        ):
            self.assertIn(f"include .github/workflows/{name}.yml", manifest)
            self.assertIn(f"- '.github/workflows/{name}.yml'", validation)
        self.assertIn("python-version: ['3.12', '3.15']", validation)
        self.assertIn("python-version: ${{ matrix.python-version }}", validation)
        self.assertIn("name: tests-linux-python${{ matrix.python-version }}", validation)
        self.assertNotIn("tests-linux-python314", validation)
        self.assertIn("fail-fast: false", validation)
        for name, count in (("weekly-dependency-build", 1), ("auto-bump-dev", 1)):
            with self.subTest(workflow=name):
                workflow = (ROOT / f".github/workflows/{name}.yml").read_text(encoding="utf-8")
                self.assertEqual(re.findall(r"python-version: '([^']+)'", workflow), ["3.15"] * count)

    def test_release_merge_verifier_only_accepts_the_exact_same_repository_merge(self):
        workflow = (ROOT / ".github/workflows/verify-release-merge.yml").read_text(encoding="utf-8")
        script = textwrap.dedent(workflow.split("python3 - <<'PY'\n", 1)[1].split("\n          PY", 1)[0])
        program = self.root / "verify_merge.py"
        program.write_text(script, encoding="utf-8")
        results = self.root / "github-output"
        repo = "example/aws-connect"
        sha = "1" * 64

        def branch(name, repository=repo):
            return {"ref": name, "repo": {"full_name": repository}}

        def check(base, pages):
            results.unlink(missing_ok=True)
            environment = {
                "GITHUB_REPOSITORY": repo,
                "GITHUB_REF_NAME": base,
                "GITHUB_SHA": sha,
                "GITHUB_OUTPUT": str(results),
            }
            with (
                patch.dict("os.environ", environment),
                patch("subprocess.check_output", return_value=json.dumps(pages)) as api,
            ):
                runpy.run_path(str(program), run_name="__main__")
            api.assert_called_once_with(
                ["gh", "api", "--paginate", "--slurp", f"repos/{repo}/commits/{sha}/pulls?per_page=100"],
                encoding="utf-8",
            )
            return results.read_text(encoding="utf-8") if results.exists() else ""

        merged = {
            "number": 12,
            "state": "closed",
            "merged_at": "2026-12-29T19:49:42Z",
            "merge_commit_sha": sha,
            "head": branch("dev"),
            "base": branch("test"),
        }
        self.assertEqual(check("test", [[], [merged]]), "pr-number=12\n")
        self.assertEqual(
            check("main", [[{**merged, "head": branch("test"), "base": branch("main")}]]), "pr-number=12\n"
        )
        for label, other in (
            ("direct push", None),
            ("back-merge", {**merged, "head": branch("main")}),
            ("fork PR", {**merged, "head": branch("dev", "fork/aws-connect")}),
            ("PR head rather than merge", {**merged, "merge_commit_sha": "2" * 64}),
            ("unmerged", {**merged, "merged_at": None}),
        ):
            with self.subTest(label=label):
                self.assertEqual(check("test", [[other]] if other else [[]]), "")
        with self.assertRaisesRegex(SystemExit, "Ambiguous"):
            check("test", [[merged, {**merged, "number": 13}]])

    def test_ppa_source_builder_trusts_only_the_mounted_checkout(self):
        workflow = (ROOT / ".github/workflows/publish-ppa.yml").read_text(encoding="utf-8")
        prepare = workflow.split("- name: Prepare unsigned source uploads\n", 1)[1].split("\n      - name:", 1)[0]
        command = next(
            line
            for line in prepare.replace("\\\n", "").splitlines()
            if "python3 .github/scripts/build_ppa_source.py " in line
        )
        tokens = shlex.split(command)
        git_config = dict(token.split("=", 1) for token in tokens[: tokens.index("python3")])
        self.assertEqual(
            git_config,
            {
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": "safe.directory",
                "GIT_CONFIG_VALUE_0": "$GITHUB_WORKSPACE",
            },
        )

    def test_ppa_publishes_each_ubuntu_series_independently(self):
        workflow = (ROOT / ".github/workflows/publish-ppa.yml").read_text(encoding="utf-8")
        prepare, publish = workflow.split("\n  publish:\n", 1)
        self.assertIn("needs: prepare", publish)
        self.assertIn("if: github.event_name == 'push'", publish)
        self.assertIn("fail-fast: false", publish)
        self.assertIn("max-parallel: 1", publish)
        self.assertIn("series: [noble, resolute, stonking]", publish)
        self.assertIn("PPA_SERIES: ${{ matrix.series }}", publish)
        self.assertIn('files=("$PPA_SERIES/"*_source.changes)', publish)
        self.assertIn('"Distribution: $PPA_SERIES"', publish)
        self.assertNotIn("for series in", publish)
        self.assertNotIn("actions/checkout", publish)
        self.assertNotIn("PPA_SIGNING_KEY", prepare)
        self.assertNotIn("continue-on-error", publish)

    def test_ppa_source_uploads_use_the_same_snapshot_and_target_each_series(self):
        ppa = load_script("build_ppa_source")
        snapshot = self.root / "snapshot"
        (snapshot / "aws_connect").mkdir(parents=True)
        (snapshot / "aws_connect" / "__version__.py").write_text('__version__ = "1.2.3"\n', encoding="utf-8")
        (snapshot / "debian").mkdir()
        commit = "abc123"
        builds = {}
        output = self.root / "uploads"

        def build(command, *, cwd, check, stdout=None):
            self.assertTrue(check)
            if command[:2] == ["git", "archive"]:
                self.assertEqual(command[-1], commit)
                with tarfile.open(fileobj=stdout, mode="w") as archive:
                    for child in snapshot.iterdir():
                        archive.add(child, arcname=child.name)
                return

            self.assertEqual(command[0], "dpkg-buildpackage")
            self.assertTrue({"-S", "-us", "-uc"}.issubset(command))
            changelog = (cwd / "debian" / "changelog").read_text(encoding="utf-8")
            match = re.match(r"aws-connect \((.+)\) (\w+); urgency=medium", changelog)
            version, series = match.groups()
            self.assertIn(f"from commit {commit}", changelog)
            self.assertIn("<ppa@example.com>", changelog)
            builds[series] = version
            for suffix in (".dsc", ".tar.xz", "_source.buildinfo", "_source.changes"):
                (cwd.parent / f"aws-connect_{version}{suffix}").write_text(series, encoding="utf-8")

        with (
            patch.object(ppa.subprocess, "check_output", return_value=f"{commit} 1760000000"),
            patch.object(ppa.subprocess, "run", side_effect=build),
        ):
            ppa.build_sources("8.2", "ppa@example.com", output)

        self.assertEqual(
            builds,
            {"noble": "1.2.3+ppa8.2~24.04", "resolute": "1.2.3+ppa8.2~26.04", "stonking": "1.2.3+ppa8.2~26.10"},
        )
        self.assertEqual(
            {path.parent.name: path.read_text(encoding="utf-8") for path in output.glob("*/*_source.changes")},
            {series: series for series in builds},
        )

    def test_pr_quality_checks_run_before_promotion_to_test(self):
        validation = (ROOT / ".github/workflows/validate-pr.yml").read_text(encoding="utf-8")
        jobs = dict(re.findall(r"(?ms)^  ([\w-]+):\n(.*?)(?=^  \S|\Z)", validation.split("\njobs:\n", 1)[1]))
        for name in ("filter", "dependency-review"):
            with self.subTest(job=name):
                guard = re.search(r"(?m)^    if: \${{ (.+) }}$", jobs[name]).group(1)
                self.assertCountEqual(guard.split(" || "), ["github.base_ref == 'dev'", "github.base_ref == 'test'"])
        self.assertIn("warn-only: true", jobs["dependency-review"])
        self.assertIn("needs: filter", jobs["validate-python"])

    def test_required_validate_check_aggregates_matrix_results(self):
        workflow = (ROOT / ".github/workflows/validate-pr.yml").read_text(encoding="utf-8")
        job = re.search(r"(?ms)^  validate:\n.*?(?=^  \S|\Z)", workflow)
        self.assertIsNotNone(job)
        gate = job.group()
        self.assertIn("name: validate", gate)
        self.assertIn("needs: [enforce, filter, validate-python]", gate)
        self.assertIn("if: ${{ always() && github.base_ref == 'test' }}", gate)
        self.assertNotIn("matrix:", gate)
        for name, expression in (
            ("ENFORCE_RESULT", "needs.enforce.result"),
            ("FILTER_RESULT", "needs.filter.result"),
            ("SOURCE_CHANGED", "needs.filter.outputs.src"),
            ("VALIDATION_RESULT", "needs.validate-python.result"),
        ):
            self.assertIn(f"{name}: ${{{{ {expression} }}}}", gate)
        script = textwrap.dedent(gate.split("python3 - <<'PY'\n", 1)[1].split("\n          PY", 1)[0])
        baseline = {
            "ENFORCE_RESULT": "success",
            "FILTER_RESULT": "success",
            "SOURCE_CHANGED": "true",
            "VALIDATION_RESULT": "success",
        }
        cases = [(baseline, True), ({**baseline, "SOURCE_CHANGED": "false", "VALIDATION_RESULT": "skipped"}, True)]
        for name in ("ENFORCE_RESULT", "FILTER_RESULT", "VALIDATION_RESULT"):
            cases.extend(({**baseline, name: result}, False) for result in ("failure", "cancelled", "skipped", ""))
        cases.extend(({**baseline, "SOURCE_CHANGED": value}, False) for value in ("", "unknown"))
        cases.extend(
            ({**baseline, "SOURCE_CHANGED": "false", "VALIDATION_RESULT": result}, False)
            for result in ("success", "failure", "cancelled", "")
        )
        for environment, success in cases:
            with self.subTest(environment=environment), patch.dict(self.sync.os.environ, environment):
                result = subprocess.run([sys.executable, "-c", script], capture_output=True, encoding="utf-8")
                self.assertEqual(result.returncode, 0 if success else 1, result.stdout + result.stderr)

    def test_bundled_docs_trigger_builds_and_validation_but_other_docs_keep_skips(self):
        cases = (
            (["README.md"], True),
            (["CONFIGURATION.md"], True),
            (["AWS_PERMISSIONS.md"], True),
            (["LICENSE.md"], True),
            ([".github/CICD.md", "README.md"], True),
            ([".github/CICD.md", "CONFIGURATION.md"], True),
            ([".github/CICD.md", "AWS_PERMISSIONS.md"], True),
            ([".github/CICD.md", "LICENSE.md"], True),
            ([".gitignore", "README.md"], True),
            ([".gitignore", "CONFIGURATION.md"], True),
            ([".gitignore", "LICENSE.md"], True),
            ([".github/CICD.md", ".github/QUICKREF.md"], False),
            ([".gitignore"], False),
            (["aws_connect/app.py"], True),
            (["debian/control"], True),
            (["tests/test_help.py"], True),
        )

        def included(paths, patterns):
            for path in paths:
                allowed = False
                for pattern in patterns:
                    negative = pattern.startswith("!")
                    if fnmatchcase(path, pattern[1:] if negative else pattern):
                        allowed = not negative
                if allowed:
                    return True
            return False

        for workflow, event in (
            ("auto-bump-dev", "push"),
            ("build-packages", "push"),
            ("promote-packages", "push"),
            ("publish-ppa", "push"),
        ):
            text = (ROOT / f".github/workflows/{workflow}.yml").read_text(encoding="utf-8")
            event_block = re.search(rf"(?ms)^  {event}:\n.*?(?=^  \S|\Z)", text).group()
            self.assertNotIn("paths-ignore:", event_block)
            entries = re.search(r"(?m)^    paths:\n((?:      - .*\n)+)", event_block)
            self.assertIsNotNone(entries)
            patterns = [ast.literal_eval(line.strip()[2:]) for line in entries.group(1).splitlines()]
            for paths, expected in (*cases, (["OTHER.md"], True), (["aws_connect/project/README.md"], True)):
                with self.subTest(workflow=workflow, paths=paths):
                    self.assertEqual(included(paths, patterns), expected)
        validation = (ROOT / ".github/workflows/validate-pr.yml").read_text(encoding="utf-8")
        entries = re.search(r"(?m)^            src:\n((?:              - .*\n)+)", validation)
        patterns = [ast.literal_eval(line.strip()[2:]) for line in entries.group(1).splitlines()]
        for paths, expected in (*cases, (["aws-connect"], True), ([".github/SECURITY.md"], False)):
            with self.subTest(workflow="validate-pr", paths=paths):
                self.assertEqual(included(paths, patterns), expected)

    def test_frozen_builds_use_python315_and_matching_reports(self):
        workflow = (ROOT / ".github/workflows/build-packages.yml").read_text(encoding="utf-8")
        for platform in ("windows", "macos"):
            with self.subTest(platform=platform):
                job = re.search(rf"(?ms)^  build-{platform}:\n.*?(?=^  \S|\Z)", workflow)
                self.assertIsNotNone(job)
                contents = job.group()
                self.assertIn("python-version: '3.15'", contents)
                self.assertNotIn("python-version: '3.14'", contents)
                self.assertIn(f"name: tests-{platform}-python315", contents)
                self.assertNotIn(f"tests-{platform}-python314", contents)

    def test_pr_installs_qt_shared_libraries_before_tests(self):
        workflow = (ROOT / ".github/workflows/validate-pr.yml").read_text(encoding="utf-8")
        before_tests = workflow.split("- name: Run regression tests with coverage", 1)[0]
        self.assertIn("apt-get install", before_tests)
        for package in ("libegl1", "libgl1", "libxkbcommon0", "libdbus-1-3", "libfontconfig1"):
            self.assertIn(package, before_tests)
        self.assertIn("QT_QPA_PLATFORM: offscreen", workflow)

    def test_pr_checks_formatting_with_configured_development_tools(self):
        with patch("setuptools.setup") as setup:
            runpy.run_path(str(ROOT / "setup.py"), run_name="__main__")
        metadata = setup.call_args.kwargs
        config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        development = metadata["extras_require"].get("dev", [])
        black_requirement = next(
            requirement for requirement in map(Requirement, development) if requirement.name == "black"
        )
        for version, supported in (
            ("26.5.0", False),
            ("26.5.1", True),
            ("26.10.1", True),
            ("27.0.0", False),
        ):
            with self.subTest(black_version=version):
                self.assertEqual(version in black_requirement.specifier, supported)
                if supported:
                    self.assertEqual(config["tool"]["black"]["required-version"], version.split(".", 1)[0])
        self.assertTrue(any(requirement.startswith("ruff==") for requirement in development))
        for requirement in metadata["install_requires"] + metadata["extras_require"]["test"]:
            self.assertFalse(requirement.startswith(("black", "ruff")))
        workflow = (ROOT / ".github/workflows/validate-pr.yml").read_text(encoding="utf-8")
        job = re.search(r"(?ms)^  validate-python:\n.*?(?=^  \S|\Z)", workflow).group()
        install = 'python -m pip install ".[test,dev]"'
        self.assertIn(install, job)
        sources = {
            "aws_connect",
            "tests",
            ".github/scripts",
            "setup.py",
            "aws-connect",
            "aws_connect/project/aws-connect.spec",
        }
        for name, prefix in (
            ("Check Python formatting", ["python", "-m", "black", "--check"]),
            ("Check Python lint", ["python", "-m", "ruff", "check"]),
        ):
            with self.subTest(check=name):
                step = re.search(rf"(?ms)^      - name: {name}\n(.*?)(?=^      - name:|\Z)", job)
                self.assertIsNotNone(step)
                arguments = shlex.split(step.group(1).split("run: |\n", 1)[1].replace("\\\n", " "))
                self.assertEqual(arguments[: len(prefix)], prefix)
                self.assertEqual(set(arguments[len(prefix) :]), sources)
                self.assertLess(job.index(install), job.index(f"- name: {name}"))

    def test_ci_jobs_install_test_dependencies_before_running_tests(self):
        validation = (ROOT / ".github/workflows/validate-pr.yml").read_text(encoding="utf-8")
        builds = (ROOT / ".github/workflows/build-packages.yml").read_text(encoding="utf-8")
        for name, workflow, interpreter in (
            ("validate-python", validation, "python"),
            ("build-windows", builds, "python"),
            ("build-macos", builds, "python3"),
        ):
            with self.subTest(job=name):
                job = re.search(rf"(?ms)^  {name}:\n.*?(?=^  \S|\Z)", workflow).group()
                extra = "test,dev" if name == "validate-python" else "test"
                install = f'{interpreter} -m pip install ".[{extra}]"'
                tests = f"{interpreter} -m pytest tests"
                self.assertIn(install, job)
                self.assertIn(tests, job)
                self.assertLess(job.index(install), job.index(tests))
                self.assertIn("QT_QPA_PLATFORM: offscreen", job)
        spec = (ROOT / "aws-connect.spec").read_text(encoding="utf-8")
        debian = (ROOT / "debian/control").read_text(encoding="utf-8").split("\nRules-Requires-Root:", 1)[0]
        for package in ("python3-pytest", "python3-setuptools", "python3-pyqt6", "python3-boto3", "python3-botocore"):
            with self.subTest(package=package):
                self.assertRegex(spec, rf"(?m)^BuildRequires: {re.escape(package)}$")
                self.assertIn(package, debian)
        self.assertIn("%pytest tests", spec)
        self.assertIn("python3 -m pytest tests", (ROOT / "debian/rules").read_text(encoding="utf-8"))

    def test_promotion_release_selection_separates_gh_slurp_from_jq(self):
        released = {"tag_name": "v0.4.53-test.1-windows", "published_at": "2026-12-29T22:00:00Z"}
        pages = [[{"draft": True, **released}], [released]]
        with patch.object(self.versions.subprocess, "run", return_value=Mock(stdout=json.dumps(pages))) as run:
            self.assertEqual(self.versions.published_releases("owner/repo"), [released])
        api = run.call_args.args[0]
        self.assertEqual(api[:2], ["gh", "api"])
        self.assertIn("--paginate", api)
        self.assertIn("--slurp", api)
        for option in ("--jq", "-q", "--template", "-t"):
            self.assertNotIn(option, api, "gh api rejects output formatting combined with --slurp")

    def test_github_release_appends_desktop_builds_without_moving_old_downloads(self):
        windows = "aws-connect-0.4.53-1-windows11.exe"
        windows_new = "aws-connect-0.4.53-2-windows11.exe"
        macos = "aws-connect-0.4.53-1-macos.app.zip"
        version = "0.4.53"
        source = "a" * 40
        main_sha = "b" * 40
        stable = {"tag_name": f"v{version}", "published_at": "2026-12-29T22:00:00Z", "assets": []}
        releases = []
        test_assets = {}
        stable_assets = {}
        versions = {name: "1.0" for name in self.versions.COMPONENTS}

        def prerelease(target, build, binary, sha=source, dependency_only=False):
            tag = f"v{version}-test.{build}-{target}"
            manifest = {
                "schema_version": 1,
                "build_tag": tag,
                "platforms": {target: versions},
                "baseline": {"tag": None, "platforms": {}},
            }
            assets = {
                binary: binary.encode("ascii"),
                "dep-versions.json": json.dumps(manifest).encode("utf-8"),
                "unrelated.rpm": b"not published by GitHub",
            }
            test_assets[tag] = assets
            releases.append(
                {
                    "tag_name": tag,
                    "published_at": f"2026-12-29T22:0{build}:00Z",
                    "prerelease": True,
                    "target_commitish": sha,
                    "body": self.promotion.DEPENDENCY_ONLY if dependency_only else "",
                    "assets": [{"name": name} for name in assets],
                }
            )
            return assets

        def gh(repository, verb, tag, *arguments):
            self.assertEqual(repository, "owner/repo")
            if verb == "download":
                dest = Path(arguments[arguments.index("--dir") + 1])
                patterns = [arguments[index + 1] for index, value in enumerate(arguments) if value == "--pattern"]
                for name in patterns:
                    (dest / name).write_bytes(test_assets[tag][name])
                return
            if verb == "delete":
                self.assertIn(tag, test_assets)
                releases[:] = [release for release in releases if release["tag_name"] != tag]
                return
            self.assertEqual(tag, stable["tag_name"])
            self.assertNotIn("--clobber", arguments)
            if verb == "create":
                self.assertNotIn(stable, releases)
                releases.append(stable)
            if verb in ("create", "upload"):
                for path in (Path(value) for value in arguments if value.endswith((".exe", ".zip", ".json"))):
                    self.assertNotIn(path.name, stable_assets)
                    stable_assets[path.name] = path.read_bytes()
                    stable["assets"].append(
                        {"name": path.name, "digest": "sha256:" + hashlib.sha256(stable_assets[path.name]).hexdigest()}
                    )
            if verb in ("create", "edit"):
                stable["body"] = Path(arguments[arguments.index("--notes-file") + 1]).read_text(encoding="utf-8")

        with (
            patch.object(self.promotion, "published_releases", side_effect=lambda repo: list(releases)),
            patch.object(self.promotion, "gh", side_effect=gh) as commands,
            patch.object(
                self.promotion.subprocess,
                "run",
                side_effect=lambda command, **_: Mock(returncode=int(command[3] != source)),
            ),
        ):
            expected_windows = prerelease("windows", 1, windows)
            prerelease("macos", 3, "aws-connect-0.4.53-3-macos.app.zip", sha="c" * 40)
            url, copr_source = self.promotion.promote("owner/repo", version, main_sha, "# Release")
            self.assertEqual(url, "https://github.com/owner/repo/releases/tag/v0.4.53")
            self.assertEqual(copr_source, source)
            self.assertEqual(
                stable_assets,
                {
                    windows: expected_windows[windows],
                    "dep-versions-windows.1.json": expected_windows["dep-versions.json"],
                },
            )
            expected_macos = prerelease("macos", 1, macos)
            expected_rebuild = prerelease("windows", 2, windows_new, dependency_only=True)
            self.promotion.promote("owner/repo", version, main_sha, "# Release")
            self.assertEqual(stable_assets[windows], expected_windows[windows])
            self.assertEqual(stable_assets[windows_new], expected_rebuild[windows_new])
            self.assertEqual(stable_assets[macos], expected_macos[macos])
            self.assertEqual(stable_assets["dep-versions-macos.1.json"], expected_macos["dep-versions.json"])
            self.assertEqual(sum(call.args[1] == "create" for call in commands.call_args_list), 1)

            prerelease("windows", 4, "aws-connect-0.4.53-4-windows11.exe", dependency_only=True)
            _, copr_source = self.promotion.promote("owner/repo", version, main_sha, "# Release")
            self.assertEqual(copr_source, "")

            mismatch = prerelease("windows", 1, windows)
            mismatch[windows] = b"different contents with the same name"
            before = dict(stable_assets)
            with self.assertRaisesRegex(ValueError, "Refusing to replace published asset"):
                self.promotion.promote("owner/repo", version, main_sha, "# Release")
            self.assertEqual(stable_assets, before)

    def test_promotion_does_not_publish_without_matching_build_metadata(self):
        version = "0.4.53"
        source = "a" * 40
        releases = [
            {
                "tag_name": f"v{version}-test.1-windows",
                "target_commitish": source,
                "prerelease": True,
                "published_at": "2026-12-29T22:00:00Z",
                "assets": [{"name": f"aws-connect-{version}-1-windows11.exe"}],
            }
        ]
        with (
            patch.object(self.promotion, "published_releases", return_value=releases),
            patch.object(self.promotion.subprocess, "run", return_value=Mock(returncode=0)),
            patch.object(self.promotion, "gh") as gh,
            self.assertRaisesRegex(ValueError, "dep-versions.json"),
        ):
            self.promotion.promote("owner/repo", version, source, "# Release")
        gh.assert_not_called()

    def test_release_workflows_require_captured_metadata(self):
        build = (ROOT / ".github/workflows/build-packages.yml").read_text(encoding="utf-8")
        publish = (ROOT / ".github/workflows/publish-desktop-test.yml").read_text(encoding="utf-8")
        promotion = (ROOT / ".github/workflows/promote-packages.yml").read_text(encoding="utf-8")
        weekly = (ROOT / ".github/workflows/weekly-dependency-build.yml").read_text(encoding="utf-8")
        for platform in ("windows", "macos"):
            job = re.search(rf"(?ms)^  build-{platform}:\n.*?(?=^  \S|\Z)", build).group()
            capture = f"capture --output component-versions-{platform}.json"
            self.assertIn(capture, job)
            self.assertLess(job.index(capture), job.index("pyinstaller --clean"))
            artifact = job.split(f"- name: Upload {'Windows' if platform == 'windows' else 'macOS'} artifact", 1)[1]
            self.assertIn(f"component-versions-{platform}.json", artifact)
            self.assertIn("if-no-files-found: error", artifact)
        self.assertEqual(build.count("ref: ${{ needs.prepare.outputs.source_sha }}"), 3)
        self.assertIn("ref: ${{ inputs.source-sha }}", publish)
        self.assertIn('--baseline-tag "$BASELINE_TAG"', build)
        self.assertIn("name: release-baseline", build)
        release = publish.split("- name: Publish desktop test release", 1)[1]
        self.assertIn("release_versions.py assemble", release)
        self.assertIn("release_versions.py render", release)
        self.assertIn('"$binary" dep-versions.json', release)
        self.assertNotIn("VERSION_REPORT", build)
        self.assertIn("baseline_tag: ${{ needs.check-dependencies.outputs.baseline_tag }}", weekly)
        self.assertIn("ref: ${{ needs.check-dependencies.outputs.source_sha }}", weekly)
        self.assertNotIn("save-dep-versions:", weekly)
        self.assertNotIn("gh release upload", weekly)
        self.assertIn('python3 .github/scripts/promote_desktop.py --version "$VERSION"', promotion)
        self.assertIn(
            "include .github/scripts/release_versions.py",
            (ROOT / "MANIFEST.in").read_text(encoding="utf-8"),
        )

    def test_workflow_checks_use_utf8_with_cp1252_default(self):
        original_read_text = Path.read_text

        def read_text(path, *args, **kwargs):
            kwargs.setdefault("encoding", "cp1252")
            return original_read_text(path, *args, **kwargs)

        with patch.object(Path, "read_text", read_text):
            self.test_manual_package_builds_accept_selected_or_override_ref()
            self.test_branch_build_job_routing_preserves_release_gates()
            self.test_branch_builds_skip_release_metadata_and_keep_downloadable_artifacts()
            self.test_packages_require_python312()
            self.test_pr_installs_qt_shared_libraries_before_tests()
            self.test_copr_builds_fedora_packages_from_pinned_source()
            self.test_local_build_helper_matches_supported_fedora_targets()
            self.test_linux_ci_covers_python312_and315()
            self.test_required_validate_check_aggregates_matrix_results()
            self.test_bundled_docs_trigger_builds_and_validation_but_other_docs_keep_skips()
            self.test_frozen_builds_use_python315_and_matching_reports()
            self.test_release_workflows_require_captured_metadata()
            self.test_promotion_release_selection_separates_gh_slurp_from_jq()

    def test_pypi_lookup_rejects_unknown_package_and_uses_validated_host(self):
        with self.assertRaises(ValueError):
            self.dependencies.get_pypi_version("file:///secret")
        response = Mock()
        response.__enter__ = Mock(return_value=Mock(read=Mock(return_value=b'{"info": {"version": "1.0"}}')))
        response.__exit__ = Mock(return_value=False)
        with patch.object(self.dependencies.urllib.request, "urlopen", return_value=response) as request:
            self.assertEqual(self.dependencies.get_pypi_version("boto3"), "1.0")
        self.assertEqual(request.call_args.args[0].full_url, "https://pypi.org/pypi/boto3/json")

    def test_dependency_snapshot_tracks_previous_versions_and_python(self):
        cache = self.root / "versions.json"
        output = self.root / "output"
        versions = {**{name: "1.0" for name in self.dependencies.DEPS}, "Python": "3.14.0"}
        for previous in (None, {"tag": "v0.4.0", "platforms": {"windows": versions, "macos": versions}}):
            with self.subTest(previous=previous):
                if previous is not None:
                    cache.write_text(json.dumps(previous), encoding="utf-8")
                output.write_text("", encoding="utf-8")
                with (
                    patch.object(self.dependencies, "CACHE_FILE", str(cache)),
                    patch.object(self.dependencies, "get_pypi_version", return_value="1.0"),
                    patch.object(self.dependencies.platform, "python_version", return_value="3.14.0"),
                    patch.dict(self.dependencies.os.environ, {"GITHUB_OUTPUT": str(output)}),
                    patch("builtins.print"),
                ):
                    self.assertEqual(self.dependencies.main(), 0)
                report = output.read_text(encoding="utf-8")
                self.assertIn(f"deps_changed={'true' if previous is None else 'false'}", report)
                self.assertIn("| Python |", report)
                if previous is None:
                    self.assertFalse(cache.exists())
                else:
                    self.assertEqual(json.loads(cache.read_text(encoding="utf-8")), previous)
                    self.assertIn("Baseline release: `v0.4.0`", report)

    def test_dependency_baseline_does_not_skip_newer_release_without_metadata(self):
        cache = self.root / "baseline.json"
        output = self.root / "output"
        releases = [
            [
                {
                    "tag_name": "v0.3.44",
                    "published_at": "2026-10-12T17:11:10Z",
                    "assets": [{"name": "dep-versions.json"}],
                },
                {"tag_name": "v0.4.0", "published_at": "2026-10-13T16:43:56Z", "assets": []},
                {"tag_name": "v0.5.0", "published_at": "2026-10-20T00:00:00Z", "draft": True},
            ]
        ]
        with (
            patch.object(self.dependencies, "CACHE_FILE", str(cache)),
            patch.dict(self.dependencies.os.environ, {"GITHUB_REPOSITORY": "owner/repo", "GITHUB_OUTPUT": str(output)}),
            patch.object(
                self.dependencies.subprocess, "run", return_value=Mock(stdout=json.dumps(releases))
            ) as command,
        ):
            with self.assertLogs(level="WARNING"):
                self.dependencies.restore_baseline()
        self.assertEqual(json.loads(cache.read_text(encoding="utf-8")), {"tag": "v0.4.0", "platforms": {}})
        self.assertEqual(command.call_count, 1)
        self.assertIn("--paginate", command.call_args.args[0])
        self.assertIn("baseline_tag=v0.4.0", output.read_text(encoding="utf-8"))

    def test_dependency_baseline_restores_exact_release_and_platforms(self):
        cache = self.root / "baseline.json"
        output = self.root / "output"
        versions = {name: "1.0" for name in self.versions.COMPONENTS}
        manifest = {
            "schema_version": 1,
            "build_tag": "v0.4.0-test.2",
            "platforms": {"windows": versions, "macos": {**versions, "botocore": "2.0"}},
            "baseline": {"tag": "v0.4.0", "platforms": {}},
        }
        release = {"tag_name": "v0.4.0-test.2", "assets": [{"name": "dep-versions.json"}]}
        with (
            patch.object(self.dependencies, "CACHE_FILE", str(cache)),
            patch.dict(self.dependencies.os.environ, {"GITHUB_REPOSITORY": "owner/repo", "GITHUB_OUTPUT": str(output)}),
            patch.object(
                self.dependencies.subprocess,
                "run",
                side_effect=[
                    Mock(stdout=json.dumps(release)),
                    Mock(stdout=json.dumps(manifest)),
                ],
            ) as command,
        ):
            self.dependencies.restore_baseline("v0.4.0-test.2")
        baseline = json.loads(cache.read_text(encoding="utf-8"))
        self.assertEqual(baseline, {"tag": "v0.4.0-test.2", "platforms": manifest["platforms"]})
        self.assertEqual(command.call_args.args[0][3], "v0.4.0-test.2")
        with (
            patch.object(self.dependencies, "CACHE_FILE", str(cache)),
            patch.object(self.dependencies, "get_pypi_version", return_value="1.0"),
            patch.object(self.dependencies.platform, "python_version", return_value="1.0"),
            patch.dict(self.dependencies.os.environ, {"GITHUB_OUTPUT": str(output)}),
            patch("builtins.print"),
        ):
            self.assertEqual(self.dependencies.main(), 0)
        self.assertIn("deps_changed=true", output.read_text(encoding="utf-8"))
        self.assertIn("| botocore | 1.0 | 2.0 | 1.0 | Yes |", output.read_text(encoding="utf-8"))
        self.assertEqual(json.loads(cache.read_text(encoding="utf-8")), baseline)

    def test_dependency_baseline_restores_independently_published_builds(self):
        windows_tag = "v0.4.53-test.11-windows"
        macos_tag = "v0.4.53"
        windows_release = {
            "tag_name": windows_tag,
            "published_at": "2026-12-29T22:10:00Z",
            "assets": [{"name": "dep-versions.json"}],
        }
        macos_release = {
            "tag_name": macos_tag,
            "published_at": "2026-12-29T22:00:00Z",
            "assets": [{"name": "dep-versions-macos.10.json"}, {"name": "dep-versions-macos.2.json"}],
        }
        windows = {name: "1.0" for name in self.versions.COMPONENTS}
        macos = {name: "2.0" for name in self.versions.COMPONENTS}

        def gh(command, **_):
            if command[:2] == ["gh", "api"]:
                return Mock(stdout=json.dumps([[macos_release, windows_release]]))
            name = command[command.index("--pattern") + 1]
            if command[3] == windows_tag:
                self.assertEqual(name, "dep-versions.json")
                tag, platforms = windows_tag, {"windows": windows}
            else:
                self.assertEqual(command[3], macos_tag)
                self.assertEqual(name, "dep-versions-macos.10.json")
                tag, platforms = f"{macos_tag}-test.10-macos", {"macos": macos}
            return Mock(
                stdout=json.dumps(
                    {
                        "schema_version": 1,
                        "build_tag": tag,
                        "platforms": platforms,
                        "baseline": {"tag": None, "platforms": {}},
                    }
                )
            )

        cache = self.root / "baseline.json"
        with (
            patch.object(self.dependencies, "CACHE_FILE", str(cache)),
            patch.dict(
                self.dependencies.os.environ,
                {"GITHUB_REPOSITORY": "owner/repo", "GITHUB_OUTPUT": str(self.root / "out")},
            ),
            patch.object(self.dependencies.subprocess, "run", side_effect=gh),
        ):
            self.dependencies.restore_baseline()
        self.assertEqual(
            json.loads(cache.read_text(encoding="utf-8")),
            {
                "tag": windows_tag,
                "platforms": {"windows": windows, "macos": macos},
                "platform_tags": {"macos": macos_tag},
            },
        )

    def test_dependency_baseline_invalid_metadata_and_github_failure(self):
        cache = self.root / "baseline.json"
        output = self.root / "output"
        release = {"tag_name": "v0.4.0", "assets": [{"name": "dep-versions.json"}]}
        with (
            patch.object(self.dependencies, "CACHE_FILE", str(cache)),
            patch.dict(self.dependencies.os.environ, {"GITHUB_REPOSITORY": "owner/repo", "GITHUB_OUTPUT": str(output)}),
        ):
            legacy_versions = {name: "1.0" for name in self.versions.COMPONENTS if name != "awscrt"}
            legacy_manifest = {
                "schema_version": 1,
                "build_tag": "v0.4.0",
                "platforms": {"windows": legacy_versions, "macos": legacy_versions},
                "baseline": {"tag": None, "platforms": {}},
            }
            for contents in ("{bad", json.dumps({"Python": "3.14.8"}), json.dumps(legacy_manifest)):
                with (
                    self.subTest(contents=contents),
                    patch.object(
                        self.dependencies.subprocess,
                        "run",
                        side_effect=[
                            Mock(stdout=json.dumps(release)),
                            Mock(stdout=contents),
                        ],
                    ),
                    self.assertLogs(level="WARNING"),
                ):
                    self.dependencies.restore_baseline("v0.4.0")
                self.assertEqual(json.loads(cache.read_text(encoding="utf-8")), {"tag": "v0.4.0", "platforms": {}})
            before = cache.read_text(encoding="utf-8")
            with patch.object(self.dependencies.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "gh")):
                with self.assertRaises(subprocess.CalledProcessError):
                    self.dependencies.restore_baseline()
            self.assertEqual(cache.read_text(encoding="utf-8"), before)

    def test_dependency_baseline_first_release_is_explicit(self):
        cache = self.root / "baseline.json"
        output = self.root / "output"
        with (
            patch.object(self.dependencies, "CACHE_FILE", str(cache)),
            patch.dict(self.dependencies.os.environ, {"GITHUB_REPOSITORY": "owner/repo", "GITHUB_OUTPUT": str(output)}),
            patch.object(self.dependencies.subprocess, "run", return_value=Mock(stdout="[[]]")) as command,
        ):
            self.dependencies.restore_baseline()
            self.assertEqual(command.call_count, 1)
            self.assertEqual(json.loads(cache.read_text(encoding="utf-8")), {"tag": None, "platforms": {}})
            command.reset_mock()
            self.dependencies.restore_baseline("none")
            command.assert_not_called()

    def test_captured_versions_come_from_installed_distributions(self):
        destination = self.root / "components" / "windows.json"
        with (
            patch.object(
                self.versions.importlib.metadata,
                "version",
                side_effect=lambda name: {
                    "PyQt6": "6.10.0",
                    "PyQt6-Qt6": "6.10.1",
                    "boto3": "1.40.0",
                    "botocore": "1.40.1",
                    "awscrt": "0.28.4",
                }[name],
            ),
            patch.object(self.versions.platform, "python_version", return_value="3.15.0"),
        ):
            self.versions.capture_versions(destination)
        self.assertEqual(
            json.loads(destination.read_text(encoding="utf-8")),
            {
                "PyQt6": "6.10.0",
                "PyQt6-Qt6": "6.10.1",
                "boto3": "1.40.0",
                "botocore": "1.40.1",
                "awscrt": "0.28.4",
                "Python": "3.15.0",
            },
        )

    def test_release_manifest_preserves_platforms_and_named_baseline(self):
        windows = {name: "1.0" for name in self.versions.COMPONENTS}
        macos = {name: "2.0" for name in self.versions.COMPONENTS}
        previous = {name: "0.9" for name in self.versions.COMPONENTS}
        baseline = {"tag": "v0.4.0", "platforms": {"windows": previous, "macos": previous}}
        for name, data in (("windows", windows), ("macos", macos), ("baseline", baseline)):
            (self.root / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")
        manifest = self.versions.build_manifest(
            self.root / "windows.json",
            self.root / "macos.json",
            self.root / "baseline.json",
            "v0.4.1-test.1",
        )
        report = self.versions.render_report(manifest, "v0.4.1-test.1")
        self.assertEqual(manifest["platforms"], {"windows": windows, "macos": macos})
        self.assertEqual(manifest["baseline"], baseline)
        self.assertIn("Previous release: `v0.4.0`", report)
        self.assertIn("| Python | 0.9 | 1.0 | 0.9 | 2.0 |", report)
        self.assertIn("| awscrt | 0.9 | 1.0 | 0.9 | 2.0 |", report)
        self.assertIn("Linux packages use distribution-provided libraries", report)

    def test_release_manifest_missing_metadata_fails_closed(self):
        versions = {name: "1.0" for name in self.versions.COMPONENTS}
        manifest = {
            "schema_version": 1,
            "build_tag": "v0.4.1-test.1",
            "platforms": {"windows": versions, "macos": versions},
            "baseline": {"tag": "v0.4.0", "platforms": {}},
        }
        report = self.versions.render_report(manifest)
        self.assertIn("Previous release: `v0.4.0`", report)
        self.assertIn("| Python | N/A | 1.0 | N/A | 1.0 |", report)
        for broken in ({}, {**manifest, "schema_version": 2}, {**manifest, "platforms": {"windows": versions}}):
            with self.subTest(manifest=broken), self.assertRaises(ValueError):
                self.versions.render_report(broken)
        legacy = {name: version for name, version in versions.items() if name != "awscrt"}
        with self.assertRaises(ValueError):
            self.versions.render_report({**manifest, "platforms": {"windows": legacy, "macos": versions}})
        with self.assertRaises(ValueError):
            self.versions.render_report(manifest, "v0.4.1-test.2")
        (self.root / "windows.json").write_text(json.dumps(versions), encoding="utf-8")
        with self.assertLogs(level="WARNING"), self.assertRaises(ValueError):
            self.versions.build_manifest(
                self.root / "windows.json",
                self.root / "missing.json",
                self.root / "missing-baseline.json",
                "v0.4.1-test.1",
            )

    def test_release_manifest_invalid_external_json_is_logged(self):
        for contents in ("{broken", b"\xff"):
            with self.subTest(contents=contents), self.assertLogs(level="WARNING") as logs:
                self.assertEqual(self.versions.read_json(contents, "release metadata"), {})
            self.assertIn("release metadata", logs.output[0])

    def test_release_manifest_cli_preserves_metadata_through_promotion(self):
        directory = self.root / "release assets"
        directory.mkdir()
        versions = {name: "1.0" for name in self.versions.COMPONENTS}
        windows = {**versions, "Python": "3.15.0"}
        macos = {**versions, "Python": "3.15.1", "botocore": "2.0"}
        baseline = {"tag": "v0.4.0", "platforms": {"windows": versions, "macos": versions}}
        for name, data in (("windows", windows), ("macos", macos), ("baseline", baseline)):
            (directory / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")
        command = [sys.executable, str(ROOT / ".github/scripts/release_versions.py")]
        manifest = directory / "dep-versions.json"
        subprocess.run(
            command
            + [
                "assemble",
                "--windows",
                str(directory / "windows.json"),
                "--macos",
                str(directory / "macos.json"),
                "--baseline",
                str(directory / "baseline.json"),
                "--tag",
                "v0.4.0-test.3",
                "--output",
                str(manifest),
            ],
            check=True,
            capture_output=True,
            encoding="utf-8",
        )
        original = manifest.read_bytes()
        tables = []
        for release in ("test", "stable"):
            notes = directory / f"{release}.md"
            notes.write_text(f"# {release}\n", encoding="utf-8")
            subprocess.run(
                command
                + [
                    "render",
                    "--manifest",
                    str(manifest),
                    "--tag",
                    "v0.4.0-test.3",
                    "--notes",
                    str(notes),
                ],
                check=True,
                capture_output=True,
                encoding="utf-8",
            )
            tables.append(notes.read_text(encoding="utf-8").split("## Component Versions", 1)[1])
            self.assertEqual(manifest.read_bytes(), original)
        self.assertEqual(tables[0], tables[1])
        self.assertIn("Previous release: `v0.4.0`", tables[0])
        self.assertIn("| Python | 1.0 | 3.15.0 | 1.0 | 3.15.1 |", tables[0])
        self.assertIn("| botocore | 1.0 | 1.0 | 1.0 | 2.0 |", tables[0])
        self.assertIn("| awscrt | 1.0 | 1.0 | 1.0 | 1.0 |", tables[0])
        notes = directory / "stable.md"
        before = notes.read_bytes()
        result = subprocess.run(
            command
            + [
                "render",
                "--manifest",
                str(manifest),
                "--tag",
                "v0.4.0-test.4",
                "--notes",
                str(notes),
            ],
            capture_output=True,
            encoding="utf-8",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not belong to v0.4.0-test.4", result.stderr)
        self.assertEqual(notes.read_bytes(), before)

    def test_release_manifest_cli_rejects_incomplete_build_artifacts(self):
        command = [sys.executable, str(ROOT / ".github/scripts/release_versions.py")]
        versions = {name: "1.0" for name in self.versions.COMPONENTS}
        (self.root / "windows.json").write_text(json.dumps(versions), encoding="utf-8")
        (self.root / "baseline.json").write_text(json.dumps({"tag": None, "platforms": {}}), encoding="utf-8")
        output = self.root / "dep-versions.json"
        result = subprocess.run(
            command
            + [
                "assemble",
                "--windows",
                str(self.root / "windows.json"),
                "--macos",
                str(self.root / "missing.json"),
                "--baseline",
                str(self.root / "baseline.json"),
                "--tag",
                "v0.4.0-test.3",
                "--output",
                str(output),
            ],
            capture_output=True,
            encoding="utf-8",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing.json", result.stderr)
        self.assertFalse(output.exists())

    def test_dependency_check_preserves_published_snapshot(self):
        cache = self.root / "versions.json"
        output = self.root / "output"
        previous = {**{name: "1.0" for name in self.dependencies.DEPS}, "Python": "3.14.0"}
        cache.write_text(json.dumps(previous), encoding="utf-8")
        with (
            patch.object(self.dependencies, "CACHE_FILE", str(cache)),
            patch.object(self.dependencies, "get_pypi_version", return_value="2.0"),
            patch.object(self.dependencies.platform, "python_version", return_value="3.15.0"),
            patch.dict(self.dependencies.os.environ, {"GITHUB_OUTPUT": str(output)}),
            patch("builtins.print"),
        ):
            self.assertEqual(self.dependencies.main(), 0)
        self.assertEqual(json.loads(cache.read_text(encoding="utf-8")), previous)
        self.assertIn("deps_changed=true", output.read_text(encoding="utf-8"))

    def test_crt_only_dependency_change_triggers_rebuild(self):
        versions = {name: "1.0" for name in self.versions.COMPONENTS}
        baseline = {
            "tag": "v0.4.0",
            "platforms": {
                "windows": {**versions, "awscrt": "0.9"},
                "macos": versions,
            },
        }
        cache, output = self.root / "baseline.json", self.root / "output"
        cache.write_text(json.dumps(baseline), encoding="utf-8")
        with (
            patch.object(self.dependencies, "CACHE_FILE", str(cache)),
            patch.object(self.dependencies, "get_pypi_version", return_value="1.0"),
            patch.object(self.dependencies.platform, "python_version", return_value="1.0"),
            patch.dict(self.dependencies.os.environ, {"GITHUB_OUTPUT": str(output)}),
            patch("builtins.print"),
        ):
            self.assertEqual(self.dependencies.main(), 0)
        report = output.read_text(encoding="utf-8")
        self.assertIn("deps_changed=true", report)
        self.assertIn("| awscrt | 0.9 | 1.0 | 1.0 | Yes |", report)
        self.assertEqual(json.loads(cache.read_text(encoding="utf-8")), baseline)

    def test_dependency_network_error_fails_instead_of_updating_snapshot(self):
        with (
            patch.object(self.dependencies, "CACHE_FILE", str(self.root / "missing")),
            patch.object(self.dependencies, "get_pypi_version", side_effect=OSError("offline")),
            patch("builtins.print"),
            self.assertRaises(SystemExit) as error,
        ):
            self.dependencies.main()
        self.assertEqual(error.exception.code, 1)
