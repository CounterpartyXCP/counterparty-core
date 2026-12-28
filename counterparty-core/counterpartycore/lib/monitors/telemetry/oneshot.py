import logging
import threading

from counterpartycore.lib import config
from counterpartycore.lib.monitors.telemetry.clients.heartbeat import TelemetryClientHeartbeat
from counterpartycore.lib.monitors.telemetry.collectors.heartbeat import (
    TelemetryCollectorHeartbeat,
)
from counterpartycore.lib.utils.database import LedgerDBConnectionPool
from counterpartycore.lib.utils.helpers import SingletonMeta

logger = logging.getLogger(config.LOGGER_NAME)


class TelemetryOneShot(metaclass=SingletonMeta):
    def __init__(self):
        logger.debug("Initializing TelemetryOneShot")
        self.client = TelemetryClientHeartbeat()
        self._worker = None

    def send(self, data):
        self.client.send(data)

    def _send_async(self, data):
        try:
            self.send(data)
        except Exception as e:  # pylint: disable=broad-except
            logger.debug("Telemetry heartbeat skipped: %s", e)

    def _dispatch(self, data):
        # Single flight: while a heartbeat is still in flight, drop the new one
        # rather than piling up threads behind a slow or unreachable server.
        # Nothing to release afterwards, so a thread that fails to start
        # cannot disable telemetry for the rest of the process.
        if self._worker is not None and self._worker.is_alive():
            logger.debug("Telemetry heartbeat skipped: previous heartbeat still in flight")
            return
        self._worker = threading.Thread(
            target=self._send_async,
            args=(data,),
            name="TelemetryHeartbeat",
            daemon=True,
        )
        self._worker.start()

    def submit(self):
        try:
            with LedgerDBConnectionPool().connection() as ledger_db:
                collector = TelemetryCollectorHeartbeat(db=ledger_db)
                data = collector.collect()
                collector.close()
            if data:
                self._dispatch(data)
        except Exception as e:  # pylint: disable=broad-except
            logger.debug("Telemetry collection skipped: %s", e)
