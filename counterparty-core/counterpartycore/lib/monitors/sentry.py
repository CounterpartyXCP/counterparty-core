import logging
import os
from urllib.parse import urlsplit

import sentry_sdk
from sentry_sdk.integrations.argv import ArgvIntegration

from counterpartycore.lib import config
from counterpartycore.lib.monitors.telemetry.collectors.base import TelemetryCollectorBase
from counterpartycore.lib.utils import database, helpers

logger = logging.getLogger(config.LOGGER_NAME)

environment = os.environ.get("SENTRY_ENVIRONMENT", "development")
release = os.environ.get("SENTRY_RELEASE", config.__version__)


def before_send(event, _hint):
    db = database.get_connection(read_only=True)
    data = TelemetryCollectorBase(db).collect()
    db.close()

    event["tags"] = event.get("tags", [])

    event["tags"].append(["core_version", data["version"]])
    event["tags"].append(["docker", data["dockerized"]])
    event["tags"].append(["network", data["network"]])
    event["tags"].append(["force_enabled", data["force_enabled"]])
    event["tags"].append(["current_commit", config.CURRENT_COMMIT])

    event["extra"] = event.get("extra", {})
    event["extra"]["last_block"] = data["last_block"]

    return event


def before_send_transaction(event, _hint):
    if event.get("transaction") == "RedirectToRpcV1":
        return None
    return event


def before_breadcrumb(crumb, _hint):
    # The SDK records the URL of every HTTP request, and the path of the Slack
    # webhook URL is a secret.
    webhook_path = urlsplit(os.environ.get("SLACK_HOOK", "")).path.strip("/")
    if webhook_path and webhook_path in str(crumb.get("data")):
        return None
    return crumb


def init():
    dsn = os.environ.get("SENTRY_DSN")
    # No-op if SENTRY_DSN is not set
    if not dsn:
        return

    sample_rate = float(os.environ.get("SENTRY_SAMPLE_RATE", "0.01"))

    logger.info(
        "Initializing Sentry with %s and sample rate of %s...",
        helpers.clean_url_for_log(dsn),
        sample_rate,
    )

    sentry_sdk.init(
        dsn=dsn,
        environment=environment,
        release=release,
        traces_sample_rate=sample_rate,
        before_send=before_send,
        before_send_transaction=before_send_transaction,
        before_breadcrumb=before_breadcrumb,
        # It sends the command line, which may contain `--backend-password`.
        disabled_integrations=[ArgvIntegration()],
        # The frames of a stack trace hold the RPC password (command-line
        # arguments, `auth`, HTTP headers), which the default scrubber misses
        # when it is nested in another object.
        include_local_variables=False,
    )
