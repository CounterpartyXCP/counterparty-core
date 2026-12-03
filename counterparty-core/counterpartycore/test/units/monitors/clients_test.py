import gzip
import json
from unittest.mock import Mock, patch

import pytest
from counterpartycore.lib.monitors.telemetry.clients.influxdb import TelemetryClientInfluxDB
from counterpartycore.lib.monitors.telemetry.clients.interface import TelemetryClientI
from counterpartycore.lib.monitors.telemetry.clients.local import TelemetryClientLocal


def test_telemetry_client_interface():
    client = TelemetryClientI()
    with pytest.raises(NotImplementedError):
        client.send({})


def test_telemetry_client_local():
    client = TelemetryClientLocal()
    mock_logger = Mock()
    client.logger = mock_logger

    test_data = {"test": "data"}
    client.send(test_data)
    mock_logger.info.assert_called_once_with(test_data)


def test_telemetry_client_influxdb():
    with (
        patch("requests.Session") as mock_session_cls,
        patch("counterpartycore.lib.monitors.telemetry.clients.influxdb.ID") as mock_id_cls,
        patch("counterpartycore.lib.config.INFLUX_DB_URL", "https://telemetry.counterparty.io"),
        patch("counterpartycore.lib.config.INFLUX_DB_TOKEN", "token123"),  # noqa: S106
        patch("counterpartycore.lib.config.TELEMETRY_TIMEOUT", 3.0),
    ):
        mock_session = Mock()
        mock_response = Mock()
        mock_session.post.return_value = mock_response
        mock_session_cls.return_value = mock_session

        mock_id_instance = Mock()
        mock_id_instance.id = "node-uuid-1234"
        mock_id_cls.return_value = mock_id_instance

        client = TelemetryClientInfluxDB()
        test_data = {
            "__influxdb": {
                "tags": [],
                "fields": ["network", "version", "block_index"],
            },
            "network": "MAINNET",
            "version": "11.6.0",
            "block_index": 926150,
            "platform": "Linux",
        }
        client.send(test_data)

        mock_session.post.assert_called_once()
        call_args, call_kwargs = mock_session.post.call_args
        assert call_args[0] == "https://telemetry.counterparty.io/v1/heartbeat"
        assert call_kwargs["timeout"] == 3.0
        assert call_kwargs["headers"] == {
            "Authorization": "Token token123",
            "Content-Type": "application/json",
            "Content-Encoding": "gzip",
        }
        decoded = json.loads(gzip.decompress(call_kwargs["data"]).decode("utf-8"))
        assert decoded == {
            "id": "node-uuid-1234",
            "network": "MAINNET",
            "version": "11.6.0",
            "block_index": 926150,
        }
        mock_response.raise_for_status.assert_called_once()
