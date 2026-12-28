import base64
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from aws_connect import constants, settings_store, sftp_over_ssm, ssh_over_ssm, terminal_commands, terminals
from qt_test_helpers import AppHarness


class TerminalTests(unittest.TestCase):
    def test_legacy_and_custom_configs_inherit_titles_without_mutation(self):
        config = {"name": "konsole", "path": "/custom", "exec_flag": "--exec"}
        normalized = terminals._normalize_terminal_configs([config])[0]
        self.assertEqual(normalized["title_args"], "-p LocalTabTitleFormat={title}")
        self.assertEqual(normalized["path"], "/custom")
        self.assertNotIn("title_args", config)
        self.assertEqual(terminals._normalize_terminal_configs(["konsole"])[0]["exec_flag"], "-e")
        self.assertEqual(terminals._normalize_terminal_configs([]), [])

    def test_resolution_uses_first_available_and_skips_missing_custom_path(self):
        configs = [{"name": "missing", "path": "/missing"}, {"name": "konsole"}]
        with (
            patch.object(terminals.os.path, "isfile", return_value=False),
            patch.object(terminals.shutil, "which", return_value="/bin/konsole"),
            patch.object(terminals.sys, "platform", "linux"),
        ):
            self.assertEqual(terminals._resolve_terminal_emulator(configs)[:2], ("konsole", "/bin/konsole"))

    def test_custom_terminal_path_bypasses_lookup(self):
        with (
            patch.object(terminals.os.path, "isfile", return_value=True),
            patch.object(terminals.shutil, "which") as lookup,
        ):
            result = terminals._resolve_terminal_emulator([{"name": "custom", "path": "/custom"}])
        self.assertEqual(result[:2], ("custom", "/custom"))
        lookup.assert_not_called()

    def test_foot_requires_linux_wayland_and_tilix_requires_linux(self):
        for terminal, platform, wayland, expected in (
            ("foot", "linux", "wayland-test", "foot"),
            ("foot", "linux", "", "fallback"),
            ("foot", "darwin", "wayland-test", "fallback"),
            ("foot", "win32", "wayland-test", "fallback"),
            ("tilix", "linux", "", "tilix"),
            ("tilix", "darwin", "", "fallback"),
            ("tilix", "win32", "", "fallback"),
        ):
            with (
                self.subTest(terminal=terminal, platform=platform, wayland=wayland),
                patch.object(terminals.sys, "platform", platform),
                patch.dict(
                    terminals.os.environ, {"WAYLAND_DISPLAY": wayland, "WAYLAND_SOCKET": "", "XDG_SESSION_TYPE": "x11"}
                ),
                patch.object(terminals.shutil, "which", side_effect=lambda name: f"/bin/{name}"),
            ):
                result = terminals._resolve_terminal_emulator([terminal, "fallback"])
                self.assertEqual(result[:2], (expected, f"/bin/{expected}"))

    def test_more_terminals_honor_platform_and_wayland_constraints(self):
        for terminal in ("monstar", "ptyxis", "qterminal"):
            for platform in ("linux", "darwin", "win32"):
                for wayland in ("", "wayland-test"):
                    available = platform == "linux" and (terminal != "monstar" or bool(wayland))
                    expected = terminal if available else "fallback"
                    with (
                        self.subTest(terminal=terminal, platform=platform, wayland=wayland),
                        patch.object(terminals.sys, "platform", platform),
                        patch.dict(
                            terminals.os.environ,
                            {"WAYLAND_DISPLAY": wayland, "WAYLAND_SOCKET": "", "XDG_SESSION_TYPE": "x11"},
                        ),
                        patch.object(terminals.shutil, "which", side_effect=lambda name: f"/bin/{name}"),
                    ):
                        self.assertEqual(
                            terminals._resolve_terminal_emulator([terminal, "fallback"])[:2],
                            (expected, f"/bin/{expected}"),
                        )

    def test_wezterm_windows_selects_gui_executable_instead_of_console_cli(self):
        executables = {
            "wezterm": str(Path("/programs") / "WezTerm" / "wezterm.exe"),
            "wezterm-gui.exe": str(Path("/programs") / "WezTerm" / "wezterm-gui.exe"),
        }
        with (
            patch.object(terminals.sys, "platform", "win32"),
            patch.object(terminals.shutil, "which", side_effect=executables.get),
        ):
            result = terminals._resolve_terminal_emulator(["wezterm"])
        self.assertEqual(result[:2], ("wezterm", executables["wezterm-gui.exe"]))

    def test_added_windows_installs_are_found_without_path(self):
        program_files = Path("/programs")
        local_app_data = Path("/local")
        for terminal, executable in (
            ("wezterm", program_files / "WezTerm" / "wezterm-gui.exe"),
            ("alacritty", program_files / "Alacritty" / "alacritty.exe"),
            ("tabby", local_app_data / "Programs" / "Tabby" / "Tabby.exe"),
        ):
            with (
                self.subTest(terminal=terminal),
                patch.object(terminals.sys, "platform", "win32"),
                patch.dict(
                    terminals.os.environ, {"ProgramFiles": str(program_files), "LOCALAPPDATA": str(local_app_data)}
                ),
                patch.object(terminals.shutil, "which", return_value=None),
                patch.object(Path, "is_file", autospec=True, side_effect=lambda candidate: candidate == executable),
            ):
                self.assertEqual(terminals._resolve_terminal_emulator([terminal])[:2], (terminal, str(executable)))

    def test_kitty_linux_discovers_official_home_install(self):
        home = Path("/home/test")
        executable = home / ".local" / "kitty.app" / "bin" / "kitty"
        with (
            patch.object(terminals.sys, "platform", "linux"),
            patch.object(terminals.shutil, "which", return_value=None),
            patch.object(Path, "home", return_value=home),
            patch.object(Path, "is_file", autospec=True, side_effect=lambda candidate: candidate == executable),
        ):
            result = terminals._resolve_terminal_emulator(["kitty"])
        self.assertEqual(result[:2], ("kitty", str(executable)))

    def test_kitty_native_install_lookups_stay_platform_specific(self):
        home = Path("/home/test")
        for platform, expected in (
            ("linux", [home / ".local" / "kitty.app" / "bin" / "kitty"]),
            (
                "darwin",
                [
                    Path("/Applications") / "kitty.app" / "Contents" / "MacOS" / "kitty",
                    home / "Applications" / "kitty.app" / "Contents" / "MacOS" / "kitty",
                ],
            ),
            ("win32", []),
        ):
            with (
                self.subTest(platform=platform),
                patch.object(terminals.sys, "platform", platform),
                patch.object(terminals.shutil, "which", return_value=None),
                patch.object(Path, "home", return_value=home),
                patch.object(Path, "is_file", autospec=True, return_value=False) as lookup,
            ):
                self.assertEqual(terminals._resolve_terminal_emulator(["kitty"]), (None, None, None))
                self.assertEqual([entry.args[0] for entry in lookup.call_args_list], expected)

    def test_kitty_launches_positional_commands_on_linux_and_macos(self):
        command = '"/opt/AWS CLI/aws" ssm start-session --target "instance; $HOME"'
        title = 'server name; "quoted" $HOME'
        wrapped_command = f"{command}; status=$?; if [ $status -eq 0 ]; then exit $status; else exec bash; fi"
        for platform in ("linux", "darwin"):
            with (
                self.subTest(platform=platform),
                patch.object(terminals.sys, "platform", platform),
                patch.object(terminals.shutil, "which", return_value="/kitty executable"),
                patch.object(terminals.subprocess, "Popen") as launch,
            ):
                result = terminals.open_command_in_terminal(command, ["kitty"], keep_open=False, terminal_title=title)
                launch.assert_called_once_with(["/kitty executable", f"--title={title}", "bash", "-c", wrapped_command])
                self.assertIs(result, launch.return_value)

    def test_kitty_preserves_custom_arguments_and_keep_open_modes(self):
        command = "aws ecs execute-command --command \"/bin/sh -c 'exec /bin/bash --login'\""
        title = 'container name; "quoted" $HOME'
        error_suffix = "; status=$?; if [ $status -eq 0 ]; then exit $status; else exec bash; fi"
        for platform in ("linux", "darwin"):
            for keep_open, on_error, flag, template, title_args, suffix in (
                (True, True, "", "--title={title}", [f"--title={title}"], "; exec bash"),
                (False, False, "", "", [], ""),
                (False, True, "--", "--title", ["--title", title], error_suffix),
                (False, False, "-e", "-T {title}", ["-T", title], ""),
            ):
                config = {"name": "kitty", "path": "", "exec_flag": flag, "title_args": template}
                original = dict(config)
                with (
                    self.subTest(platform=platform, config=config, keep_open=keep_open, on_error=on_error),
                    patch.object(terminals.sys, "platform", platform),
                    patch.object(terminals.shutil, "which", return_value="/kitty executable"),
                    patch.object(terminals.subprocess, "Popen") as launch,
                ):
                    result = terminals.open_command_in_terminal(
                        command, [config], keep_open=keep_open, keep_open_on_error=on_error, terminal_title=title
                    )
                    exec_args = [flag] if flag else []
                    launch.assert_called_once_with(
                        ["/kitty executable", *title_args, *exec_args, "bash", "-c", command + suffix]
                    )
                    self.assertIs(result, launch.return_value)
                    self.assertEqual(config, original)

    def test_macos_resolves_application_bundles_without_path(self):
        home = Path("/Users/test")
        for terminal, application, executable in (
            ("ghostty", "Ghostty.app", "ghostty"),
            ("iTerm2", "iTerm.app", "iTerm2"),
            ("iTerm", "iTerm.app", "iTerm2"),
            ("kitty", "kitty.app", "kitty"),
            ("wezterm", "WezTerm.app", "wezterm-gui"),
            ("alacritty", "Alacritty.app", "alacritty"),
            ("tabby", "Tabby.app", "Tabby"),
            ("contour", "contour.app", "contour"),
        ):
            for applications in (Path("/Applications"), home / "Applications"):
                bundle_path = applications / application / "Contents" / "MacOS" / executable
                for configs in ([terminal], [{"name": terminal, "path": "", "exec_flag": "--custom"}]):
                    with (
                        self.subTest(terminal=terminal, bundle=bundle_path, configs=configs),
                        patch.object(terminals.sys, "platform", "darwin"),
                        patch.object(terminals.shutil, "which", return_value=None),
                        patch.object(Path, "home", return_value=home),
                        patch.object(
                            Path, "is_file", autospec=True, side_effect=lambda candidate: candidate == bundle_path
                        ),
                    ):
                        result = terminals._resolve_terminal_emulator(configs)
                        self.assertEqual(result[:2], (terminal, str(bundle_path)))
                        if isinstance(configs[0], dict):
                            self.assertEqual(result[2]["exec_flag"], "--custom")
                            self.assertEqual(configs[0]["path"], "")

    def test_custom_paths_and_path_lookup_precede_native_installs(self):
        for platform, terminal in (
            ("darwin", "ghostty"),
            ("darwin", "kitty"),
            ("linux", "ghostty"),
            ("linux", "kitty"),
        ):
            path_executable = str(Path("/opt") / "bin" / terminal)
            for custom_path in ("", str(Path("/custom") / terminal)):
                config = {"name": terminal, "path": custom_path, "exec_flag": "--custom", "title_args": ""}
                with (
                    self.subTest(platform=platform, config=config),
                    patch.object(terminals.sys, "platform", platform),
                    patch.object(terminals.os.path, "isfile", return_value=True),
                    patch.object(terminals.shutil, "which", return_value=path_executable) as lookup,
                    patch.object(Path, "is_file") as install_lookup,
                ):
                    result = terminals._resolve_terminal_emulator([config])
                    self.assertEqual(result[:2], (terminal, custom_path or path_executable))
                    self.assertEqual(result[2], config)
                    install_lookup.assert_not_called()
                    if custom_path:
                        lookup.assert_not_called()
                    else:
                        lookup.assert_called_once_with(terminal)

    def test_macos_bundle_resolution_preserves_priority_and_skips_missing_apps(self):
        home = Path("/Users/test")
        iterm = Path("/Applications") / "iTerm.app" / "Contents" / "MacOS" / "iTerm2"
        local_iterm = home / "Applications" / "iTerm.app" / "Contents" / "MacOS" / "iTerm2"
        ghostty = Path("/Applications") / "Ghostty.app" / "Contents" / "MacOS" / "ghostty"
        kitty = Path("/Applications") / "kitty.app" / "Contents" / "MacOS" / "kitty"
        local_kitty = home / "Applications" / "kitty.app" / "Contents" / "MacOS" / "kitty"
        osascript = str(Path("/usr") / "bin" / "osascript")
        for priority, available, expected in (
            (["iTerm2", "ghostty", "osascript"], {iterm, local_iterm, ghostty}, ("iTerm2", str(iterm))),
            (["ghostty", "iTerm2", "osascript"], {iterm}, ("iTerm2", str(iterm))),
            (["ghostty", "iTerm2", "osascript"], set(), ("osascript", osascript)),
            (["kitty", "ghostty", "osascript"], {kitty, local_kitty, ghostty}, ("kitty", str(kitty))),
            (["kitty", "ghostty", "osascript"], {local_kitty, ghostty}, ("kitty", str(local_kitty))),
            (["kitty", "ghostty", "osascript"], {ghostty}, ("ghostty", str(ghostty))),
            (["ghostty", "kitty", "osascript"], {ghostty, kitty}, ("ghostty", str(ghostty))),
            (["kitty", "osascript"], set(), ("osascript", osascript)),
        ):
            with (
                self.subTest(priority=priority, available=available),
                patch.object(terminals.sys, "platform", "darwin"),
                patch.object(
                    terminals.shutil, "which", side_effect=lambda name: osascript if name == "osascript" else None
                ),
                patch.object(Path, "home", return_value=home),
                patch.object(Path, "is_file", autospec=True, side_effect=lambda candidate: candidate in available),
            ):
                self.assertEqual(terminals._resolve_terminal_emulator(priority)[:2], expected)

    def test_missing_custom_path_is_not_replaced_by_native_install(self):
        for platform, terminal, fallback in (
            ("darwin", "ghostty", "osascript"),
            ("darwin", "kitty", "osascript"),
            ("linux", "ghostty", "x-terminal-emulator"),
            ("linux", "kitty", "x-terminal-emulator"),
        ):
            configs = [{"name": terminal, "path": "/missing"}, {"name": fallback}]
            with (
                self.subTest(platform=platform, terminal=terminal),
                patch.object(terminals.sys, "platform", platform),
                patch.object(terminals.os.path, "isfile", return_value=False),
                patch.object(terminals.shutil, "which", return_value=fallback) as lookup,
                patch.object(Path, "is_file") as install_lookup,
            ):
                self.assertEqual(terminals._resolve_terminal_emulator(configs)[:2], (fallback, fallback))
                lookup.assert_called_once_with(fallback)
                install_lookup.assert_not_called()

    def test_application_bundle_lookup_is_macos_only(self):
        for platform in ("linux", "win32"):
            with (
                self.subTest(platform=platform),
                patch.object(terminals.sys, "platform", platform),
                patch.object(terminals.shutil, "which", return_value=None),
                patch.object(Path, "is_file") as bundle_lookup,
            ):
                self.assertEqual(terminals._resolve_terminal_emulator(["ghostty", "iTerm2"]), (None, None, None))
                bundle_lookup.assert_not_called()

    def test_title_templates_keep_sensitive_names_in_one_argument(self):
        title = 'server name; "quoted" $HOME'
        self.assertEqual(
            terminals._linux_terminal_title_args({"title_args": "-p LocalTabTitleFormat={title}"}, title),
            ["-p", f"LocalTabTitleFormat={title}"],
        )
        self.assertEqual(terminals._linux_terminal_title_args({"title_args": "-T"}, title), ["-T", title])
        for template in ("", '"unclosed'):
            self.assertEqual(terminals._linux_terminal_title_args({"title_args": template}, title), [])
        self.assertEqual(terminals._linux_terminal_title_args({"title_args": "-T"}, None), [])

    def test_ec2_command_keeps_profile_shell_syntax_literal(self):
        app = AppHarness()
        app._aws_cli_command_prefix = Mock(return_value="aws")
        profile = "profile; printf INJECTED"
        command = app._build_ec2_connect_command("i-123", profile, "us-east-1")
        arguments = shlex.split(command) if isinstance(command, str) else command
        self.assertEqual(
            arguments,
            [
                "aws",
                "ssm",
                "start-session",
                "--profile",
                profile,
                "--region",
                "us-east-1",
                "--target",
                "i-123",
            ],
        )

    def test_ssh_proxy_passes_the_exact_route_and_literal_arguments_on_both_platforms(self):
        profile = "operator %p %PATH% \"example\" 'data' & $HOME"
        instance_id = "i-0123456789abcdef0"
        region = "eu-west-1"
        for windows, ssh_bin, aws_bin in (
            (False, "/custom OpenSSH/ssh", "/custom AWS%h/aws"),
            (True, r"C:\Open SSH\ssh.exe", r"C:\AWS %h CLI\aws.exe"),
            (True, r"C:\OpenSSH\ssh.exe", r"C:\AWS%h\AWS.EXE"),
        ):
            with self.subTest(windows=windows):
                command = ssh_over_ssm.build_ssh_command(
                    instance_id,
                    profile,
                    region,
                    ssh_bin=ssh_bin,
                    aws_bin=aws_bin,
                    port=2200,
                    ssh_args=[],
                    windows=windows,
                )
                prefix = [ssh_bin] if windows else ["env", "SHELL=/bin/sh", ssh_bin]
                self.assertEqual(command[: len(prefix)], prefix)
                proxy = command[len(prefix) + 1].removeprefix("ProxyCommand=")
                expected = [
                    aws_bin,
                    "ssm",
                    "start-session",
                    f"--profile={profile}",
                    f"--region={region}",
                    "--target",
                    instance_id,
                    "--document-name",
                    "AWS-StartSSHSession",
                    "--parameters",
                    "portNumber=2200",
                    "--no-cli-auto-prompt",
                    "--no-cli-pager",
                ]
                self.assertIn("%%h", proxy)
                self.assertIn("%%p %%PATH%%", proxy)
                expanded = proxy.replace("%%", "%")
                if windows:
                    self.assertEqual(expanded, f'"{aws_bin}" {subprocess.list2cmdline(expected[1:])}')
                else:
                    self.assertEqual(shlex.split(expanded), expected)
                    self.assertEqual(shlex.split(terminal_commands.format_shell_command(command)), command)
                self.assertEqual(command[-6:], ["-S", "none", "-p", "2200", "--", instance_id])
                self.assertNotIn("-l", command)
                self.assertNotIn("-i", command)

    def test_ssh_options_keep_windows_paths_and_quoted_values_literal(self):
        with tempfile.TemporaryDirectory() as directory:
            identity = Path(directory) / "identity file"
            identity.touch()
            arguments = ssh_over_ssm.ssh_login_arguments(
                "ec2-user",
                str(identity),
                r'-vv -oServerAliveInterval=30 -o "SendEnv LANG LC_*" -E "C:\SSH Logs\trace.log"',
            )
        self.assertEqual(
            arguments,
            [
                "-l",
                "ec2-user",
                "-i",
                str(identity),
                "-v",
                "-v",
                "-o",
                "ServerAliveInterval=30",
                "-o",
                "SendEnv LANG LC_*",
                "-E",
                r"C:\SSH Logs\trace.log",
            ],
        )

    def test_ssh_options_reject_arguments_that_change_or_skip_connection(self):
        for options in (
            "-vv alternate-target",
            "-- alternate-target",
            "-vp2200",
            "-Jgateway",
            "-i another-key",
            "-F alternate-config",
            "-S socket",
            "-oUser=another-user",
            '-o "PoRt 2222"',
            "-o ProxyCommand=none",
            "-o HostName=other-host",
            "-o ControlPath=socket",
            "-o LocalCommand=example",
            "-o RemoteCommand=example",
            "-o",
            '-o "unclosed',
        ):
            with self.subTest(options=options), self.assertRaises(ValueError):
                ssh_over_ssm.ssh_login_arguments("", "", options)

    def test_ssh_discovery_does_not_substitute_for_an_explicit_path(self):
        name = "ssh.exe" if os.name == "nt" else "ssh"
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / f"custom {name}"
            executable.touch(mode=0o755)
            with patch.object(settings_store.shutil, "which", return_value=str(executable)) as lookup:
                self.assertEqual(settings_store.resolve_ssh_path(str(executable)), os.path.abspath(executable))
                self.assertIsNone(settings_store.resolve_ssh_path(str(executable.with_name(f"missing-{name}"))))
                lookup.assert_not_called()
                self.assertEqual(settings_store.resolve_ssh_path(), os.path.abspath(executable))
                lookup.assert_called_once_with(name)

    def test_sftp_discovery_prefers_the_companion_and_caches_missing_clients(self):
        suffix = ".exe" if os.name == "nt" else ""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            ssh = root / f"ssh{suffix}"
            companion = root / f"sftp{suffix}"
            companion.touch(mode=0o755)
            with patch.object(settings_store.shutil, "which", return_value=None) as lookup:
                self.assertEqual(settings_store.resolve_sftp_path(str(ssh)), str(companion))
                override = root / f"custom sftp{suffix}"
                self.assertIsNone(settings_store.resolve_sftp_path(str(ssh), str(override)))
                override.touch(mode=0o755)
                self.assertEqual(settings_store.resolve_sftp_path(str(ssh), str(override)), str(override))
                lookup.assert_not_called()
                other_ssh = str(root / "other" / ssh.name)
                self.assertIsNone(settings_store.resolve_sftp_path(other_ssh))
                lookup.return_value = str(companion)
                self.assertIsNone(settings_store.resolve_sftp_path(other_ssh))
                lookup.assert_called_once_with(companion.name)

    def test_sftp_uses_the_configured_ssh_route_without_shell_only_options(self):
        target = "i-0123456789abcdef0"
        for windows, sftp, ssh, aws in (
            (False, "/SFTP tools/sftp", "/SSH tools/ssh", "/AWS tools/aws"),
            (True, r"C:\SFTP tools\sftp.exe", r"C:\SSH tools\ssh.exe", r"C:\AWS tools\aws.exe"),
        ):
            with self.subTest(windows=windows):
                user = r"domain\operator@example"
                identity = "key file"
                args = [
                    "-l",
                    user,
                    "-i",
                    identity,
                    "-v",
                    "-t",
                    "-L",
                    "8888:example:80",
                    "-o",
                    "SessionType=none",
                    "-o",
                    "BatchMode=yes",
                    "-o",
                    "ServerAliveInterval=30",
                ]
                command = sftp_over_ssm.build_sftp_command(
                    target,
                    "example %h profile",
                    "eu-west-1",
                    sftp_bin=sftp,
                    ssh_bin=ssh,
                    aws_bin=aws,
                    port=2200,
                    ssh_args=args,
                    windows=windows,
                    batch=True,
                )
                prefix = [] if windows else ["env", "SHELL=/bin/sh"]
                self.assertEqual(command[: len(prefix) + 5], [*prefix, sftp, "-S", ssh, "-P", "2200"])
                proxy = next(arg for arg in command if arg.startswith("ProxyCommand="))
                self.assertIn("example %%h profile", proxy)
                self.assertIn("--target " + target, proxy)
                self.assertIn("AWS-StartSSHSession", proxy)
                self.assertIn("portNumber=2200", proxy)
                self.assertIn("ControlPath=none", command)
                self.assertLess(command.index("BatchMode=no"), command.index("-b"))
                self.assertLess(command.index("-b"), command.index("BatchMode=yes"))
                self.assertNotIn("-t", command)
                self.assertNotIn("-L", command)
                self.assertNotIn("SessionType=none", command)
                suffix = [
                    "-i",
                    identity,
                    "-v",
                    "-o",
                    "BatchMode=yes",
                    "-o",
                    "ServerAliveInterval=30",
                    "--",
                    f"sftp://domain%5Coperator%40example@{target}",
                ]
                self.assertEqual(command[-len(suffix) :], suffix)

    def test_sftp_batch_treats_each_path_as_one_literal_name(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            choose = root / "local folder [1]"
            choose.mkdir()
            transfer = sftp_over_ssm.make_sftp_download(choose, "relative ?*[1]/-report #1.txt")
            self.assertEqual(
                transfer.checked_batch().splitlines()[-1], r"get -R -- relative\ \?\*\[1]/-report\ \#1.txt"
            )
            transfer = sftp_over_ssm.make_sftp_download(choose, "/reports #1//")
            self.assertEqual(transfer.checked_batch().splitlines()[-1], r"get -R -- /reports\ \#1//")
            for remote in ("/", ".", "report\nunexpected"):
                with self.subTest(remote=remote), self.assertRaises(ValueError):
                    sftp_over_ssm.make_sftp_download(choose, remote)
            if os.name == "nt":
                with self.assertRaisesRegex(ValueError, "not valid on this computer"):
                    sftp_over_ssm.make_sftp_download(choose, "logs/CON.txt")

    def test_sftp_upload_batches_mixed_sources_and_rejects_duplicate_destination_names(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            folder = root / "local folder [1]"
            folder.mkdir()
            first = folder / "-report #1.txt"
            second = root / "second report.txt"
            first.touch()
            second.touch()

            transfer = sftp_over_ssm.make_sftp_upload([first, folder, second], "remote folder")
            lines = transfer.checked_batch().splitlines()
            self.assertEqual(lines[1], r"cd -- remote\ folder")
            self.assertEqual(
                [line for line in lines if line.startswith("put ")],
                [r"put -- -report\ \#1.txt", r"put -R -- local\ folder\ \[1]", r"put -- second\ report.txt"],
            )
            self.assertEqual(sum(line.startswith("lcd ") for line in lines), 2)

            duplicate = root / first.name
            duplicate.touch()
            with self.assertRaisesRegex(ValueError, "same name"):
                sftp_over_ssm.make_sftp_upload([first, duplicate], ".").checked_batch()

    def test_sftp_download_checks_existing_tree_before_overwriting(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            outside = root / "outside.txt"
            outside.write_text("preserve", encoding="utf-8")
            target = root / "downloaded"
            target.mkdir()
            (target / "regular.txt").write_text("safe merge", encoding="utf-8")
            transfer = sftp_over_ssm.make_sftp_download(root, "downloaded")
            self.assertIn("get -R -- downloaded\n", transfer.checked_batch())
            os.link(outside, target / "linked.txt")
            with self.assertRaisesRegex(ValueError, "not safe to overwrite"):
                transfer.checked_batch()
            self.assertEqual(outside.read_text(encoding="utf-8"), "preserve")

    def test_sftp_download_does_not_recurse_over_an_existing_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            transfer = sftp_over_ssm.make_sftp_download(root, "report")
            self.assertIn("get -R -- report\n", transfer.checked_batch())
            (root / "report").touch()
            self.assertIn("get -- report\n", transfer.checked_batch())

    def test_terminal_batch_preserves_utf8_contents_and_native_exit_status(self):
        text = 'progress\nget -- report\\ café\\ \\"$HOME\\x\\#\\%.txt\n'
        script = (
            "import sys; from pathlib import Path; "
            "data = sys.stdin.buffer.read() if sys.argv[2] == '-' else Path(sys.argv[2]).read_bytes(); "
            "sys.stdout.buffer.write(data); sys.stderr.buffer.write(sys.argv[2].encode('utf-8')); raise SystemExit(7)"
        )
        batch = terminal_commands.TerminalBatch([sys.executable, "-c", script, "-b", "-"], text, 4)
        if os.name == "nt":
            argv = terminal_commands.build_windows_child_argv(batch, False, False)
        else:
            argv = ["/bin/sh", "-c", terminal_commands.format_shell_command(batch)]
        result = subprocess.run(argv, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertEqual(result.stdout, text.encode("utf-8"))
        if os.name == "nt":
            filename = Path(result.stderr.decode("utf-8"))
            self.assertFalse(filename.exists())

    def test_bookmark_connection_preserves_exit_status_and_does_not_exec_a_replacement(self):
        hint = constants.strings.BOOKMARK_REMOVE_HINT
        replaced = constants.strings.BOOKMARK_POD_REPLACED
        for actual, probe_status, shell_status, expected_status, runs in (
            ("original", 0, 0, 0, True),
            ("original", 0, 7, 7, True),
            ("replacement", 0, 0, 1, False),
            ("", 3, 0, 3, False),
        ):
            with self.subTest(uid=actual, probe=probe_status, shell=shell_status):
                probe = [
                    sys.executable,
                    "-c",
                    "import sys; print(sys.argv[1]); sys.exit(int(sys.argv[2]))",
                    actual,
                    str(probe_status),
                ]
                shell = [
                    sys.executable,
                    "-c",
                    "import sys; print('connected', sys.argv[1]); sys.exit(int(sys.argv[2]))",
                    'argument "$HOME %PATH%"',
                    str(shell_status),
                ]
                command = terminal_commands.TerminalConnection(shell, hint, (probe, "original"), replaced)
                if os.name == "nt":
                    argv = terminal_commands.build_windows_child_argv(command, False, False)
                else:
                    argv = ["/bin/sh", "-c", terminal_commands.format_shell_command(command)]
                result = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", timeout=15)
                output = result.stdout + result.stderr
                self.assertEqual(result.returncode, expected_status, output)
                self.assertEqual('connected argument "$HOME %PATH%"' in output, runs)
                self.assertEqual(hint in output, expected_status != 0)
                self.assertEqual(replaced in output, actual == "replacement")

    def test_windows_bookmark_connection_encodes_the_guard_and_native_argv(self):
        executable = r"C:\Kube Tools\kubectl.exe"
        args = ["exec", "-it", "pod", "-c", "container", "--", "/bin/sh", "-c", 'printf "%s" "$HOME"']
        probe = [executable, "get", "pod", "pod", "-o", "jsonpath={.metadata.uid}"]
        command = terminal_commands.TerminalConnection(
            [executable, *args], "Remove hint", (probe, "original-uid"), "UID changed"
        )
        child = terminal_commands.build_cmd_command(command)
        self.assertNotIn("kubectl", child)
        script = base64.b64decode(child.split()[-1]).decode("utf-16-le")
        capture = script.index("RedirectStandardOutput = $true")
        comparison = script.index('$awsConnectOutput -ceq "original-uid"')
        launch = script.index("exec -it pod -c container")
        self.assertLess(capture, comparison)
        self.assertLess(comparison, launch)
        self.assertIn("`$HOME", script)
        self.assertIn("$exit = $LASTEXITCODE", script)

    def test_windows_command_shell_reports_oversized_transfer_before_launching(self):
        text = "".join(f"put -- quarterly-report-{row:03}.txt\n" for row in range(150))
        command = terminal_commands.TerminalBatch(["sftp.exe", "-b", "-", "i-123"], text, 2)
        for terminal in ("wt", "cmd"):
            with (
                self.subTest(terminal=terminal),
                patch.object(terminals.sys, "platform", "win32"),
                patch.object(
                    terminals,
                    "_resolve_terminal_emulator",
                    side_effect=[(terminal, f"{terminal}.exe", {}), ("powershell", "powershell.exe", {})],
                ),
                patch.object(terminals.subprocess, "Popen") as launch,
            ):
                notify = Mock()
                self.assertIsNone(terminals.open_command_in_terminal(command, [terminal], notify_error=notify))
                notify.assert_called_once_with("Terminal Error", constants.strings.SFTP_TERMINAL_LIMIT)
                launch.assert_not_called()

    def test_windows_ssh_copy_preserves_a_nested_proxy_command(self):
        proxy = 'ProxyCommand="C:\\AWS CLI\\aws.exe" --profile="a name %%PATH%% $HOME"'
        arguments = ["-o", proxy, "--", "i-123"]
        executable = r"C:\SSH Tools\ssh.exe"
        copy = terminal_commands.format_shell_command([executable, *arguments], True, native_windows_args=True)
        self.assertTrue(copy.startswith('Start-Process -NoNewWindow -Wait -FilePath "C:\\SSH Tools\\ssh.exe"'))
        self.assertIn("%%PATH%% `$HOME", copy)
        self.assertIn(r'\`"C:\AWS CLI\aws.exe\`"', copy)
        if os.name == "nt":
            with tempfile.TemporaryDirectory() as directory:
                record = Path(directory) / "recorded args.json"
                script = (
                    "import json,sys; from pathlib import Path; "
                    "Path(sys.argv[1]).write_text(json.dumps(sys.argv[2:]), encoding='utf-8')"
                )
                copy = terminal_commands.format_shell_command(
                    [sys.executable, "-c", script, str(record), *arguments], True, native_windows_args=True
                )
                encoded = base64.b64encode(copy.encode("utf-16-le")).decode("ascii")
                result = subprocess.run(
                    ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                    capture_output=True,
                    timeout=15,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(record.read_text(encoding="utf-8")), arguments)

    def test_connection_builders_preserve_literal_arguments(self):
        app = AppHarness()
        app._aws_cli_command_prefix = Mock(return_value="/custom AWS/aws")
        app._ensure_kubectl_path = Mock(return_value="/custom Kubernetes/kubectl")
        profile = 'profile; $(echo INJECTED) "quoted"'
        region = "region & literal"
        ec2 = app._build_ec2_connect_command("i-123", profile, region)
        ecs = app._build_ecs_connect_command("container", "task-arn", "cluster-arn", profile, region)
        self.assertEqual(
            ec2,
            [
                "/custom AWS/aws",
                "ssm",
                "start-session",
                "--profile",
                profile,
                "--region",
                region,
                "--target",
                "i-123",
            ],
        )
        self.assertEqual(
            ecs[:13],
            [
                "/custom AWS/aws",
                "ecs",
                "execute-command",
                "--profile",
                profile,
                "--region",
                region,
                "--cluster",
                "cluster-arn",
                "--task",
                "task-arn",
                "--container",
                "container",
            ],
        )
        self.assertEqual(
            ecs[13:],
            [
                "--interactive",
                "--command",
                "/bin/sh -c 'if [ -x /bin/bash ]; then exec /bin/bash --login; else exec /bin/sh; fi'",
            ],
        )
        context = 'context; $(echo INJECTED) "quoted"'
        kubeconfig = Path("directory with spaces") / "config"
        eks = app._build_eks_connect_command("container", "pod", "namespace", context, kubeconfig)
        self.assertEqual(
            eks,
            [
                "/custom Kubernetes/kubectl",
                "--kubeconfig",
                str(kubeconfig),
                "exec",
                "-it",
                "--context",
                context,
                "-n",
                "namespace",
                "pod",
                "-c",
                "container",
                "--",
                "/bin/sh",
                "-c",
                "if [ -x /bin/bash ]; then exec /bin/bash --login; else exec /bin/sh; fi",
            ],
        )
        for command in (ec2, ecs, eks):
            self.assertEqual(shlex.split(terminal_commands.format_shell_command(command)), command)

    def test_describe_command_keeps_profile_shell_syntax_literal(self):
        app = AppHarness()
        app._aws_cli_command_prefix = Mock(return_value="aws")
        profile = 'profile; $(echo INJECTED) "quoted"'
        arguments = [
            "aws",
            "--region",
            "us-east-1",
            "--profile",
            profile,
            "ec2",
            "describe-instances",
            "--instance-ids",
            "i-123",
        ]
        for platform in ("posix", "nt"):
            with self.subTest(platform=platform), patch("aws_connect.app.os.name", platform):
                command = app._build_describe_command("ec2", {"Instance ID": "i-123"}, profile, "us-east-1")
                if platform == "posix":
                    self.assertEqual(shlex.split(command), arguments)
                else:
                    self.assertEqual(
                        command,
                        f"aws --region us-east-1 --profile {terminal_commands._ps_literal(profile)} "
                        "ec2 describe-instances --instance-ids i-123",
                    )

    def test_windows_copied_commands_are_readable_aws_commands(self):
        app = AppHarness()
        app._aws_cli_command_prefix = Mock(return_value="aws")
        app._show_transient_status_message = Mock()
        with patch("aws_connect.app.os.name", "nt"), patch("aws_connect.app.QApplication.clipboard") as clipboard:
            describe = app._build_describe_command("ec2", {"Instance ID": "i-123"}, "example", "us-east-1")
            self.assertEqual(
                describe, "aws --region us-east-1 --profile example ec2 describe-instances --instance-ids i-123"
            )
            connect = app._build_ec2_connect_command("i-123", "example", "us-east-1")
            app._copy_connect_commands([connect])
            clipboard.return_value.setText.assert_called_once_with(
                "aws ssm start-session --profile example --region us-east-1 --target i-123"
            )

    def test_windows_readable_commands_quote_paths_and_shell_sensitive_values(self):
        for value, expected in (
            ("profile name", '"profile name"'),
            ("profile; echo INJECTED", '"profile; echo INJECTED"'),
            ("$(echo INJECTED)", '"`$(echo INJECTED)"'),
            ("$HOME", '"`$HOME"'),
            ("`echo INJECTED`", '"``echo INJECTED``"'),
            ('profile "quoted"', '"profile `"quoted`""'),
            ("line\r\nnext", '"line`r`nnext"'),
            ("smart \u201cquote\u201d", '"smart `\u201cquote`\u201d"'),
            ("%PATH%!PATH!", '"%PATH%!PATH!"'),
            ("--%", '"--%"'),
            ("", '""'),
        ):
            with self.subTest(value=value):
                arguments = ["C:/Program Files/AWS CLI/aws.exe", "--profile", value]
                self.assertEqual(
                    terminal_commands.format_shell_command(arguments, True),
                    f'& "C:/Program Files/AWS CLI/aws.exe" --profile {expected}',
                )
                child = terminal_commands.build_windows_child_argv(arguments, False, False)
                script = base64.b64decode(child[-1]).decode("utf-16-le")
                self.assertIn("$awsConnectStartInfo.UseShellExecute = $false", script)
                self.assertIn("[System.Diagnostics.Process]::Start($awsConnectStartInfo)", script)

    def test_aws_describe_variants_serialize_literal_arguments(self):
        app = AppHarness()
        app._aws_cli_command_prefix = Mock(return_value="/custom AWS/aws")
        profile = 'profile; $(echo INJECTED) "quoted"'
        region = "region & literal"
        cluster = "arn:aws:ecs:region:123:cluster/cluster name"
        service = "arn:aws:ecs:region:123:service/cluster name/service; literal"
        task = "arn:aws:ecs:region:123:task/cluster name/task; literal"
        for resource, base, expected in (
            (
                "ec2",
                {"Instance ID": "instance; literal"},
                ["ec2", "describe-instances", "--instance-ids", "instance; literal"],
            ),
            (
                "rds",
                {"DB identifier": 'db "quoted"'},
                ["rds", "describe-db-instances", "--db-instance-identifier", 'db "quoted"'],
            ),
            ("ecs", {"ARN": cluster}, ["ecs", "describe-clusters", "--clusters", cluster]),
            ("ecs", {"ARN": service}, ["ecs", "describe-services", "--cluster", cluster, "--services", service]),
            ("ecs", {"ARN": task}, ["ecs", "describe-tasks", "--cluster", cluster, "--tasks", task]),
            ("eks", {"EKS Resources": "cluster; literal"}, ["eks", "describe-cluster", "--name", "cluster; literal"]),
        ):
            arguments = ["/custom AWS/aws", "--region", region, "--profile", profile, *expected]
            for platform in ("posix", "nt"):
                with (
                    self.subTest(resource=resource, expected=expected[1], platform=platform),
                    patch("aws_connect.app.os.name", platform),
                    patch(
                        "aws_connect.app.format_shell_command", wraps=terminal_commands.format_shell_command
                    ) as render,
                ):
                    command = app._build_describe_command(resource, base, profile, region)
                    render.assert_called_once_with(arguments, platform == "nt")
                    if platform == "posix":
                        self.assertEqual(shlex.split(command), arguments)
                    else:
                        self.assertEqual(command, terminal_commands.format_shell_command(arguments, True))
                        self.assertNotIn("ProcessStartInfo", command)
        app._aws_cli_command_prefix.assert_called_with(quoted=False)

    def test_kubectl_describe_variants_serialize_context_paths_and_pod_selection(self):
        app = AppHarness()
        app._ensure_kubectl_path = Mock(return_value="/custom Kubernetes/kubectl")
        pod_item = Mock()
        pod_item.data.return_value = {
            "base": {"EKS Resources": "selected pod; literal", "Namespace": "selected namespace"}
        }
        app._eks_lists = {"pod": Mock(currentItem=Mock(return_value=pod_item))}
        base = {
            "EKS Resources": 'resource; $(echo INJECTED) "quoted"',
            "Namespace": "namespace & literal",
            "Context": "context; literal",
            "Kubeconfig": 'config path "quoted"',
        }
        for level in ("namespace", "deployment", "pod", "container"):
            arguments = [
                "/custom Kubernetes/kubectl",
                "--kubeconfig",
                base["Kubeconfig"],
                "--context",
                base["Context"],
            ]
            if level != "namespace":
                arguments.extend(["-n", "selected namespace" if level == "container" else base["Namespace"]])
            arguments.extend(
                [
                    "describe",
                    "pod" if level == "container" else level,
                    "selected pod; literal" if level == "container" else base["EKS Resources"],
                ]
            )
            for platform in ("posix", "nt"):
                with (
                    self.subTest(level=level, platform=platform),
                    patch("aws_connect.app.os.name", platform),
                    patch.object(settings_store.shutil, "which", return_value=None),
                    patch(
                        "aws_connect.app.format_shell_command", wraps=terminal_commands.format_shell_command
                    ) as render,
                ):
                    command = app._build_describe_command("eks", base, "profile", "region", level)
                    render.assert_called_once_with(arguments, platform == "nt")
                    if platform == "posix":
                        self.assertEqual(shlex.split(command), arguments)
                    else:
                        self.assertEqual(command, terminal_commands.format_shell_command(arguments, True))
                        self.assertNotIn("ProcessStartInfo", command)

    def test_describe_missing_targets_return_none(self):
        app = AppHarness()
        app._aws_cli_command_prefix = Mock(return_value="aws")
        app._ensure_kubectl_path = Mock(return_value="kubectl")
        app._eks_lists = {}
        for resource in ("ec2", "rds", "ecs", "eks", "unknown"):
            with self.subTest(resource=resource):
                self.assertIsNone(app._build_describe_command(resource, {}, "profile", "region"))
        self.assertIsNone(
            app._build_describe_command("eks", {"EKS Resources": "container"}, "profile", "region", "container")
        )

    def test_structured_arguments_do_not_execute_shell_syntax(self):
        values = [
            "profile; echo INJECTED",
            "$(echo INJECTED)",
            "`echo INJECTED`",
            '"; echo INJECTED; #',
            "'single quote'",
            "%PATH%!PATH! & | < > ^",
            "line\r\nnext",
            "trailing\\",
            "",
            "smart \u201cquote\u201d $HOME",
        ]
        command = [sys.executable, "-c", "import json, sys; print(json.dumps(sys.argv[1:]))", *values]
        if os.name == "nt":
            arguments = terminal_commands.build_windows_child_argv(command, False, False)
        else:
            arguments = ["bash", "-c", terminal_commands.format_shell_command(command)]
        result = subprocess.run(arguments, capture_output=True, encoding="utf-8", timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        try:
            received = json.loads(result.stdout)
        except json.JSONDecodeError as error:
            self.fail(f"Unexpected argument-probe output: {error}: {result.stdout!r}")
        self.assertEqual(received, values)

    def test_structured_command_failures_preserve_exit_status(self):
        for status in (0, 7):
            command = [sys.executable, "-c", f"raise SystemExit({status})"]
            if os.name == "nt":
                arguments = terminal_commands.build_windows_child_argv(command, False, False)
            else:
                arguments = ["bash", "-c", terminal_commands.format_shell_command(command)]
            with self.subTest(status=status):
                result = subprocess.run(arguments, capture_output=True, timeout=15)
                self.assertEqual(result.returncode, status, result.stderr)

    def test_copy_and_flow_control_preserve_structured_commands(self):
        app = AppHarness()
        app.settings = {"terminal": {"disable_flow_control": True}}
        app._show_transient_status_message = Mock()
        command = ["aws", "--profile", "profile; $(echo INJECTED)"]
        for platform in ("posix", "nt"):
            with (
                self.subTest(platform=platform),
                patch("aws_connect.app.os.name", platform),
                patch("aws_connect.app.QApplication.clipboard") as clipboard,
            ):
                app._copy_connect_commands([command])
                clipboard.return_value.setText.assert_called_once_with(
                    terminal_commands.format_shell_command(command, platform == "nt")
                )
                wrapped = app._wrap_interactive_terminal_command(command)
                if platform == "posix":
                    self.assertTrue(wrapped.endswith(terminal_commands.format_shell_command(command)))
                    self.assertIn("stty -ixon", wrapped)
                else:
                    self.assertIs(wrapped, command)

    def test_windows_structured_commands_use_literal_process_arguments(self):
        command = ["C:/AWS CLI/aws.exe", "--profile", 'name`$(); "quoted" & %PATH%!PATH!\r\n\u201csmart\u201d']
        child = terminal_commands.build_windows_child_argv(command, False, True)
        script = base64.b64decode(child[-1]).decode("utf-16-le")
        self.assertIn("$awsConnectStartInfo.UseShellExecute = $false", script)
        self.assertIn("[System.Diagnostics.Process]::Start($awsConnectStartInfo)", script)
        self.assertIn("$global:LASTEXITCODE = $awsConnectProcess.ExitCode", script)
        self.assertIn('FileName = "C:/AWS CLI/aws.exe"', script)
        expected = terminal_commands._ps_literal(subprocess.list2cmdline(command[1:]))
        self.assertIn(f"Arguments = {expected};", script)
        self.assertIn("``", expected)
        self.assertIn("`$", expected)
        self.assertIn('`"', expected)
        self.assertIn("`r`n", expected)
        self.assertIn("`\u201csmart`\u201d", expected)
        cmd = terminal_commands.build_cmd_command(command)
        self.assertIn("-EncodedCommand", cmd)
        self.assertNotIn("%PATH%", cmd)
        self.assertNotIn("!PATH!", cmd)

    def test_structured_commands_reach_both_flagged_launches_safely(self):
        command = ["aws", "ssm", "start-session", "--profile", 'profile; $(echo INJECTED) "quoted"']
        title = 'title; $(echo INJECTED) "quoted"'
        for platform in ("linux", "win32"):
            config = constants.priority_to_terminal_configs(["alacritty"])[0]
            with (
                self.subTest(platform=platform),
                patch.object(terminals.sys, "platform", platform),
                patch.object(terminals, "_resolve_terminal_emulator", return_value=("alacritty", "/terminal", config)),
                patch.object(terminals.subprocess, "Popen") as launch,
            ):
                terminals.open_command_in_terminal(command, [config], keep_open=False, terminal_title=title)
                arguments = launch.call_args.args[0]
                self.assertIsInstance(arguments, list)
                self.assertFalse(launch.call_args.kwargs.get("shell", False))
                self.assertIn(f"--title={title}", arguments)
                if platform == "win32":
                    script = base64.b64decode(arguments[-1]).decode("utf-16-le")
                    self.assertIn("$awsConnectStartInfo.UseShellExecute = $false", script)
                    self.assertNotIn(title, script)
                else:
                    self.assertEqual(arguments[-3:-1], ["bash", "-c"])
                    self.assertTrue(arguments[-1].startswith(terminal_commands.format_shell_command(command) + ";"))

    def test_command_string_terminals_preserve_nested_shell_quoting(self):
        command = ["aws", "--profile", "profile; $(echo INJECTED) \"double\" 'single'"]
        for terminal in ("terminator", "xfce4-terminal"):
            with (
                self.subTest(terminal=terminal),
                patch.object(terminals.sys, "platform", "linux"),
                patch.object(terminals, "_resolve_terminal_emulator", return_value=(terminal, "/terminal", {})),
                patch.object(terminals.subprocess, "Popen") as launch,
            ):
                terminals.open_command_in_terminal(command, [terminal], keep_open=False, keep_open_on_error=False)
                child = shlex.split(launch.call_args.args[0][-1])
                self.assertEqual(child[:2], ["bash", "-c"])
                self.assertEqual(len(child), 3)
                self.assertEqual(shlex.split(child[2]), command)

    def test_windows_legacy_shells_keep_structured_data_encoded(self):
        command = ["aws", "--profile", 'name; $(echo INJECTED) %PATH%!PATH! "quoted"']
        for terminal, inner in (("cmd", None), ("pwsh", None), ("wt", "cmd"), ("wt", "pwsh")):
            resolved = [(terminal, terminal, {})]
            if inner:
                resolved.append((inner, inner, {}))
            with (
                self.subTest(terminal=terminal, inner=inner),
                patch.object(terminals.sys, "platform", "win32"),
                patch.object(terminals, "_resolve_terminal_emulator", side_effect=resolved),
                patch.object(terminals, "_win_alias_launch") as alias,
                patch.object(terminals.subprocess, "Popen") as launch,
            ):
                terminals.open_command_in_terminal(command, [terminal], keep_open=False)
                line = launch.call_args.args[0] if terminal == "cmd" else alias.call_args.args[0]
                self.assertIn("-EncodedCommand", line)
                self.assertNotIn("%PATH%", line)
                self.assertNotIn("!PATH!", line)
                if terminal == "pwsh" or inner == "pwsh":
                    parts = shlex.split(line)
                    script = base64.b64decode(parts[-1]).decode("utf-16-le")
                    self.assertIn("$awsConnectStartInfo.UseShellExecute = $false", script)

    def test_windows_resolved_terminal_executables_launch_without_cmd_alias_dispatch(self):
        command = [r"C:\AWS CLI\aws.exe", "--profile", "R&D %archive%"]
        terminal_path = r"C:\Tools\R&D-%archive%\terminal.exe"
        for terminal in ("pwsh", "powershell", "custom"):
            with (
                self.subTest(terminal=terminal),
                patch.object(terminals.sys, "platform", "win32"),
                patch.object(terminals, "_resolve_terminal_emulator", return_value=(terminal, terminal_path, {})),
                patch.object(terminals, "_win_alias_launch") as alias,
                patch.object(terminals.subprocess, "Popen") as launch,
            ):
                result = terminals.open_command_in_terminal(command, [terminal], keep_open=False)
                alias.assert_not_called()
                launch.assert_called_once()
                self.assertIs(result, launch.return_value)
                args = launch.call_args.args[0]
                self.assertIsInstance(args, list)
                self.assertEqual(args[0], terminal_path)
                self.assertEqual(launch.call_args.kwargs["executable"], terminal_path)
                self.assertFalse(launch.call_args.kwargs.get("shell", False))
                self.assertEqual(launch.call_args.kwargs["creationflags"], 0x10)
                if terminal == "custom":
                    self.assertEqual(args[1:], [terminal_commands.build_cmd_command(command)])
                else:
                    script = base64.b64decode(args[-1]).decode("utf-16-le")
                    self.assertIn("$awsConnectStartInfo.UseShellExecute = $false", script)
                    self.assertIn("R&D %archive%", script)
                    self.assertIn("Read-Host", script)
                    self.assertIn("exit $exit", script)

    def test_windows_store_powershell_uses_its_bare_alias_even_when_the_path_is_known(self):
        local_app_data = r"C:\Users\R&D-%archive%\AppData\Local"
        executable = local_app_data + r"\Microsoft\WindowsApps\pwsh.exe"
        with (
            patch.object(terminals.sys, "platform", "win32"),
            patch.dict(terminals.os.environ, {"LOCALAPPDATA": local_app_data}),
            patch.object(terminals, "_resolve_terminal_emulator", return_value=("pwsh", executable, {})),
            patch.object(terminals, "_win_alias_launch") as alias,
            patch.object(terminals.subprocess, "Popen") as launch,
        ):
            terminals.open_command_in_terminal(["aws", "--version"], ["pwsh"], keep_open=False)
        alias.assert_called_once()
        line = alias.call_args.args[0]
        self.assertTrue(line.startswith("pwsh -EncodedCommand "))
        self.assertNotIn(local_app_data, line)
        launch.assert_not_called()

    def test_linux_flags_title_and_success_error_wrapper(self):
        for terminal, flag in (("konsole", "-e"), ("gnome-terminal", "--"), ("ghostty", "-e"), ("custom", "--run")):
            with (
                self.subTest(terminal=terminal),
                patch.object(terminals.sys, "platform", "linux"),
                patch.object(
                    terminals,
                    "_resolve_terminal_emulator",
                    return_value=(terminal, "/terminal", {"exec_flag": flag, "title_args": "-T {title}"}),
                ),
                patch.object(terminals.subprocess, "Popen") as launch,
            ):
                terminals.open_command_in_terminal("aws connect", [terminal], keep_open=False, terminal_title="name")
                args = launch.call_args.args[0]
                self.assertEqual(args[:-1], ["/terminal", "-T", "name", flag, "bash", "-c"])
                self.assertIn("status=$?", args[-1])
                self.assertIn("exit $status", args[-1])
                self.assertIn("else exec bash", args[-1])

    def test_ghostty_uses_separate_shell_args_and_literal_titles(self):
        command = '"/opt/AWS CLI/aws" ecs execute-command --command "/bin/sh -c \'exec /bin/bash --login\'"'
        title = 'container name; "quoted" $HOME'
        for platform in ("linux", "darwin"):
            with (
                self.subTest(platform=platform),
                patch.object(terminals.sys, "platform", platform),
                patch.object(terminals.shutil, "which", return_value="/ghostty executable"),
                patch.object(terminals.subprocess, "Popen") as launch,
            ):
                result = terminals.open_command_in_terminal(command, ["ghostty"], keep_open=False, terminal_title=title)
                launch.assert_called_once_with(
                    [
                        "/ghostty executable",
                        f"--title={title}",
                        "-e",
                        "bash",
                        "-c",
                        f"{command}; status=$?; if [ $status -eq 0 ]; then exit $status; else exec bash; fi",
                    ]
                )
                self.assertIs(result, launch.return_value)

    def test_linux_unconditional_keep_open_and_plain_command(self):
        with (
            patch.object(terminals.sys, "platform", "linux"),
            patch.object(terminals, "_resolve_terminal_emulator", return_value=("konsole", "/terminal", {})),
            patch.object(terminals.subprocess, "Popen") as launch,
        ):
            terminals.open_command_in_terminal("command", ["konsole"])
            self.assertEqual(launch.call_args.args[0][-1], "command; exec bash")
            terminals.open_command_in_terminal("command", ["konsole"], keep_open=False, keep_open_on_error=False)
            self.assertEqual(launch.call_args.args[0][-1], "command")

    def test_added_terminals_use_documented_posix_commands(self):
        command = '"/opt/AWS CLI/aws" ecs execute-command --command "/bin/sh -c \'exec /bin/bash\'"'
        title = 'server name; "quoted" $HOME'
        wrapper = f"{command}; status=$?; if [ $status -eq 0 ]; then exit $status; else exec bash; fi"
        child = ["bash", "-c", wrapper]
        for terminal, platforms, expected in (
            ("wezterm", ("linux", "darwin"), ["start", "--always-new-process", "--", *child]),
            ("alacritty", ("linux", "darwin"), [f"--title={title}", "-e", *child]),
            ("foot", ("linux",), [f"--title={title}", *child]),
            ("tilix", ("linux",), [f"--title={title}", "-e", shlex.join(child)]),
            ("tabby", ("linux", "darwin"), ["run", *[f"--command={argument}" for argument in child]]),
        ):
            for platform in platforms:
                with (
                    self.subTest(terminal=terminal, platform=platform),
                    patch.object(terminals.sys, "platform", platform),
                    patch.dict(terminals.os.environ, {"WAYLAND_DISPLAY": "wayland-test"}),
                    patch.object(terminals.shutil, "which", return_value="/terminal executable"),
                    patch.object(terminals.subprocess, "Popen") as launch,
                ):
                    result = terminals.open_command_in_terminal(
                        command, [terminal], keep_open=False, terminal_title=title
                    )
                    launch.assert_called_once_with(["/terminal executable", *expected])
                    self.assertIs(result, launch.return_value)

    def test_more_terminals_use_documented_posix_commands(self):
        command = '"/opt/AWS CLI/aws" ssm start-session --target "instance; literal"'
        title = 'server & <prod>; "quoted" $HOME'
        child = ["bash", "-c", f"{command}; status=$?; if [ $status -eq 0 ]; then exit $status; else exec bash; fi"]
        for terminal, platforms, expected in (
            ("monstar", ("linux",), [f"--title={title}", "-e", *child]),
            ("ptyxis", ("linux",), [f"--title={title}", "--standalone", "--new-window", "--", *child]),
            ("contour", ("linux", "darwin"), ["terminal", "execute", *child]),
            ("qterminal", ("linux",), ["-e", *child]),
        ):
            for platform in platforms:
                with (
                    self.subTest(terminal=terminal, platform=platform),
                    patch.object(terminals.sys, "platform", platform),
                    patch.dict(terminals.os.environ, {"WAYLAND_DISPLAY": "wayland-test"}),
                    patch.object(terminals.shutil, "which", return_value="/terminal executable"),
                    patch.object(terminals.subprocess, "Popen") as launch,
                ):
                    result = terminals.open_command_in_terminal(
                        command, [terminal], keep_open=False, terminal_title=title
                    )
                    launch.assert_called_once_with(["/terminal executable", *expected])
                    self.assertIs(result, launch.return_value)

    def test_contour_marks_child_program_for_default_saved_and_custom_templates(self):
        command = 'aws ssm start-session --target "instance"'
        for platform in ("linux", "darwin", "win32"):
            for flag, prefix in (
                ("", ["terminal", "execute"]),
                ("terminal", ["terminal", "execute"]),
                ("terminal profile custom", ["terminal", "profile", "custom", "execute"]),
                ("terminal execute", ["terminal", "execute"]),
            ):
                config = {"name": "contour", "exec_flag": flag, "title_args": "", "path": "/contour"}
                original = dict(config)
                with (
                    self.subTest(platform=platform, flag=flag),
                    patch.object(terminals.sys, "platform", platform),
                    patch.object(terminals, "_resolve_terminal_emulator", return_value=("contour", "/contour", config)),
                    patch.object(terminals.subprocess, "Popen") as launch,
                ):
                    terminals.open_command_in_terminal(command, [config], keep_open=False)
                    args = launch.call_args.args[0]
                    self.assertEqual(args[: len(prefix) + 1], ["/contour", *prefix])
                    if platform == "win32":
                        self.assertTrue(args[len(prefix) + 1].lower().endswith("powershell.exe"))
                    else:
                        self.assertEqual(args[len(prefix) + 1 : len(prefix) + 3], ["bash", "-c"])
                        self.assertIn(command, args[-1])
                    self.assertEqual(config, original)

    def test_tabby_run_binds_child_arguments_for_default_and_previously_saved_flags(self):
        command = 'aws ssm start-session --target "instance"'
        for platform in ("linux", "darwin", "win32"):
            for flag in ("", "run", "run --"):
                config = {"name": "tabby", "exec_flag": flag, "title_args": "", "path": "/tabby"}
                original = dict(config)
                with (
                    self.subTest(platform=platform, flag=flag),
                    patch.object(terminals.sys, "platform", platform),
                    patch.object(terminals, "_resolve_terminal_emulator", return_value=("tabby", "/tabby", config)),
                    patch.object(terminals.subprocess, "Popen") as launch,
                ):
                    terminals.open_command_in_terminal(command, [config], keep_open=False)
                    args = launch.call_args.args[0]
                    self.assertEqual(args[:2], ["/tabby", "run"])
                    self.assertTrue(all(argument.startswith("--command=") for argument in args[2:]))
                    child = [argument.removeprefix("--command=") for argument in args[2:]]
                    if platform == "win32":
                        self.assertTrue(child[0].lower().endswith("powershell.exe"))
                    else:
                        self.assertEqual(child[:2], ["bash", "-c"])
                        self.assertIn(command, child[2])
                    self.assertEqual(config, original)

    def test_added_windows_terminals_launch_directly_with_encoded_commands(self):
        command = '"C:\\Program Files\\AWS CLI\\aws.exe" ssm start-session --target "instance"'
        title = 'server name; "quoted" $HOME'
        for terminal, prefix in (
            ("wezterm", ["start", "--always-new-process", "--"]),
            ("alacritty", [f"--title={title}", "-e"]),
            ("tabby", ["run"]),
            ("contour", ["terminal", "execute"]),
        ):
            for keep_open, on_error in ((False, True), (False, False), (True, True)):
                config = constants.priority_to_terminal_configs([terminal])[0]
                with (
                    self.subTest(terminal=terminal, keep_open=keep_open, on_error=on_error),
                    patch.object(terminals.sys, "platform", "win32"),
                    patch.object(
                        terminals,
                        "_resolve_terminal_emulator",
                        return_value=(terminal, "C:/Terminal App/app.exe", config),
                    ),
                    patch.object(terminals.subprocess, "Popen") as launch,
                    patch.object(terminals, "_win_alias_launch") as alias,
                ):
                    result = terminals.open_command_in_terminal(
                        command, [config], keep_open=keep_open, keep_open_on_error=on_error, terminal_title=title
                    )
                    launch.assert_called_once()
                    alias.assert_not_called()
                    args = launch.call_args.args[0]
                    self.assertEqual(args[: len(prefix) + 1], ["C:/Terminal App/app.exe", *prefix])
                    child = args[len(prefix) + 1 :]
                    if terminal == "tabby":
                        self.assertTrue(all(argument.startswith("--command=") for argument in child))
                        child = [argument.removeprefix("--command=") for argument in child]
                    self.assertIn("-EncodedCommand", child)
                    script = base64.b64decode(child[-1]).decode("utf-16-le")
                    self.assertIn('& "C:\\Program Files\\AWS CLI\\aws.exe"', script)
                    self.assertIn("UTF8Encoding", script)
                    self.assertEqual("-NoExit" in child, keep_open)
                    self.assertEqual("Read-Host" in script, on_error and not keep_open)
                    if not keep_open:
                        self.assertIn("$LASTEXITCODE", script)
                        self.assertIn("exit $exit", script)
                    self.assertEqual(launch.call_args.kwargs["creationflags"], 0x08000000)
                    self.assertFalse(launch.call_args.kwargs.get("shell", False))
                    self.assertIs(result, launch.return_value)

    def test_added_terminals_preserve_custom_flags_and_empty_titles(self):
        child = ["bash", "-c", "command"]
        for terminal, flag, expected in (
            ("wezterm", "start --no-auto-connect --", ["start", "--no-auto-connect", "--", *child]),
            ("alacritty", "--command", ["--command", *child]),
            ("foot", "--", ["--", *child]),
            ("tilix", "--command", ["--command", shlex.join(child)]),
            ("tabby", "run --", ["run", *[f"--command={argument}" for argument in child]]),
            ("monstar", "-e", ["-e", *child]),
            ("ptyxis", "--new-window --", ["--new-window", "--", *child]),
            ("contour", "terminal profile custom", ["terminal", "profile", "custom", "execute", *child]),
            ("qterminal", "--execute", ["--execute", *child]),
        ):
            config = {"name": terminal, "path": "/custom", "exec_flag": flag, "title_args": ""}
            original = dict(config)
            with (
                self.subTest(terminal=terminal),
                patch.object(terminals.sys, "platform", "linux"),
                patch.object(terminals, "_resolve_terminal_emulator", return_value=(terminal, "/custom", config)),
                patch.object(terminals.subprocess, "Popen") as launch,
            ):
                terminals.open_command_in_terminal(
                    "command", [config], keep_open=False, keep_open_on_error=False, terminal_title="name"
                )
                launch.assert_called_once_with(["/custom", *expected])
                self.assertEqual(config, original)

    def test_tilix_title_is_literal_in_its_pango_pane_caption(self):
        title = 'R&D <prod>; "quoted" $HOME'
        with (
            patch.object(terminals.sys, "platform", "linux"),
            patch.object(terminals.shutil, "which", return_value="/tilix"),
            patch.object(terminals.subprocess, "Popen") as launch,
        ):
            terminals.open_command_in_terminal(
                "command", ["tilix"], keep_open=False, keep_open_on_error=False, terminal_title=title
            )
        launch.assert_called_once_with(
            ["/tilix", '--title=R&amp;D &lt;prod&gt;; "quoted" $HOME', "-e", shlex.join(["bash", "-c", "command"])]
        )

    def test_added_terminal_invalid_exec_template_warns_without_launching(self):
        config = {"name": "wezterm", "exec_flag": 'start "unclosed', "title_args": ""}
        for platform in ("linux", "win32"):
            with (
                self.subTest(platform=platform),
                patch.object(terminals.sys, "platform", platform),
                patch.object(terminals, "_resolve_terminal_emulator", return_value=("wezterm", "/terminal", config)),
                patch.object(terminals.subprocess, "Popen") as launch,
                self.assertLogs("aws_connect.terminal_commands", level="WARNING") as captured,
            ):
                self.assertIsNone(terminals.open_command_in_terminal("command", [config]))
                launch.assert_not_called()
                self.assertIn("wezterm", " ".join(captured.output))

    def test_windows_terminal_skips_added_gui_emulators_as_inner_shells(self):
        priority = ["wt", "wezterm", "alacritty", "tabby", "contour", "pwsh"]
        with (
            patch.object(terminals.sys, "platform", "win32"),
            patch.object(terminals.shutil, "which", side_effect=lambda name: name) as lookup,
            patch.object(terminals, "_win_alias_launch") as launch,
        ):
            terminals.open_command_in_terminal("aws connect", priority, keep_open=False)
        self.assertTrue(launch.call_args.args[0].startswith("wt pwsh -EncodedCommand "))
        self.assertEqual([entry.args[0] for entry in lookup.call_args_list], ["wt", "pwsh"])

    def test_windows_terminal_uses_default_profile_and_encoded_powershell(self):
        with (
            patch.object(terminals.sys, "platform", "win32"),
            patch.object(terminals, "_resolve_terminal_emulator", side_effect=[("wt", "wt", {}), ("pwsh", "pwsh", {})]),
            patch.object(terminals, "_win_alias_launch") as launch,
        ):
            terminals.open_command_in_terminal(
                '"C:\\Program Files\\aws.exe" ssm start-session', ["wt", "pwsh"], keep_open=False
            )
        command = launch.call_args.args[0]
        self.assertTrue(command.startswith("wt pwsh -EncodedCommand "))
        self.assertNotIn("--profile", command)
        script = base64.b64decode(command.split()[-1]).decode("utf-16-le")
        self.assertIn('& "C:\\Program Files\\aws.exe"', script)
        self.assertIn("$LASTEXITCODE", script)
        self.assertIn("exit $exit", script)

    def test_windows_cmd_preserves_double_quoted_executable(self):
        with (
            patch.object(terminals.sys, "platform", "win32"),
            patch.object(terminals, "_resolve_terminal_emulator", return_value=("cmd", "cmd.exe", {})),
            patch.object(terminals.subprocess, "Popen") as launch,
        ):
            terminals.open_command_in_terminal('"C:\\Program Files\\aws.exe" connect', ["cmd"], keep_open=False)
        command = launch.call_args.args[0]
        self.assertIsInstance(command, str)
        self.assertIn('"C:\\Program Files\\aws.exe"', command)
        self.assertIn("else exit", command)
        self.assertEqual(launch.call_args.kwargs["creationflags"], 0x10)

    def test_windows_alias_environment_does_not_mutate_process_environment(self):
        with patch.dict(terminals.os.environ, {"LOCALAPPDATA": "/local", "PATH": "/bin"}, clear=True):
            environment = terminals._win_windows_apps_env()
            self.assertIn("WindowsApps", environment["PATH"])
            self.assertEqual(terminals.os.environ["PATH"], "/bin")

    def test_windows_probe_failure_is_safe(self):
        with patch.object(terminals.subprocess, "run", side_effect=OSError("missing")):
            self.assertFalse(terminals._win_probe_command("wt"))

    def test_windows_probe_is_console_free_and_bounded(self):
        with (
            patch.object(terminals.subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True),
            patch.object(terminals.subprocess, "run", return_value=Mock(returncode=0)) as probe,
        ):
            self.assertTrue(terminals._win_probe_command("wt"))
        self.assertEqual(probe.call_args.args, (["where", "wt"],))
        self.assertEqual(probe.call_args.kwargs["timeout"], 3)
        self.assertEqual(probe.call_args.kwargs["creationflags"], 0x08000000)
        self.assertTrue(probe.call_args.kwargs["capture_output"])

    def test_macos_escapes_quotes_and_backslashes(self):
        command = 'echo "quoted" \\path'
        script = terminals._osascript_terminal_command("iTerm2", command)
        self.assertIn('\\"quoted\\"', script)
        self.assertIn("\\\\path", script)
        with (
            patch.object(terminals.sys, "platform", "darwin"),
            patch.object(terminals, "_resolve_terminal_emulator", return_value=("iTerm2", "iTerm2", {})),
            patch.object(terminals.subprocess, "Popen") as launch,
        ):
            terminals.open_command_in_terminal(command, ["iTerm2"])
        self.assertEqual(launch.call_args.args[0], ["osascript", "-e", script])

    def test_macos_discovered_bundles_use_existing_launchers(self):
        command = 'aws ssm start-session --target "instance"'
        for terminal, application, executable in (
            ("ghostty", "Ghostty.app", "ghostty"),
            ("iTerm2", "iTerm.app", "iTerm2"),
            ("kitty", "kitty.app", "kitty"),
            ("wezterm", "WezTerm.app", "wezterm-gui"),
            ("alacritty", "Alacritty.app", "alacritty"),
            ("tabby", "Tabby.app", "Tabby"),
            ("contour", "contour.app", "contour"),
        ):
            bundle_path = Path("/Applications") / application / "Contents" / "MacOS" / executable
            with (
                self.subTest(terminal=terminal),
                patch.object(terminals.sys, "platform", "darwin"),
                patch.object(terminals.shutil, "which", return_value=None),
                patch.object(Path, "is_file", autospec=True, side_effect=lambda candidate: candidate == bundle_path),
                patch.object(terminals.subprocess, "Popen") as launch,
            ):
                result = terminals.open_command_in_terminal(command, constants.get_default_terminal_configs())
                if terminal in ("ghostty", "alacritty"):
                    expected = [str(bundle_path), "-e", "bash", "-c", f"{command}; exec bash"]
                elif terminal == "kitty":
                    expected = [str(bundle_path), "bash", "-c", f"{command}; exec bash"]
                elif terminal == "contour":
                    expected = [str(bundle_path), "terminal", "execute", "bash", "-c", f"{command}; exec bash"]
                elif terminal in ("wezterm", "tabby"):
                    prefix = ["start", "--always-new-process", "--"] if terminal == "wezterm" else ["run"]
                    child = ["bash", "-c", f"{command}; exec bash"]
                    if terminal == "tabby":
                        child = [f"--command={argument}" for argument in child]
                    expected = [str(bundle_path), *prefix, *child]
                else:
                    expected = ["osascript", "-e", terminals._osascript_terminal_command(terminal, command)]
                launch.assert_called_once_with(expected)
                self.assertIs(result, launch.return_value)

    def test_missing_terminal_and_launch_failure_return_safely(self):
        with (
            patch.object(terminals, "_resolve_terminal_emulator", return_value=(None, None, None)),
            patch.object(terminals.QMessageBox, "critical") as message,
            patch.object(terminals.subprocess, "Popen") as launch,
        ):
            self.assertIsNone(terminals.open_command_in_terminal("command", ["missing"]))
            message.assert_called_once()
            launch.assert_not_called()
        for platform, terminal in (
            ("linux", "konsole"),
            ("linux", "kitty"),
            ("darwin", "kitty"),
            ("linux", "ghostty"),
            ("darwin", "ghostty"),
            ("linux", "monstar"),
            ("linux", "ptyxis"),
            ("linux", "contour"),
            ("linux", "qterminal"),
        ):
            with (
                self.subTest(platform=platform, terminal=terminal),
                patch.object(terminals.sys, "platform", platform),
                patch.object(terminals, "_resolve_terminal_emulator", return_value=(terminal, "/terminal", {})),
                patch.object(terminals.subprocess, "Popen", side_effect=FileNotFoundError),
                patch.object(terminals.QMessageBox, "critical") as message,
            ):
                self.assertIsNone(terminals.open_command_in_terminal("command", [terminal]))
                message.assert_called_once()

    def test_background_terminal_launch_reports_errors_without_a_modal_dialog(self):
        with (
            patch.object(terminals, "_resolve_terminal_emulator", return_value=("konsole", "/terminal", {})),
            patch.object(terminals.subprocess, "Popen", side_effect=PermissionError("not executable")),
            patch.object(terminals.QMessageBox, "critical") as modal,
        ):
            notify = Mock()
            command = terminal_commands.TerminalBatch(["sftp", "-b", "-", "i-123"], "progress\n", 2)
            self.assertIsNone(terminals.open_command_in_terminal(command, ["konsole"], notify_error=notify))
            notify.assert_called_once_with("Terminal Error", "Unable to launch /terminal: not executable")
            modal.assert_not_called()
