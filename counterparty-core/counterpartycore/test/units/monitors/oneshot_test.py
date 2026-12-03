import threading
from unittest.mock import MagicMock, Mock, patch

from counterpartycore.lib.monitors.telemetry.oneshot import TelemetryOneShot


def _fresh_oneshot():
    TelemetryOneShot._instances.pop(TelemetryOneShot, None)
    return TelemetryOneShot()


def test_telemetry_oneshot_init_and_send():
    with patch(
        "counterpartycore.lib.monitors.telemetry.oneshot.TelemetryClientInfluxDB"
    ) as mock_client_cls:
        mock_client = Mock()
        mock_client_cls.return_value = mock_client
        oneshot = _fresh_oneshot()
        assert isinstance(oneshot, TelemetryOneShot)
        payload = {"network": "MAINNET", "__influxdb": {"tags": [], "fields": ["network"]}}
        oneshot.send(payload)
        mock_client.send.assert_called_once_with(payload)


def test_telemetry_oneshot_submit_nonblocking_and_singleflight():
    with (
        patch(
            "counterpartycore.lib.monitors.telemetry.oneshot.LedgerDBConnectionPool"
        ) as mock_pool_cls,
        patch(
            "counterpartycore.lib.monitors.telemetry.oneshot.TelemetryCollectorInfluxDB"
        ) as mock_collector_cls,
        patch("counterpartycore.lib.monitors.telemetry.oneshot.TelemetryClientInfluxDB"),
    ):
        mock_db = MagicMock()
        mock_ctx = MagicMock()
        mock_ctx.__enter__.return_value = mock_db
        mock_pool_cls.return_value.connection.return_value = mock_ctx

        payload = {"block_index": 926150, "__influxdb": {"tags": [], "fields": ["block_index"]}}
        mock_collector = mock_collector_cls.return_value
        mock_collector.collect.return_value = payload

        oneshot = _fresh_oneshot()
        done = threading.Event()
        release_send = threading.Event()
        sent = []

        def slow_send(data):
            sent.append(data)
            release_send.wait(timeout=2.0)
            done.set()

        oneshot.send = slow_send
        oneshot.submit()
        # Second submit while first HTTP request is in flight must not spawn a second thread
        oneshot.submit()
        release_send.set()
        assert done.wait(timeout=2.0)
        assert sent == [payload]
        mock_collector.close.assert_called()


def test_telemetry_oneshot_swallows_send_and_db_errors_without_sentry():
    with patch("counterpartycore.lib.monitors.telemetry.oneshot.TelemetryClientInfluxDB"):
        oneshot = _fresh_oneshot()
        oneshot.client.send.side_effect = RuntimeError("network timeout")
        oneshot._inflight.acquire()
        # Must swallow exception cleanly and release the inflight lock
        oneshot._send_async({"__influxdb": {"tags": [], "fields": []}})
        assert not oneshot._inflight.locked()

    with patch(
        "counterpartycore.lib.monitors.telemetry.oneshot.LedgerDBConnectionPool"
    ) as mock_pool_cls:
        mock_pool_cls.return_value.connection.side_effect = RuntimeError("db busy")
        oneshot.submit()
