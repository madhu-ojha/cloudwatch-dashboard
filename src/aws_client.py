"""Boto3 clients and readable descriptions of AWS errors."""

import os
import re
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    CredentialRetrievalError,
    NoCredentialsError,
    PartialCredentialsError,
    ProfileNotFound,
    SSOError,
    TokenRetrievalError,
)

from src.config import ConfigError, Settings

AWS_ERRORS = (BotoCoreError, ClientError)
_CREDENTIAL_ERRORS = (
    NoCredentialsError,
    PartialCredentialsError,
    CredentialRetrievalError,
    SSOError,
    TokenRetrievalError,
)
# These concern the caller or the Region, not one widget. A valid key also gets the
# first two in an opt-in Region that the account has not enabled.
_REJECTED_IDENTITY_CODES = {
    "UnrecognizedClientException",
    "InvalidClientTokenId",
    "ExpiredToken",
    "ExpiredTokenException",
    "SignatureDoesNotMatch",
    "MissingAuthenticationToken",
    "AuthFailure",
}
_ACCOUNT_ID = re.compile(r"(?<!\d)\d{12}(?!\d)")


class AwsAuthError(RuntimeError):
    """No usable AWS credentials were found."""


class AwsClients:
    """Creates clients through the default credential chain and reuses them.

    The chain covers environment variables, shared profiles, IAM Identity Center
    and IAM roles, so the same code runs on a laptop and in Lambda.
    """

    def __init__(self, settings: Settings) -> None:
        try:
            self._session = boto3.Session(profile_name=settings.profile)
        except ProfileNotFound as error:
            raise ConfigError(str(error)) from error
        self.default_region = self._session.region_name or os.environ.get("AWS_REGION")
        # "standard" mode retries throttling, 5xx and connection errors with
        # exponential backoff and jitter.
        self._config = Config(
            retries={"mode": "standard", "total_max_attempts": settings.max_attempts},
            connect_timeout=10,
            read_timeout=30,
        )
        self._s3_config = self._config.merge(Config(signature_version="s3v4"))
        self._cache: dict[tuple[str, str | None], Any] = {}

    def client(self, service: str, region: str | None = None) -> Any:
        key = (service, region or self.default_region)
        if key not in self._cache:
            config = self._s3_config if service == "s3" else self._config
            self._cache[key] = self._session.client(service, region_name=key[1], config=config)
        return self._cache[key]


def error_code(error: Exception) -> str:
    if isinstance(error, ClientError):
        return error.response.get("Error", {}).get("Code", "")
    return ""


def is_missing_credentials(error: Exception) -> bool:
    return isinstance(error, _CREDENTIAL_ERRORS)


def is_rejected_identity(error: Exception) -> bool:
    return error_code(error) in _REJECTED_IDENTITY_CODES


def describe_error(error: Exception) -> str:
    """One line for logs and reports, with AWS account IDs masked."""
    if isinstance(error, ClientError):
        details = error.response.get("Error", {})
        text = f"{details.get('Code', 'Unknown')}: {details.get('Message', 'no message')}"
    else:
        text = str(error) or type(error).__name__
    return _ACCOUNT_ID.sub("************", " ".join(text.split()))
