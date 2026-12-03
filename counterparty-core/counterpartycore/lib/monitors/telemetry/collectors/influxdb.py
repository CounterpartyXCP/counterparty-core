from counterpartycore.lib.monitors.telemetry.collectors.base import TelemetryCollectorBase

ALLOWED_FIELDS = (
    "network",
    "version",
    "block_index",
    "block_hash",
    "ledger_hash",
)


class TelemetryCollectorInfluxDB(TelemetryCollectorBase):
    def collect(self):
        raw = super().collect()
        if raw is None:
            return None

        merged = raw | raw["last_block"]
        data = {field: merged[field] for field in ALLOWED_FIELDS if field in merged}
        data["__influxdb"] = {
            "tags": [],
            "fields": list(ALLOWED_FIELDS),
        }
        return data
