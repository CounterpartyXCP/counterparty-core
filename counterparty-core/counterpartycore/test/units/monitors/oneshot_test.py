import threading
from unittest.mock import MagicMock, Mock, patch

from counterpartycore.lib.monitors.telemetry.oneshot import TelemetryOneShot

ONESHOT = "counterpartycore.lib.monitors.telemetry.oneshot"


def _fresh_oneshot():
    TelemetryOneShot._instances.pop(TelemetryOneShot, None)
    return TelemetryOneShot()


def _mock_ledger_db(mock_pool_cls):
    mock_ctx = MagicMock()
    mock_ctx.__enter__.return_value = MagicMock()
    mock_pool_cls.return_value.connection.return_value = mock_ctx


def test_telemetry_oneshot_init_and_send():
    with patch(f"{ONESHOT}.TelemetryClientHeartbeat") as mock_client_cls:
        mock_client = Mock()
        mock_client_cls.return_value = mock_client
        oneshot = _fresh_oneshot()
        assert isinstance(oneshot, TelemetryOneShot)
        payload = {"network": "MAINNET"}
        oneshot.send(payload)
        mock_client.send.assert_called_once_with(payload)


def test_telemetry_oneshot_submit_nonblocking_and_singleflight():
    with (
        patch(f"{ONESHOT}.LedgerDBConnectionPool") as mock_pool_cls,
        patch(f"{ONESHOT}.TelemetryCollectorHeartbeat") as mock_collector_cls,
        patch(f"{ONESHOT}.TelemetryClientHeartbeat"),
    ):
        _mock_ledger_db(mock_pool_cls)
        payload = {"block_index": 926150}
        mock_collector = mock_collector_cls.return_value
        mock_collector.collect.return_value = payload

        oneshot = _fresh_oneshot()
        release_send = threading.Event()
        sent = []

        def slow_send(data):
            sent.append(data)
            release_send.wait(timeout=2.0)

        oneshot.send = slow_send
        oneshot.submit()
        first_worker = oneshot._worker
        # A second submit while the first request is in flight must not spawn a thread.
        oneshot.submit()
        assert oneshot._worker is first_worker
        release_send.set()
        first_worker.join(timeout=2.0)
        assert not first_worker.is_alive()
        assert sent == [payload]
        mock_collector.close.assert_called()

        # Once the previous heartbeat is done, the next one goes out.
        oneshot.submit()
        oneshot._worker.join(timeout=2.0)
        assert sent == [payload, payload]


def test_telemetry_oneshot_thread_start_failure_does_not_block_next_heartbeat():
    with (
        patch(f"{ONESHOT}.LedgerDBConnectionPool") as mock_pool_cls,
        patch(f"{ONESHOT}.TelemetryCollectorHeartbeat") as mock_collector_cls,
        patch(f"{ONESHOT}.TelemetryClientHeartbeat"),
    ):
        _mock_ledger_db(mock_pool_cls)
        mock_collector_cls.return_value.collect.return_value = {"block_index": 926150}
        oneshot = _fresh_oneshot()

        with patch.object(
            threading.Thread, "start", side_effect=RuntimeError("can't start new thread")
        ):
            oneshot.submit()  # must not raise
        oneshot.client.send.assert_not_called()

        oneshot.submit()
        oneshot._worker.join(timeout=2.0)
        oneshot.client.send.assert_called_once_with({"block_index": 926150})


def test_telemetry_oneshot_swallows_send_and_db_errors_without_sentry():
    with (
        patch(f"{ONESHOT}.TelemetryClientHeartbeat"),
        patch(f"{ONESHOT}.LedgerDBConnectionPool") as mock_pool_cls,
    ):
        oneshot = _fresh_oneshot()
        oneshot.client.send.side_effect = RuntimeError("network timeout")
        oneshot._send_async({"block_index": 926150})  # must not raise

        mock_pool_cls.return_value.connection.side_effect = RuntimeError("db busy")
        oneshot.client.send.reset_mock()
        oneshot.submit()  # must not raise
        assert oneshot._worker is None
        oneshot.client.send.assert_not_called()
