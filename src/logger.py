"""Logging setup shared by the CLI and the Lambda function."""

import logging
import time

LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


def setup_logging(level: str = "INFO") -> None:
    """Send timestamped (UTC) log lines to stderr, or to Lambda's existing handler."""
    root = logging.getLogger()
    if not root.handlers:
        handler = logging.StreamHandler()
        formatter = logging.Formatter(_FORMAT, datefmt="%Y-%m-%dT%H:%M:%SZ")
        formatter.converter = time.gmtime
        handler.setFormatter(formatter)
        root.addHandler(handler)
    root.setLevel(level)

    # At DEBUG these libraries log request headers and bodies, which can include
    # signatures and session tokens. Keep them quiet whatever level we run at.
    for name in ("boto3", "botocore", "s3transfer", "urllib3", "PIL"):
        logging.getLogger(name).setLevel(logging.WARNING)
