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


class TelemetryCollectorHeartbeat(TelemetryCollectorBase):
    """Collects the fields of a node heartbeat, and nothing else."""

    def collect(self):
        raw = super().collect()
        if raw is None:
            return None

        data = raw | raw["last_block"]
        return {field: data[field] for field in HEARTBEAT_FIELDS if field in data}
