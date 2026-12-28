"""Refresh SSO profile credentials without changing other credential providers."""

import json
import os
from concurrent.futures import CancelledError, ThreadPoolExecutor, as_completed
from configparser import ConfigParser
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

import botocore.session
from botocore.credentials import SSOProvider
from botocore.tokens import SSOTokenProvider
from botocore.utils import JSONFileCache

from ..constants import aws_shared_credentials_file, aws_sso_cache_path
from ..logging_utils import hide_sensitive_sdk_logs, logger

_credentials_lock = Lock()


class _TokenCache(JSONFileCache):
    def __getitem__(self, key):
        path = Path(self._convert_cache_key(key))
        try:
            with path.open(encoding="utf-8") as stream:
                value = json.load(stream)
            if not isinstance(value, dict):
                raise ValueError("Expected an SSO token object")
            return value
        except (OSError, ValueError, UnicodeError) as error:
            logger.warning("Failed to read SSO cache file %s (%s)", path, type(error).__name__)
            return {}


def _fetch_sso_credentials(profile):
    session = botocore.session.Session(profile=profile)
    cache = _TokenCache(aws_sso_cache_path, dumps_func=lambda value: json.dumps(value, default=datetime.isoformat))
    provider = SSOProvider(
        load_config=lambda: session.full_config,
        client_creator=session.create_client,
        profile_name=profile,
        token_cache=cache,
        token_provider=SSOTokenProvider(session, cache=cache, profile_name=profile),
    )
    credentials = provider.load()
    if credentials is None:
        raise RuntimeError("SSO profile configuration is incomplete.")
    with hide_sensitive_sdk_logs():
        frozen = credentials.get_frozen_credentials()
    expiration = getattr(credentials, "_expiry_time", None)
    if (
        any(not isinstance(value, str) or not value for value in (frozen.access_key, frozen.secret_key, frozen.token))
        or not isinstance(expiration, datetime)
        or expiration.utcoffset() is None
        or expiration <= datetime.now(UTC)
    ):
        raise RuntimeError("No valid SSO role credentials returned.")
    return {
        "aws_access_key_id": frozen.access_key,
        "aws_secret_access_key": frozen.secret_key,
        "aws_session_token": frozen.token,
        "aws_security_token": frozen.token,
        "aws_session_expiration": expiration.astimezone(UTC).isoformat(),
    }


def _write_sso_credentials(profile, credentials, cancel_event=None):
    path = Path(aws_shared_credentials_file).expanduser().resolve()
    with _credentials_lock:
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError()
        config = ConfigParser(interpolation=None)
        if path.exists():
            with path.open(encoding="utf-8") as stream:
                config.read_file(stream)
        if not config.has_section(profile):
            config.add_section(profile)
        for key, value in credentials.items():
            config.set(profile, key, value)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = None
        try:
            with NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False
            ) as stream:
                temporary = Path(stream.name)
                config.write(stream)
            if cancel_event is not None and cancel_event.is_set():
                raise CancelledError()
            os.replace(temporary, path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def _sync_sso_profile(profile, cancel_event):
    if cancel_event is not None and cancel_event.is_set():
        raise CancelledError()
    credentials = _fetch_sso_credentials(profile)
    if not credentials:
        raise RuntimeError("No SSO role credentials returned.")
    _write_sso_credentials(profile, credentials, cancel_event)


def sync_sso_profiles(profiles, max_workers=8, progress_callback=None, cancel_event=None):
    """Sync only SSO profiles, returning per-profile errors and attempted names."""
    attempted = [name for name, config in profiles.items() if any(key.startswith("sso_") for key in config)]
    errors = []
    progress = progress_callback or logger.info
    with ThreadPoolExecutor(max_workers=max(1, int(max_workers))) as executor:
        futures = {executor.submit(_sync_sso_profile, name, cancel_event): name for name in attempted}
        for completed, future in enumerate(as_completed(futures), start=1):
            name = futures[future]
            if cancel_event is not None and cancel_event.is_set():
                for pending in futures:
                    pending.cancel()
            try:
                future.result()
            except CancelledError:
                continue
            except Exception as error:
                errors.append((name, str(error)))
                logger.warning("Failed to sync SSO profile %s (%s)", name, type(error).__name__)
                progress(f"Failed to sync profile {name} ({completed}/{len(attempted)})")
            else:
                progress(f"Synced profile {name} ({completed}/{len(attempted)})")
    return errors, attempted
