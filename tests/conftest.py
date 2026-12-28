import os
import socket
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["AWS_EC2_METADATA_DISABLED"] = "true"


@pytest.fixture(autouse=True)
def isolate_external_state(monkeypatch, tmp_path):
    def refuse_network(*args, **kwargs):
        raise AssertionError("Tests must mock network access")

    monkeypatch.setattr(socket.socket, "connect", refuse_network)
    monkeypatch.setattr(socket, "create_connection", refuse_network)
    for key in (
        "AWS_PROFILE",
        "AWS_DEFAULT_PROFILE",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "AWS_SECURITY_TOKEN",
        "AWS_WEB_IDENTITY_TOKEN_FILE",
        "AWS_ROLE_ARN",
        "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
        "AWS_CONTAINER_CREDENTIALS_FULL_URI",
    ):
        monkeypatch.delenv(key, raising=False)
    paths = {
        "aws_config_file": str(tmp_path / "aws-config"),
        "aws_shared_credentials_file": str(tmp_path / "aws-credentials"),
        "aws_sso_cache_path": str(tmp_path / "sso-cache"),
        "settings_file": str(tmp_path / "settings.json"),
        "settings_path": tmp_path,
        "log_path": tmp_path,
        "default_log_file": str(tmp_path / "app.log"),
    }
    for key, attribute in (
        ("AWS_CONFIG_FILE", "aws_config_file"),
        ("AWS_SHARED_CREDENTIALS_FILE", "aws_shared_credentials_file"),
        ("AWS_SSO_CACHE_PATH", "aws_sso_cache_path"),
    ):
        monkeypatch.setenv(key, paths[attribute])
    monkeypatch.setenv("BOTO_CONFIG", str(tmp_path / "boto-config"))
    monkeypatch.setenv("AWS_LOGIN_CACHE_DIRECTORY", str(tmp_path / "login-cache"))
    from aws_connect.constants import DEFAULT_SETTINGS
    from aws_connect.settings_store import detect_cli_path, detect_sftp_path

    for name, module in list(sys.modules.items()):
        if not name.startswith("aws_connect") or module is None:
            continue
        for attribute, value in paths.items():
            if attribute in vars(module):
                monkeypatch.setattr(module, attribute, value)
    monkeypatch.setitem(DEFAULT_SETTINGS["logging"], "file", paths["default_log_file"])
    detect_cli_path.cache_clear()
    detect_sftp_path.cache_clear()
    yield
    detect_cli_path.cache_clear()
    detect_sftp_path.cache_clear()
