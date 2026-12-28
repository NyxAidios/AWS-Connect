"""AWS session creation helper."""

from datetime import datetime

import boto3
import botocore.session
from botocore.credentials import CredentialResolver
from botocore.exceptions import ClientError, NoCredentialsError

from ..constants import default_profile, default_region
from ..logging_utils import logger
from .login_credentials import (
    CliLoginProvider,
    native_login_available,
    uses_login_profile,
)


class CredentialVerification(tuple):
    """Preserve the two status flags while carrying worker-owned display data."""

    def __new__(cls, valid, auth_error, metadata=None):
        result = super().__new__(cls, (valid, auth_error))
        result.metadata = metadata or {}
        return result


def credential_display_metadata(session):
    """Read expiry from credentials already used by a successful worker call."""
    try:
        resolved = session.get_credentials()
        expiration = getattr(resolved, "expiry_time", None)
        if expiration is None:
            expiration = getattr(resolved, "_expiry_time", None)
        if not isinstance(expiration, datetime) or expiration.utcoffset() is None:
            expiration = None
        method = getattr(resolved, "method", "")
        return {"method": method if isinstance(method, str) else "", "expiration": expiration}
    except Exception as error:
        logger.debug("Credential display metadata unavailable (%s)", type(error).__name__)
        return {"method": "", "expiration": None}


def create_session(profile=default_profile, region=default_region, *, aws_bin=None):
    """Create and return a new boto3 Session for the given profile and region.

    Returns None (and prints the error) if credentials are unavailable.
    """
    try:
        session = botocore.session.Session(profile=profile)
        selected = session.profile or "default"
        if uses_login_profile(session, selected) and not native_login_available():
            if region:
                session.set_config_variable("region", region)
            session.register_component(
                "credential_provider",
                CredentialResolver([CliLoginProvider(selected, region, aws_bin or "aws")]),
            )
            return boto3.Session(botocore_session=session)
        return boto3.Session(profile_name=profile, region_name=region)
    except (NoCredentialsError, ClientError) as e:
        print(f"Error: {e}")
        return None
