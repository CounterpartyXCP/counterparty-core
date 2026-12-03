from counterpartycore.lib.monitors.telemetry.collectors.base import TelemetryCollectorBase

HEARTBEAT_FIELDS = (
    "network",
    "platform",
    "force_enabled",
    "dockerized",
    "version",
    "uptime",
    "block_hash",
    "block_index",
    "ledger_hash",
    "txlist_hash",
    "messages_hash",
)


class TelemetryCollectorInfluxDB(TelemetryCollectorBase):
    def collect(self):
        raw = super().collect()
        if raw is None:
            return None

        data = raw | raw["last_block"]
        data["__influxdb"] = {
            "tags": [],
            "fields": list(HEARTBEAT_FIELDS),
        }
        return data
