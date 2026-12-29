"""Optional upload of finished reports to a private S3 bucket."""

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from botocore.exceptions import ClientError

from src.aws_client import AWS_ERRORS, describe_error, error_code
from src.config import Settings
from src.widget_loader import slugify

logger = logging.getLogger(__name__)

CONTENT_TYPES = {
    ".png": "image/png",
    ".html": "text/html; charset=utf-8",
    ".pdf": "application/pdf",
}
MARKER_NAME = "_complete"


def run_prefix(settings: Settings, run_id: str, window_end: datetime) -> str:
    """Return ``prefix/environment/year/month/day/run-id/``."""
    day = window_end.astimezone(timezone.utc)
    parts = [part for part in settings.prefix.split("/") if part]
    parts += [slugify(settings.environment), f"{day:%Y}", f"{day:%m}", f"{day:%d}", slugify(run_id)]
    return "/".join(parts) + "/"


def _encryption(settings: Settings) -> dict[str, str]:
    if settings.kms_key_id:
        return {"ServerSideEncryption": "aws:kms", "SSEKMSKeyId": settings.kms_key_id}
    return {"ServerSideEncryption": "AES256"}


def upload_files(
    client: Any, files: list[Path], settings: Settings, prefix: str
) -> tuple[dict[str, str], list[str]]:
    """Upload every file. Returns ({file name: key}, [error, ...])."""
    uploaded: dict[str, str] = {}
    errors: list[str] = []
    for path in files:
        key = prefix + path.name
        try:
            client.put_object(
                Bucket=settings.bucket_name,
                Key=key,
                Body=path.read_bytes(),
                ContentType=CONTENT_TYPES[path.suffix],
                **_encryption(settings),
            )
        except AWS_ERRORS as error:
            errors.append(f"S3 upload of {path.name} failed: {describe_error(error)}")
            logger.error(errors[-1])
        else:
            uploaded[path.name] = key
    logger.info("uploaded %d of %d file(s) to S3", len(uploaded), len(files))
    return uploaded, errors


def presign_reports(client: Any, uploaded: dict[str, str], settings: Settings) -> dict[str, str]:
    """Create short-lived links for the HTML and PDF reports. Never log the result."""
    return {
        name: client.generate_presigned_url(
            "get_object",
            Params={"Bucket": settings.bucket_name, "Key": key},
            ExpiresIn=settings.presigned_url_expiry_seconds,
        )
        for name, key in uploaded.items()
        if name.endswith((".html", ".pdf"))
    }


def is_run_complete(client: Any, settings: Settings, prefix: str) -> bool:
    """True when an earlier invocation already delivered this scheduled run."""
    try:
        client.head_object(Bucket=settings.bucket_name, Key=prefix + MARKER_NAME)
    except ClientError as error:
        if error_code(error) in ("404", "NoSuchKey", "NotFound"):
            return False
        raise
    return True


def mark_run_complete(client: Any, settings: Settings, prefix: str) -> None:
    client.put_object(
        Bucket=settings.bucket_name,
        Key=prefix + MARKER_NAME,
        Body=b"",
        **_encryption(settings),
    )
