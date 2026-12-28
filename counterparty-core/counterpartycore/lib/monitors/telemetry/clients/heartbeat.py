import gzip
import json

import requests
from counterpartycore.lib import config
from counterpartycore.lib.monitors.telemetry.util import ID

from .interface import TelemetryClientI


class TelemetryClientHeartbeat(TelemetryClientI):
    """Posts a node heartbeat to the telemetry server as gzipped JSON over HTTPS."""

    def __init__(self):
        self.__id = ID().id
        self.__session = requests.Session()

    def send(self, data):
        payload = {"id": self.__id, **data}
        body = gzip.compress(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        response = self.__session.post(
            f"{config.TELEMETRY_URL.rstrip('/')}/v1/heartbeat",
            data=body,
            headers={
                "Authorization": f"Token {config.TELEMETRY_TOKEN}",
                "Content-Type": "application/json",
                "Content-Encoding": "gzip",
            },
            timeout=config.TELEMETRY_TIMEOUT,
        )
        response.raise_for_status()
