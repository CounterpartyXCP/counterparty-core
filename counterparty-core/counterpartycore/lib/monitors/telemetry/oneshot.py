import logging
import threading

from counterpartycore.lib import config
from counterpartycore.lib.monitors.telemetry.clients.influxdb import TelemetryClientInfluxDB
from counterpartycore.lib.monitors.telemetry.collectors.influxdb import (
    TelemetryCollectorInfluxDB,
)
from counterpartycore.lib.utils.database import LedgerDBConnectionPool
from counterpartycore.lib.utils.helpers import SingletonMeta

logger = logging.getLogger(config.LOGGER_NAME)


class TelemetryOneShot(metaclass=SingletonMeta):
    def __init__(self):
        logger.debug("Initializing TelemetryOneShot")
        self.client = TelemetryClientInfluxDB()
        self._inflight = threading.Lock()

    def send(self, data):
        self.client.send(data)

    def _send_async(self, data):
        try:
            self.send(data)
        except Exception as e:  # pylint: disable=broad-except
            logger.debug("Telemetry heartbeat skipped: %s", e)
        finally:
            self._inflight.release()

    def submit(self):
        try:
            with LedgerDBConnectionPool().connection() as ledger_db:
                collector = TelemetryCollectorInfluxDB(db=ledger_db)
                data = collector.collect()
                collector.close()
            if data and self._inflight.acquire(blocking=False):
                worker = threading.Thread(
                    target=self._send_async,
                    args=(data,),
                    name="TelemetryHeartbeat",
                    daemon=True,
                )
                worker.start()
        except Exception as e:  # pylint: disable=broad-except
            logger.debug("Telemetry collection skipped: %s", e)
