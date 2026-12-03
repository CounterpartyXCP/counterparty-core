import gzip
import json

import requests
from counterpartycore.lib import config
from counterpartycore.lib.monitors.telemetry.util import ID

from .interface import TelemetryClientI


class TelemetryClientInfluxDB(TelemetryClientI):
    def __init__(self):
        self.__id = ID().id
        self.__session = requests.Session()

    def send(self, data):
        assert data["__influxdb"]

        tags = data["__influxdb"]["tags"]
        fields = data["__influxdb"]["fields"]

        payload = {"id": self.__id}
        for key in [*tags, *fields]:
            if key in data:
                payload[key] = data[key]

        body = gzip.compress(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        endpoint = f"{config.INFLUX_DB_URL.rstrip('/')}/v1/heartbeat"
        timeout = getattr(config, "TELEMETRY_TIMEOUT", 3.0)
        response = self.__session.post(
            endpoint,
            data=body,
            headers={
                "Authorization": f"Token {config.INFLUX_DB_TOKEN}",
                "Content-Type": "application/json",
                "Content-Encoding": "gzip",
            },
            timeout=timeout,
        )
        response.raise_for_status()
