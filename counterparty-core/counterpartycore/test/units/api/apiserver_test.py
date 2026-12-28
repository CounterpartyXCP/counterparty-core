import functools
import inspect
import json
import os
import threading
import time
from unittest.mock import Mock, call, patch
from urllib.parse import parse_qsl, urlsplit

import pytest
from counterpartycore.lib import config, exceptions, ledger
from counterpartycore.lib.api import (
    apiserver,
    apiwatcher,
    blockcache,
    compose,
    composer,
    parsedevents,
    queries,
)
from counterpartycore.lib.api.routes import ALL_ROUTES, ROUTES, get_routes
from counterpartycore.lib.messages import dispense, dividend, sweep
from counterpartycore.lib.parser import blocks
from counterpartycore.lib.utils import hashcodec, helpers, protocolstatus
from counterpartycore.lib.utils.database import LedgerDBConnectionPool, StateDBConnectionPool
from counterpartycore.test.mocks.counterpartydbs import ProtocolChangesDisabled


def test_parent_process_checker_stops_wsgi_inside_the_shared_budget():
    """The checker is the shutdown trigger on the usual path, so it must arm and
    spend the same budget the `finally` block later draws from -- not its own."""
    budget = helpers.ShutdownBudget(total=8)
    stop_event = threading.Event()
    wsgi_server = Mock()
    stop_event.set()

    checker = apiserver.ParentProcessChecker(wsgi_server, stop_event, os.getpid(), budget)
    checker.run()

    deadline = wsgi_server.stop.call_args.kwargs["deadline"]
    assert deadline is not None
    assert deadline <= budget.arm()
    # The budget was armed by the checker, not left for the finally block to start over.
    assert budget.arm() - time.monotonic() < 8


def test_parent_process_checker_wakes_on_stop_event_without_waiting_out_the_poll():
    """`stop_event` is set before the parent signals; sleeping through the poll
    interval instead of waiting on it spends a second of the ten-second budget
    doing nothing."""
    budget = helpers.ShutdownBudget(total=8)
    stop_event = threading.Event()
    wsgi_server = Mock()

    checker = apiserver.ParentProcessChecker(wsgi_server, stop_event, os.getpid(), budget)
    checker.start()
    try:
        started_at = time.monotonic()
        stop_event.set()
        checker.join(timeout=5)
        elapsed = time.monotonic() - started_at
    finally:
        stop_event.set()

    assert not checker.is_alive()
    assert elapsed < 0.5
    wsgi_server.stop.assert_called_once()


def test_api_server_stop_waits_for_graceful_exit():
    server = apiserver.APIServer(Mock(), Mock())
    server.process = Mock()
    server.process.pid = 123
    server.process.is_alive.side_effect = [True, False, False]

    with patch.object(apiserver.os, "kill") as kill:
        server.stop()

    kill.assert_called_once_with(123, apiserver.signal.SIGTERM)
    server.process.join.assert_called_once_with(timeout=10)
    server.process.kill.assert_not_called()


def test_api_server_stop_has_bounded_forced_kill():
    server = apiserver.APIServer(Mock(), Mock())
    server.process = Mock()
    server.process.pid = 123
    server.process.is_alive.side_effect = [True, True, False]

    with patch.object(apiserver.os, "kill"):
        server.stop()

    assert server.process.join.call_args_list == [call(timeout=10), call(timeout=5)]
    server.process.kill.assert_called_once_with()


def test_api_server_stop_reports_process_that_survives_kill():
    server = apiserver.APIServer(Mock(), Mock())
    server.process = Mock()
    server.process.pid = 123
    server.process.is_alive.side_effect = [True, True, True]

    with patch.object(apiserver.os, "kill"), patch.object(apiserver.logger, "critical") as critical:
        server.stop()

    critical.assert_called_once()


def test_apiserver_root(apiv2_client, current_block_index):
    response = apiv2_client.get("/v2")
    assert response.status_code == 200
    assert response.json == {
        "result": {
            "server_ready": True,
            "network": "regtest",
            "version": config.VERSION_STRING,
            "backend_height": ledger.currentstate.CurrentState().current_backend_height(),
            "counterparty_height": current_block_index,
            "ledger_state": "Starting",
            "documentation": "https://apidocs.counterparty.io/",
            "routes": "http://localhost/v2/routes",
            "openapi": "https://raw.githubusercontent.com/CounterpartyXCP/counterparty-core/refs/heads/master/openapi.json",
            "current_commit": helpers.get_current_commit_hash(),
            "protocol_status": protocolstatus.summary(),
        }
    }


def test_apiserver_openapi_spec(apiv2_client):
    response = apiv2_client.get("/v2/openapi.json")
    assert response.status_code == 200
    assert response.content_type.startswith("application/json")
    spec = response.json
    assert spec["openapi"].startswith("3.1")
    assert spec["info"]["title"] == "Counterparty Core API"
    assert spec["info"]["version"] == config.VERSION_STRING
    assert "/v2/blocks" in spec["paths"]
    # examples must contain no regtest data. Assert on a count (int == int) rather
    # than `"bcrt1" not in json.dumps(spec)`: on failure the latter makes pytest run
    # difflib over the ~800 KB spec string, which effectively hangs the whole suite.
    # If this fails, regenerate the doc and run genapidoc.convert_doc_to_mainnet().
    assert json.dumps(spec).count("bcrt1") == 0, (
        "openapi.json contains regtest (bcrt1) data; scrub it with "
        "genapidoc.convert_doc_to_mainnet()"
    )


def test_openapi_file_is_available_to_the_running_package():
    assert os.path.isfile(apiserver.OPENAPI_FILEPATH)
    assert apiserver.OPENAPI_FILEPATH.endswith("openapi.json")


def test_openapi_documents_the_composition_conflict():
    """Regression for #3507.

    `_compose_with_pending_asset_guard` raises `ComposeConflictError`, which
    `handle_route` turns into a 409. The generator only ever sees the happy
    path, so the declaration comes from `genapidoc.ERROR_RESPONSES`; without
    it the contract advertised only 200 and schema-driven clients had no way
    to discover the response.
    """
    with open(apiserver.OPENAPI_FILEPATH, "r", encoding="utf-8") as f:
        spec = json.load(f)

    guarded = {
        "compose_issuance": "/v2/addresses/{address}/compose/issuance",
        "compose_fairminter": "/v2/addresses/{address}/compose/fairminter",
    }
    declared = set()
    for path, operations in spec["paths"].items():
        for operation in operations.values():
            if "409" in operation.get("responses", {}):
                declared.add(operation["operationId"])
                assert path == guarded[operation["operationId"]]
                schema = operation["responses"]["409"]["content"]["application/json"]["schema"]
                assert schema["required"] == ["error"]
                assert schema["properties"]["error"] == {"type": "string"}

    # Exactly the guarded operations: `compose_fairmint` and the other compose
    # routes do not call the guard and must not advertise a 409.
    assert declared == set(guarded)


def test_compose_conflict_guard_callers_are_documented():
    """The 409 declarations are keyed by handler name; keep them in step with
    the handlers that can actually raise the conflict."""
    source = inspect.getsource(compose)
    callers = set()
    current = None
    for line in source.splitlines():
        stripped = line.strip()
        if stripped.startswith("def "):
            current = stripped[len("def ") :].split("(")[0]
        if "_compose_with_pending_asset_guard(" in stripped and not stripped.startswith("def "):
            callers.add(current)
    assert callers == {"compose_issuance", "compose_fairminter"}


def test_openapi_prefers_the_packaged_resource(monkeypatch, tmp_path):
    package_root = tmp_path / "counterpartycore"
    package_root.mkdir()
    packaged_spec = package_root / "openapi.json"
    packaged_spec.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(apiserver.resources, "files", lambda _package: package_root)

    assert apiserver.get_openapi_filepath() == os.fspath(packaged_spec)


def _sort_arg(route):
    return next((arg for arg in ROUTES[route]["args"] if arg["name"] == "sort"), None)


def test_routes_document_sort_fields():
    orders_sort_arg = _sort_arg("/v2/orders")

    assert orders_sort_arg["supported_values"] == [
        "block_index",
        "give_asset",
        "give_quantity",
        "get_asset",
        "get_quantity",
        "expiration",
        "give_price",
        "get_price",
    ]
    assert "Sortable fields:" in orders_sort_arg["description"]


def test_routes_document_sort_fields_match_query_table():
    # Routes whose query table differs from their route category must document
    # the fields of the table actually queried, not the category's fields.
    cases = {
        "/v2/order_matches": [
            "block_index",
            "forward_asset",
            "forward_quantity",
            "backward_asset",
            "backward_quantity",
            "match_expire_index",
        ],
        "/v2/dispenses": [
            "block_index",
            "asset",
            "dispense_quantity",
            "btc_amount",
        ],
        "/v2/pool_matches": [
            "block_index",
            "forward_quantity",
            "backward_quantity",
        ],
        # Previously undocumented: category "assets" is not a sort table key.
        "/v2/issuances": [
            "block_index",
            "asset",
            "asset_longname",
            "quantity",
            "fee_paid",
        ],
    }
    for route, expected in cases.items():
        sort_arg = _sort_arg(route)
        assert sort_arg is not None, route
        assert sort_arg["supported_values"] == expected, route
        assert "Sortable fields:" in sort_arg["description"], route


def test_routes_do_not_expose_unsupported_sort():
    # get_balances_by_addresses builds its own SQL and cannot honour `sort`
    # (its result is grouped/aggregated), so the route must not expose it at all.
    assert _sort_arg("/v2/addresses/balances") is None
    # The address-history sends routes resolve each address OR branch through
    # its own index and take a bounded top-K slice per branch. An arbitrary
    # global sort cannot be bounded that way, so `sort` is not offered: a
    # documented-but-always-rejected parameter would make the spec lie.
    assert _sort_arg("/v2/addresses/<address>/sends") is None
    assert _sort_arg("/v2/addresses/<address>/sends/<asset>") is None


def get_route_args(route, name):
    return [arg for arg in ROUTES[route]["args"] if arg["name"] == name]


def test_routes_only_document_available_verbose_args():
    assert get_route_args("/v2/transactions", "verbose")
    assert get_route_args("/v2/orders", "verbose")

    assert not get_route_args("/v2/routes", "verbose")
    assert not get_route_args("/v2/healthz", "verbose")
    assert not get_route_args("/healthz", "verbose")
    assert not get_route_args("/v2/bitcoin/getmempoolinfo", "verbose")
    assert not get_route_args("/v2/addresses/<address>/compose/dividend/estimatexcpfees", "verbose")

    compose_verbose_args = get_route_args("/v2/addresses/<address>/compose/send", "verbose")
    assert len(compose_verbose_args) == 1
    assert compose_verbose_args[0]["category"] == "secondary"


def test_compose_attach_documents_destination_vout_as_int():
    # The API coerces a query value by the documented type, and `attach.validate()`
    # accepts an integer only.
    (arg,) = get_route_args("/v2/addresses/<address>/compose/attach", "destination_vout")
    assert arg["type"] == "int"


def test_bitcoin_utxos_route_documents_address():
    # prepare_route_args() skips unannotated arguments, so the route listed
    # neither a description nor an example for its path parameter.
    (arg,) = get_route_args("/v2/bitcoin/addresses/<address>/utxos", "address")
    assert arg["type"] == "str"
    assert arg["required"] is True
    assert arg["description"].startswith("The address to search for")


def test_routes_only_document_available_show_unconfirmed_args():
    assert get_route_args("/v2/transactions", "show_unconfirmed")
    assert get_route_args("/v2/blocks/<int:block_index>/transactions", "show_unconfirmed")

    assert not get_route_args("/v2/transactions/counts", "show_unconfirmed")
    assert not get_route_args("/v2/routes", "show_unconfirmed")


def test_api_v1_routes_gated_by_enable_api_v1(
    ledger_db, state_db, monkeypatch, current_block_index
):
    monkeypatch.setattr(
        "counterpartycore.lib.backend.bitcoind.getblockcount", lambda: current_block_index
    )
    monkeypatch.setattr("counterpartycore.lib.backend.bitcoind.get_blocks_behind", lambda: 0)

    v1_paths = {"/", "/v1/", "/api/", "/rpc/"}
    original = config.ENABLE_API_V1
    try:
        # Disabled by default: the legacy v1 proxy routes are neither listed by
        # `/v2/routes` nor registered on the Flask app (they hit the 404 handler).
        config.ENABLE_API_V1 = False
        assert not (v1_paths & set(get_routes().keys()))
        registered = {rule.rule for rule in apiserver.init_flask_app().url_map.iter_rules()}
        assert not (v1_paths & registered)

        # Explicit opt-in via `--enable-api-v1`: the v1 routes come back.
        config.ENABLE_API_V1 = True
        assert v1_paths <= set(get_routes().keys())
        registered = {rule.rule for rule in apiserver.init_flask_app().url_map.iter_rules()}
        assert v1_paths <= registered
    finally:
        config.ENABLE_API_V1 = original


def prepare_url(db, current_block_index, defaults, rawtransaction, route):
    if route in ["/v2/transactions/<tx_hash>/info", "/", "/v1/", "/api/", "/rpc/"]:
        return None
    if route.startswith("/v2/bitcoin/"):
        return None
    if "/compose/" in route:
        return None
    if "/dispenses/" in route:
        return None
    if "/quote/" in route:
        return None
    if "/pools/" in route or route == "/v2/pools":
        return None

    last_block = db.execute(
        "SELECT block_hash FROM blocks WHERE block_index = ? ORDER BY block_index DESC LIMIT 1",
        (current_block_index,),
    ).fetchone()
    last_tx = db.execute(
        "SELECT tx_hash, tx_index, block_index FROM transactions ORDER BY rowid DESC LIMIT 1"
    ).fetchone()
    utxo_with_balance = db.execute(
        "SELECT * FROM balances WHERE utxo_tx_hash IS NOT null AND quantity > 0 ORDER BY rowid DESC LIMIT 1"
    ).fetchone()
    last_dispenser = db.execute("SELECT * FROM dispensers ORDER BY rowid DESC LIMIT 1").fetchone()
    last_order = db.execute("SELECT * FROM orders ORDER BY rowid DESC LIMIT 1").fetchone()
    last_bet = db.execute("SELECT * FROM bets ORDER BY rowid DESC LIMIT 1").fetchone()
    last_dividend = db.execute("SELECT * FROM dividends ORDER BY rowid DESC LIMIT 1").fetchone()
    last_event = db.execute("SELECT * FROM messages ORDER BY rowid DESC LIMIT 1").fetchone()
    last_issuance = db.execute("SELECT * FROM issuances ORDER BY rowid DESC LIMIT 1").fetchone()
    last_sweep = db.execute("SELECT * FROM sweeps ORDER BY rowid DESC LIMIT 1").fetchone()
    last_broadcast = db.execute("SELECT * FROM broadcasts ORDER BY rowid DESC LIMIT 1").fetchone()
    last_fairminter = db.execute("SELECT * FROM fairminters ORDER BY rowid DESC LIMIT 1").fetchone()
    last_fairmint = db.execute("SELECT * FROM fairmints ORDER BY rowid DESC LIMIT 1").fetchone()

    asset, asset1, asset2 = "XCP", "XCP", "DIVISIBLE"
    datahex = "00000014000000a25be34b66000000174876e800010000000000000000000f446976697369626c65206173736574"

    url = route.replace("<int:block_index>", str(last_tx["block_index"]))
    url = url.replace("<block_hash>", last_block["block_hash"])
    url = url.replace("<order_hash>", last_order["tx_hash"])
    url = url.replace("<dispenser_hash>", last_dispenser["tx_hash"])
    url = url.replace("<bet_hash>", last_bet["tx_hash"])
    url = url.replace("<dividend_hash>", last_dividend["tx_hash"])
    url = url.replace("<int:tx_index>", str(last_tx["tx_index"]))
    url = url.replace("<int:event_index>", str(last_event["message_index"]))
    url = url.replace("<event>", str(last_event["event"]))
    url = url.replace("<asset>", asset)
    url = url.replace("<asset1>", asset1)
    url = url.replace("<asset2>", asset2)
    url = url.replace("<address>", defaults["addresses"][5])
    url = url.replace("<utxo>", utxo_with_balance["utxo"])

    if url.startswith("/v2/issuances/"):
        url = url.replace("<tx_hash>", last_issuance["tx_hash"])
    elif url.startswith("/v2/sweeps/"):
        url = url.replace("<tx_hash>", last_sweep["tx_hash"])
    elif url.startswith("/v2/broadcasts/"):
        url = url.replace("<tx_hash>", last_broadcast["tx_hash"])
    elif url.startswith("/v2/fairminters/"):
        url = url.replace("<tx_hash>", last_fairminter["tx_hash"])
    elif url.startswith("/v2/fairmints/"):
        url = url.replace("<tx_hash>", last_fairmint["tx_hash"])
    else:
        url = url.replace("<tx_hash>", last_tx["tx_hash"])

    if url == "/v2/transactions/info":
        url = url + "?rawtransaction=" + rawtransaction
    elif url == "/v2/transactions/unpack":
        url = url + "?datahex=" + datahex
    elif url in [
        "/v2/addresses/balances",
        "/v2/addresses/transactions",
        "/v2/addresses/events",
        "/v2/addresses/mempool",
    ]:
        url = url + "?addresses=" + defaults["addresses"][0]
    elif url == "/v2/utxos/withbalances":
        url = url + "?utxos=" + utxo_with_balance["utxo"]

    chr = "&" if "?" in url else "?"
    url = url + chr + "verbose=true"

    return url


def test_all_routes(
    apiv2_client, ledger_db, state_db, current_block_index, defaults, blockchain_mock
):
    # Ass some missing transactions in ledger_db
    tx = blockchain_mock.dummy_tx(ledger_db, defaults["addresses"][0])
    dividend.parse(
        ledger_db,
        tx,
        b"\x00\x00\x00\x00\x05\xf5\xe1\x00\x00\x00\x00\xa2[\xe3Kf\x00\x00\x00\x00\x00\x00\x00\x01",
    )

    tx = blockchain_mock.dummy_tx(ledger_db, defaults["addresses"][0])
    _source, _destination, data = sweep.compose(
        ledger_db, defaults["addresses"][0], defaults["addresses"][1], 1, None, False
    )
    message = data[1:]
    sweep.parse(ledger_db, tx, message)
    apiwatcher.catch_up(ledger_db, state_db)

    rawtransaction = composer.compose_transaction(
        ledger_db,
        "attach",
        {
            "source": defaults["addresses"][0],
            "asset": "XCP",
            "quantity": 10,
        },
        {"validate": False},
    )["rawtransaction"]

    routes = list(ALL_ROUTES.keys())
    for route in routes:
        url = prepare_url(ledger_db, current_block_index, defaults, rawtransaction, route)
        if url is not None:
            response = apiv2_client.get(url)
            assert response.status_code == 200
            assert "result" in response.json
            result = response.json["result"]
            assert isinstance(result, dict) or isinstance(result, list)


def test_new_get_balances_vs_old(apiv1_client, apiv2_client):
    asset = "XCP"
    url = f"/v2/assets/{asset}/balances"
    new_balances = apiv2_client.get(url).json["result"]  # noqa: S113

    old_balance = apiv1_client(
        "get_balances",
        {
            "filters": [
                {"field": "asset", "op": "==", "value": asset},
                {"field": "quantity", "op": "!=", "value": 0},
            ],
        },
    ).json["result"]

    new_balances = sorted(
        new_balances, key=lambda x: (x["address"] or x["utxo"], x["asset"], x["quantity"])
    )
    old_balance = sorted(
        old_balance, key=lambda x: (x["address"] or x["utxo"], x["asset"], x["quantity"])
    )
    assert len(new_balances) == len(old_balance)
    for new_balance, old_balance in zip(new_balances, old_balance, strict=True):  # noqa: B020
        assert new_balance["address"] == old_balance["address"]
        assert new_balance["utxo"] == old_balance["utxo"]
        assert new_balance["asset"] == old_balance["asset"]
        assert new_balance["quantity"] == old_balance["quantity"]


def test_new_get_asset_info(apiv2_client):
    url = "/v2/assets/NODIVISIBLE"
    result = apiv2_client.get(url).json["result"]

    assert result == {
        "asset": "NODIVISIBLE",
        "asset_longname": None,
        "description": "No divisible asset",
        "description_locked": False,
        "divisible": False,
        "issuer": "mn6q3dS2EnDUx3bmyWc6D4szJNVGtaR7zc",
        "locked": False,
        "first_issuance_block_index": 104,
        "last_issuance_block_index": 104,
        "asset_id": "1911882621324134",
        "owner": "mn6q3dS2EnDUx3bmyWc6D4szJNVGtaR7zc",
        "supply": 1000,
        "mime_type": "text/plain",
    }


def test_get_address_dispensers_by_source_and_origin(state_db, apiv2_client, defaults):
    source_address = defaults["addresses"][0]
    origin_address = defaults["addresses"][1]
    state_db.execute(
        "INSERT INTO assets_info (asset, divisible) VALUES (?, ?)",
        ("ORIGINAPI", False),
    )
    for tx_index, tx_hash, source, origin in [
        (9201, "f" * 64, source_address, origin_address),
        (9202, "1" * 64, origin_address, origin_address),
        (9203, "2" * 64, source_address, defaults["addresses"][2]),
    ]:
        state_db.execute(
            """
            INSERT INTO dispensers (
                tx_index, tx_hash, block_index, source, asset, give_quantity,
                escrow_quantity, satoshirate, status, give_remaining, origin,
                dispense_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                tx_index,
                tx_hash,
                tx_index,
                source,
                "ORIGINAPI",
                1,
                1,
                100,
                0,
                1,
                origin,
                0,
            ),
        )

    source_response = apiv2_client.get(
        f"/v2/addresses/{source_address}/dispensers/source?sort=block_index:asc"
    )
    origin_response = apiv2_client.get(
        f"/v2/addresses/{origin_address}/dispensers/origin?sort=block_index:asc"
    )

    assert source_response.status_code == 200
    assert origin_response.status_code == 200
    assert [row["tx_hash"] for row in source_response.json["result"]] == ["f" * 64, "2" * 64]
    assert [row["tx_hash"] for row in origin_response.json["result"]] == ["f" * 64, "1" * 64]


def test_get_asset_by_longname_case_insensitive(state_db, apiv2_client):
    """Test that asset lookup by longname is case-insensitive (uses COLLATE NOCASE)."""
    # Insert a test asset with mixed-case longname directly into state_db
    cursor = state_db.cursor()
    cursor.execute(
        """
        INSERT INTO assets_info (asset, asset_id, asset_longname, divisible, supply, description, issuer, owner, first_issuance_block_index, last_issuance_block_index)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "A12345678901234567",  # numeric asset name
            "12345678901234567",
            "PARENT.MixedCaseChild",  # mixed-case longname
            True,
            100,
            "Test subasset",
            "mn6q3dS2EnDUx3bmyWc6D4szJNVGtaR7zc",
            "mn6q3dS2EnDUx3bmyWc6D4szJNVGtaR7zc",
            100,
            100,
        ),
    )

    # Query with UPPERCASE longname - should still find the asset
    url = "/v2/assets/PARENT.MIXEDCASECHILD"
    result = apiv2_client.get(url).json["result"]

    assert result is not None, "Asset should be found with case-insensitive lookup"
    assert result["asset_longname"] == "PARENT.MixedCaseChild"
    assert result["description"] == "Test subasset"


def test_invalid_hash(apiv2_client):
    tx_hash = "65e649d58b95602b04172375dbd86783b7379e455a2bc801338d9299d10425a"
    url = f"/v2/orders/{tx_hash}/matches"
    result = apiv2_client.get(url).json
    assert (
        result["error"]
        == "Invalid transaction hash: 65e649d58b95602b04172375dbd86783b7379e455a2bc801338d9299d10425a"
    )


def test_get_dispense(ledger_db, apiv2_client, blockchain_mock, defaults, current_block_index):
    tx = blockchain_mock.dummy_tx(
        ledger_db, defaults["addresses"][0], defaults["addresses"][5], btc_amount=100
    )
    print("Parsing dispense")
    with ProtocolChangesDisabled(["multiple_dispenses"]):
        dispense.parse(ledger_db, tx)

    # ``dispenses.dispenser_tx_hash`` has been dropped from storage and
    # replaced by a ``dispenser_tx_index`` FK. Re-expose the legacy hash via a
    # ``LEFT JOIN`` against ``transactions`` so the test continues to read
    # both ``tx_hash`` (the dispense tx) and ``dispenser_tx_hash`` (the
    # dispenser tx) like before.
    dispenses = ledger_db.execute(
        """SELECT d.*, t.tx_hash AS dispenser_tx_hash
           FROM dispenses d
           LEFT JOIN transactions t ON t.tx_index = d.dispenser_tx_index
           ORDER BY d.rowid DESC LIMIT 1"""
    ).fetchone()
    url = f"/v2/dispenses/{dispenses['tx_hash']}"
    result = apiv2_client.get(url).json

    assert result["result"] == {
        "tx_index": dispenses["tx_index"],
        "dispense_index": 1,
        "tx_hash": dispenses["tx_hash"],
        "block_index": dispenses["block_index"],
        "source": defaults["addresses"][5],
        "destination": defaults["addresses"][0],
        "asset": "XCP",
        "dispense_quantity": 100,
        "dispenser_tx_hash": dispenses["dispenser_tx_hash"],
        "btc_amount": 100,
    }


def test_check_database_version(state_db, ledger_db, test_helpers, caplog, monkeypatch):
    config.UPGRADE_ACTIONS["regtest"] = {
        "10.9.1": [("refresh_state_db",), ("reparse", 100), ("rollback", 100)],
    }

    block_first = config.BLOCK_FIRST
    config.BLOCK_FIRST = ledger.blocks.last_db_index(ledger_db)
    with test_helpers.capture_log(caplog, "New database detected. Updating database version."):
        apiserver.check_database_version(state_db)
    config.BLOCK_FIRST = block_first

    config.FORCE = True
    with test_helpers.capture_log(caplog, "FORCE mode enabled. Skipping database version check."):
        apiserver.check_database_version(state_db)
    config.FORCE = False

    version_string = config.VERSION_STRING
    state_db.execute("UPDATE config SET value = '9.0.0' WHERE name = 'VERSION_STRING'")
    config.VERSION_STRING = "9.0.0"
    with test_helpers.capture_log(caplog, "State database is up to date."):
        apiserver.check_database_version(state_db)

    config.VERSION_STRING = "10.9.1"

    def rollback_mock(db, block_index):
        apiserver.logger.info("Rolling back to block %s", block_index)

    def refresh_mock(db):
        apiserver.logger.info("Refreshing state database")

    # `full_rollback_state_db`, not `rollback_state_db`: an upgrade action must
    # never take the incremental fast path (the derivation rules themselves may
    # have changed in the release that ships the action).
    monkeypatch.setattr("counterpartycore.lib.api.dbbuilder.full_rollback_state_db", rollback_mock)
    monkeypatch.setattr("counterpartycore.lib.api.dbbuilder.refresh_state_db", refresh_mock)
    # Guard the intent: if `execute_upgrade_actions` ever goes back through the
    # dispatcher, this mock fires and the test fails loudly instead of silently
    # running an incremental rollback.
    monkeypatch.setattr(
        "counterpartycore.lib.api.dbbuilder.rollback_state_db",
        lambda db, block_index: pytest.fail(
            "upgrade actions must call full_rollback_state_db, not the dispatcher"
        ),
    )

    with test_helpers.capture_log(
        caplog,
        [
            "Required actions: [('refresh_state_db',), ('reparse', 100), ('rollback', 100)]",
            "Refreshing state database",
            "Rolling back to block 100",
            "Database version number updated.",
        ],
    ):
        apiserver.check_database_version(state_db)

    config.VERSION_STRING = version_string


def test_upgrade_rollback_above_the_state_db_tip_skips_the_full_rebuild(state_db, monkeypatch):
    """A protocol change activating ahead of every chain tip must not cost a rebuild.

    `blocks.rollback()` already returns early when the target is above the
    Ledger DB tip, so the ledger is untouched; re-deriving every State DB table
    to undo nothing would be a pure API outage for every operator.
    """
    calls = []
    monkeypatch.setattr(
        "counterpartycore.lib.api.dbbuilder.full_rollback_state_db",
        lambda db, block_index: calls.append(("full_rollback", block_index)),
    )
    monkeypatch.setattr(
        "counterpartycore.lib.api.dbbuilder.refresh_state_db",
        lambda db: calls.append(("refresh",)),
    )
    monkeypatch.setattr(
        "counterpartycore.lib.api.dbbuilder.rollback_state_db",
        lambda db, block_index: pytest.fail("upgrade actions must never go incremental"),
    )
    tip = parsedevents.get_last_block_touched(state_db)
    assert tip > config.BLOCK_FIRST

    # Above the tip: skipped, and the loop must `continue` rather than `break`
    # so an explicit `refresh_state_db` shipped alongside it still runs.
    apiserver.execute_upgrade_actions(state_db, [("rollback", tip + 1), ("refresh_state_db", 0)])
    assert calls == [("refresh",)]

    # At the tip there is real work, and it short-circuits the rest.
    calls.clear()
    apiserver.execute_upgrade_actions(state_db, [("rollback", tip), ("refresh_state_db", 0)])
    assert calls == [("full_rollback", tip)]

    # A `0` height still means the unconditional full rebuild.
    calls.clear()
    apiserver.execute_upgrade_actions(state_db, [("reparse", 0)])
    assert calls == [("full_rollback", 0)]


def test_show_unconfirmed(apiv2_client, ledger_db):
    url = "/v2/transactions?show_unconfirmed=true&limit=1"
    result = apiv2_client.get(url).json["result"]
    assert result[0]["confirmed"]

    url = "/v2/transactions?limit=1"
    result = apiv2_client.get(url).json["result"]
    assert "confirmed" not in result[0]

    ledger_db.execute(
        """INSERT INTO mempool_transactions VALUES(
            :tx_index, :tx_hash, :block_index, :block_hash, :block_time, :source, :destination, :btc_amount, :fee,
            :data, :supported, :utxos_info, :transaction_type
        )""",
        {
            "tx_index": 9999999,
            "tx_hash": "tx_hash",
            "block_index": 9999999,
            "block_hash": "mempool",
            "block_time": 9999999,
            "source": "source",
            "destination": "destination",
            "btc_amount": 9999999,
            "fee": 0,
            "data": b"",
            "supported": True,
            "utxos_info": "",
            "transaction_type": "send",
        },
    )

    url = "/v2/transactions?show_unconfirmed=true&limit=1"
    result = apiv2_client.get(url).json["result"]
    assert not result[0]["confirmed"]


def test_ledger_state(apiv2_client, current_block_index, ledger_db):
    blocks.rollback(ledger_db, current_block_index - 10)
    response = apiv2_client.get("/v2")
    assert response.status_code == 200
    assert response.json == {
        "result": {
            "server_ready": True,
            "network": "regtest",
            "version": config.VERSION_STRING,
            "backend_height": ledger.currentstate.CurrentState().current_backend_height(),
            "counterparty_height": current_block_index,
            "ledger_state": "Rolling Back",
            "protocol_status": protocolstatus.summary(),
            "documentation": "https://apidocs.counterparty.io/",
            "routes": "http://localhost/v2/routes",
            "openapi": "https://raw.githubusercontent.com/CounterpartyXCP/counterparty-core/refs/heads/master/openapi.json",
            "current_commit": helpers.get_current_commit_hash(),
        }
    }

    blocks.reparse(ledger_db, current_block_index - 20)
    response = apiv2_client.get("/v2")
    assert response.status_code == 200
    assert response.json == {
        "result": {
            "server_ready": True,
            "network": "regtest",
            "version": config.VERSION_STRING,
            "backend_height": ledger.currentstate.CurrentState().current_backend_height(),
            "counterparty_height": current_block_index,
            "ledger_state": "Reparsing",
            "protocol_status": protocolstatus.summary(),
            "documentation": "https://apidocs.counterparty.io/",
            "routes": "http://localhost/v2/routes",
            "openapi": "https://raw.githubusercontent.com/CounterpartyXCP/counterparty-core/refs/heads/master/openapi.json",
            "current_commit": helpers.get_current_commit_hash(),
        }
    }


def test_api_cache_control_headers(apiv2_client, monkeypatch):
    monkeypatch.setattr(config, "DISABLE_API_CACHE", False)

    response = apiv2_client.get("/v2/blocks")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "public, max-age=60"

    response = apiv2_client.get("/v2/transactions?show_unconfirmed=true&limit=1")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"

    response = apiv2_client.get("/v2/healthz")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"

    response = apiv2_client.get("/v2/transactions?limit=0")
    assert response.status_code == 400
    assert response.headers["Cache-Control"] == "no-store"


def test_get_transactions(apiv2_client, monkeypatch):
    url = "/v2/transactions?limit=1&verbose=true"
    result = apiv2_client.get(url).json["result"]
    assert len(result) == 1
    assert "unpacked_data" in result[0]
    assert "message_data" in result[0]["unpacked_data"]

    def unpack_mock(*args):
        raise Exception("Unpack error")

    monkeypatch.setattr("counterpartycore.lib.api.compose.unpack", unpack_mock)
    result = apiv2_client.get(url).json["result"]
    assert len(result) == 1
    assert "unpacked_data" in result[0]
    assert "error" in result[0]["unpacked_data"]
    assert result[0]["unpacked_data"]["error"] == "Could not unpack data"


def test_sentry_context_includes_http_error_returned_to_user(apiv2_client, monkeypatch):
    class FakeSentryScope:
        def __init__(self):
            self.contexts = {}

        def __enter__(self):
            return self

        def __exit__(self, _exc_type, _exc_value, _traceback):
            return False

        def set_transaction_name(self, _name):
            pass

        def set_context(self, name, data):
            self.contexts[name] = data

    scope = FakeSentryScope()
    captured = []

    def execute_api_function_mock(_rule, _route, _function_args):
        raise RuntimeError("boom")

    def capture_exception_mock(error):
        captured.append(error)
        assert scope.contexts["api_response"] == {
            "status_code": 503,
            "error": "Unknown error",
            "method": "GET",
            "path": "/v2/transactions",
        }

    monkeypatch.setattr(apiserver, "configure_sentry_scope", lambda: scope)
    monkeypatch.setattr(apiserver, "execute_api_function", execute_api_function_mock)
    monkeypatch.setattr(apiserver, "capture_exception", capture_exception_mock)

    response = apiv2_client.get("/v2/transactions?limit=1")

    assert response.status_code == 503
    assert response.json["error"] == "Unknown error"
    assert len(captured) == 1
    assert isinstance(captured[0], RuntimeError)


def test_bitcoind_rpc_error_returns_retryable_503(apiv2_client, monkeypatch):
    """A degraded Bitcoin backend surfaced as a BitcoindRPCError must return a
    retryable 503, not a 400 that clients treat as permanent (issue #3459)."""

    def execute_api_function_mock(_rule, _route, _function_args):
        raise exceptions.BitcoindRPCError("Could not connect to backend")

    monkeypatch.setattr(apiserver, "execute_api_function", execute_api_function_mock)

    response = apiv2_client.get("/v2/transactions?limit=1")

    assert response.status_code == 503
    assert "Could not connect to backend" in response.json["error"]


def test_rpc_budget_exceeded_returns_400(apiv2_client, monkeypatch):
    """A request that fans out beyond API_MAX_BACKEND_RPC_CALLS is rejected with a
    clear 400 and is not reported to Sentry (it is an expected guard, issue #3461)."""
    monkeypatch.setattr(config, "API_MAX_BACKEND_RPC_CALLS", 2)
    captured = []
    monkeypatch.setattr(apiserver, "capture_exception", lambda e: captured.append(e))

    def execute_api_function_mock(_rule, _route, _function_args):
        # handle_route armed the budget (2) before calling us; simulate a route
        # fanning out to 3 backend RPC calls -> the 3rd trips the budget.
        for _ in range(3):
            apiserver.bitcoind._account_rpc_calls(1)
        return []  # unreachable

    monkeypatch.setattr(apiserver, "execute_api_function", execute_api_function_mock)

    response = apiv2_client.get("/v2/transactions?limit=1")

    assert response.status_code == 400
    assert "maximum number of Bitcoin backend RPC calls" in response.json["error"]
    assert captured == []  # expected guard trip, not Sentry-reported


def test_rpc_budget_exceeded_during_enrichment_returns_400(apiv2_client, monkeypatch):
    """A budget trip during result enrichment (outside the inner try) is caught by
    the outer clause and still returned as a clear 400 without Sentry noise."""
    captured = []
    monkeypatch.setattr(apiserver, "capture_exception", lambda e: captured.append(e))
    monkeypatch.setattr(
        apiserver.verbose,
        "clean_api_result",
        lambda _result: (_ for _ in ()).throw(
            exceptions.ApiRPCBudgetExceededError(
                "exceeds the maximum number of Bitcoin backend RPC calls (2)"
            )
        ),
    )

    response = apiv2_client.get("/v2/transactions?limit=1")

    assert response.status_code == 400
    assert "maximum number of Bitcoin backend RPC calls" in response.json["error"]
    assert captured == []


def test_request_under_rpc_budget_succeeds(apiv2_client, monkeypatch):
    """Arming the budget must not break a normal request that stays under the cap."""
    monkeypatch.setattr(config, "API_MAX_BACKEND_RPC_CALLS", 5)
    response = apiv2_client.get("/v2/transactions?limit=1")
    assert response.status_code == 200


def test_sentry_context_includes_outer_http_error_returned_to_user(apiv2_client, monkeypatch):
    class FakeSentryScope:
        def __init__(self):
            self.contexts = {}

        def __enter__(self):
            return self

        def __exit__(self, _exc_type, _exc_value, _traceback):
            return False

        def set_transaction_name(self, _name):
            pass

        def set_context(self, name, data):
            self.contexts[name] = data

    scope = FakeSentryScope()
    captured = []

    def capture_exception_mock(error):
        captured.append(error)
        assert scope.contexts["api_response"] == {
            "status_code": 500,
            "error": "Internal server error",
            "method": "GET",
            "path": "/v2/transactions",
        }

    monkeypatch.setattr(apiserver, "configure_sentry_scope", lambda: scope)
    monkeypatch.setattr(apiserver, "capture_exception", capture_exception_mock)
    monkeypatch.setattr(
        apiserver.verbose,
        "clean_api_result",
        lambda _result: (_ for _ in ()).throw(RuntimeError("post-processing failed")),
    )

    response = apiv2_client.get("/v2/transactions?limit=1")

    assert response.status_code == 500
    assert response.json["error"] == "Internal server error"
    assert len(captured) == 1
    assert isinstance(captured[0], RuntimeError)


def test_rejects_unknown_query_parameters(apiv2_client):
    response = apiv2_client.get("/v2/transactions?limit=1&unknown_param=1&another_bad=2")

    assert response.status_code == 400
    assert response.json["error"] == "Unrecognized parameter(s): another_bad, unknown_param"


def test_verbose_query_parameter_is_still_allowed(apiv2_client):
    response = apiv2_client.get("/v2/transactions?limit=1&verbose=true")

    assert response.status_code == 200
    assert "unpacked_data" in response.json["result"][0]


def test_get_all_transactions_verbose(apiv2_client):
    url = "/v2/transactions?verbose=true&show_unconfirmed=true"
    result = apiv2_client.get(url).json["result"]
    for tx in result:
        assert "unpacked_data" in tx
        assert "message_data" in tx["unpacked_data"]


def test_get_address_options(apiv2_client, defaults):
    result = apiv2_client.get(f"/v2/addresses/{defaults['addresses'][4]}").json["result"]
    assert result == {
        "address": defaults["addresses"][4],
        "options": 0,
        "block_index": None,
    }

    result = apiv2_client.get(f"/v2/addresses/{defaults['addresses'][4]}/options").json["result"]
    assert result == {
        "address": defaults["addresses"][4],
        "options": 0,
        "block_index": None,
    }


def test_get_balances_by_addresses(apiv2_client, defaults):
    url = f"/v2/addresses/balances?addresses={defaults['addresses'][0]}&verbose=true"
    result = apiv2_client.get(url).json["result"]

    assert result[0]["asset"] == "A95428956773044873"
    assert result[1]["asset"] == "A95428959342453541"
    assert result[2]["asset"] == "CALLABLE"
    assert result[3]["asset"] == "DIVISIBLE"
    assert result[4]["asset"] == "FREEFAIRMIN"
    assert result[5]["asset"] == "LOCKED"
    assert result[6]["asset"] == "MAXI"
    assert result[7]["asset"] == "NODIVISIBLE"
    assert result[8]["asset"] == "PARENT"
    assert result[9]["asset"] == "POOLASSETA"
    assert result[10]["asset"] == "POOLASSETB"
    assert result[11]["asset"] == "RAIDFAIRMIN"
    assert result[12]["asset"] == "TAIDFAIRMIN"
    assert result[13]["asset"] == "XCP"

    for balance in result[9]["addresses"]:
        assert (
            balance["address"] == defaults["addresses"][0]
            or balance["utxo_address"] == defaults["addresses"][0]
        )

    url = f"/v2/addresses/balances?addresses={defaults['addresses'][0]}&verbose=true&asset=A95428959342453541"
    result = apiv2_client.get(url).json["result"]
    assert len(result) == 1
    assert result[0]["asset"] == "A95428959342453541"
    for balance in result[0]["addresses"]:
        assert (
            balance["address"] == defaults["addresses"][0]
            or balance["utxo_address"] == defaults["addresses"][0]
        )

    url = f"/v2/addresses/balances?addresses={defaults['addresses'][0]}&verbose=true&asset=NODIVISIBLE"
    result = apiv2_client.get(url).json["result"]
    assert len(result) == 1
    assert result[0]["asset"] == "NODIVISIBLE"
    for balance in result[0]["addresses"]:
        assert (
            balance["address"] == defaults["addresses"][0]
            or balance["utxo_address"] == defaults["addresses"][0]
        )

    url = f"/v2/addresses/balances?addresses={defaults['addresses'][0]}&verbose=true&asset=A95428959342453541&type=address"
    result = apiv2_client.get(url).json["result"]
    assert len(result) == 1
    assert result[0]["asset"] == "A95428959342453541"
    for balance in result[0]["addresses"]:
        assert balance["address"] == defaults["addresses"][0]

    url = f"/v2/addresses/balances?addresses={defaults['addresses'][0]}&verbose=true&asset=A95428959342453541&type=utxo"
    result = apiv2_client.get(url).json["result"]
    assert len(result) == 0

    url = f"/v2/addresses/{defaults['addresses'][0]}/balances/PARENT.already.issued?verbose=true"
    result = apiv2_client.get(url).json["result"]
    assert len(result) > 0
    assert result[0]["asset"] == "A95428959342453541"
    assert result[0]["asset_longname"] == "PARENT.already.issued"

    url = "/v2/assets/PARENT.already.issued/balances?verbose=true"
    result = apiv2_client.get(url).json["result"]
    assert len(result) > 0
    assert result[0]["asset"] == "A95428959342453541"
    assert result[0]["asset_longname"] == "PARENT.already.issued"


def test_get_transactions_valid(apiv2_client, monkeypatch):
    url = "/v2/transactions"
    result = apiv2_client.get(url).json["result"]

    for tx in result:
        assert tx["valid"]

    url = "/v2/transactions?valid=false"
    result = apiv2_client.get(url).json["result"]
    assert len(result) == 0

    url = "/v2/transactions?show_unconfirmed=true"
    result = apiv2_client.get(url).json["result"]

    for tx in result:
        assert tx["valid"]

    url = "/v2/transactions?valid=false&show_unconfirmed=true"
    result = apiv2_client.get(url).json["result"]
    assert len(result) == 0


def test_transaction_valid_flag_without_verbose(apiv2_client, ledger_db):
    last_tx = ledger_db.execute(
        "SELECT tx_index, block_index, block_time FROM transactions ORDER BY tx_index DESC LIMIT 1"
    ).fetchone()
    tx_index = last_tx["tx_index"] + 1
    tx_hash = "f" * 64
    ledger_db.execute(
        """
        INSERT INTO transactions(
            tx_index, tx_hash, block_index, block_time, source, destination,
            btc_amount, fee, data, supported, utxos_info, transaction_type
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            tx_index,
            hashcodec.hash_to_db(tx_hash),
            last_tx["block_index"],
            last_tx["block_time"],
            "source",
            "",
            0,
            0,
            b"\x0c",
            True,
            "",
            "send",
        ),
    )
    ledger.blocks.set_transaction_status(ledger_db, tx_index, False)
    ledger_db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    apiserver.LedgerDBConnectionPool().close()
    apiserver.BLOCK_CACHE.clear()

    result = apiv2_client.get(f"/v2/transactions/{tx_hash}").json["result"]
    assert result["valid"] is False
    assert "unpacked_data" not in result

    result = apiv2_client.get("/v2/transactions?valid=false&limit=1").json["result"]
    assert result[0]["valid"] is False


def test_order_prices(apiv2_client, defaults):
    url = "/v2/assets/NODIVISIBLE/orders"
    result = apiv2_client.get(url).json["result"]
    assert result[0]["give_price"] == 100000000
    assert result[0]["get_price"] == 0.00000001

    url = "/v2/assets/DIVISIBLE/orders"
    result = apiv2_client.get(url).json["result"]
    assert result[0]["give_price"] == 1
    assert result[0]["get_price"] == 1


def test_issuances_boolean_fields(apiv2_client):
    url = "/v2/issuances?verbose=true"
    result = apiv2_client.get(url).json["result"]
    assert isinstance(result[0]["divisible"], bool)
    assert isinstance(result[0]["locked"], bool)
    assert isinstance(result[0]["reset"], bool)
    assert isinstance(result[0]["callable"], bool)
    assert result[0]["divisible"]
    assert not result[0]["locked"]
    assert not result[0]["reset"]
    assert not result[0]["callable"]

    assert isinstance(result[1]["divisible"], bool)
    assert isinstance(result[1]["locked"], bool)
    assert isinstance(result[1]["reset"], bool)
    assert isinstance(result[1]["callable"], bool)
    assert result[1]["divisible"]
    assert not result[1]["locked"]
    assert not result[1]["reset"]
    assert not result[1]["callable"]


def test_get_balances_by_addresses_pagination(apiv2_client, defaults):
    # Test basic functionality
    addresses = f"{defaults['addresses'][0]},{defaults['addresses'][1]}"
    url = f"/v2/addresses/balances?addresses={addresses}&verbose=true"
    response = apiv2_client.get(url)
    assert response.status_code == 200
    result = response.json["result"]
    assert len(result) > 0
    assert "next_cursor" in response.json
    assert "result_count" in response.json

    # Test pagination with limit
    url_paginated = f"/v2/addresses/balances?addresses={addresses}&limit=3&verbose=true"
    response_paginated = apiv2_client.get(url_paginated)
    assert response_paginated.status_code == 200
    paginated_result = response_paginated.json["result"]
    assert len(paginated_result) == 3
    assert response_paginated.json["next_cursor"] is not None

    # Test pagination with cursor
    cursor = response_paginated.json["next_cursor"]
    url_cursor = (
        f"/v2/addresses/balances?addresses={addresses}&limit=3&cursor={cursor}&verbose=true"
    )
    response_cursor = apiv2_client.get(url_cursor)
    assert response_cursor.status_code == 200
    cursor_result = response_cursor.json["result"]
    assert len(cursor_result) > 0
    # First asset should be >= cursor asset
    assert cursor_result[0]["asset"] >= cursor

    # Test asset filtering
    url_asset = f"/v2/addresses/balances?addresses={addresses}&asset=XCP&verbose=true"
    response_asset = apiv2_client.get(url_asset)
    assert response_asset.status_code == 200
    asset_result = response_asset.json["result"]
    assert len(asset_result) == 1
    assert asset_result[0]["asset"] == "XCP"
    assert response_asset.json["next_cursor"] is None
    assert response_asset.json["result_count"] == 1

    # Test that next_cursor is None when using sort (cursor is ignored with sort)
    # Using /v2/orders which uses select_rows with sort support
    # First verify that without sort, we get a next_cursor when there are more results
    url_no_sort = "/v2/orders?limit=1"
    response_no_sort = apiv2_client.get(url_no_sort)
    assert response_no_sort.status_code == 200
    assert response_no_sort.json["result_count"] > 1  # fixtures have 7 orders
    assert response_no_sort.json["next_cursor"] is not None
    # Now verify that with sort, next_cursor is None to avoid infinite loops
    url_sorted = "/v2/orders?limit=1&sort=expiration:desc"
    response_sorted = apiv2_client.get(url_sorted)
    assert response_sorted.status_code == 200
    assert response_sorted.json["next_cursor"] is None


def redirect_to_api_v1():
    pass


def dummy_function():
    pass


@pytest.mark.parametrize(
    "test_case,method,path,url,rule,route,result,cache_disabled,expected",
    [
        (
            "cache_disabled",
            "GET",
            "/v2/blocks",
            "http://localhost/v2/blocks",
            "/v2/blocks",
            {"function": dummy_function},
            {"data": "test"},
            True,
            False,
        ),
        (
            "post_method",
            "POST",
            "/v2/blocks",
            "http://localhost/v2/blocks",
            "/v2/blocks",
            {"function": dummy_function},
            {"data": "test"},
            False,
            False,
        ),
        (
            "compose_endpoint",
            "GET",
            "/v2/compose/send",
            "http://localhost/v2/compose/send",
            "/v2/compose/send",
            {"function": dummy_function},
            {"data": "test"},
            False,
            False,
        ),
        (
            "mempool_in_rule",
            "GET",
            "/v2/mempool",
            "http://localhost/v2/mempool",
            "/v2/mempool/",
            {"function": dummy_function},
            {"data": "test"},
            False,
            False,
        ),
        (
            "healthz_endpoint",
            "GET",
            "/healthz",
            "http://localhost/healthz",
            "/healthz",
            {"function": dummy_function},
            {"data": "test"},
            False,
            False,
        ),
        (
            "none_result",
            "GET",
            "/v2/blocks",
            "http://localhost/v2/blocks",
            "/v2/blocks",
            {"function": dummy_function},
            None,
            False,
            False,
        ),
        (
            "redirect_to_api_v1",
            "GET",
            "/v1/something",
            "http://localhost/v1/something",
            "/v1/something",
            {"function": redirect_to_api_v1},
            {"data": "test"},
            False,
            False,
        ),
        (
            "mempool_path",
            "GET",
            "/v2/mempool/transactions",
            "http://localhost/v2/mempool/transactions",
            "/v2/mempool/transactions",
            {"function": dummy_function},
            {"data": "test"},
            False,
            False,
        ),
        (
            "addresses_mempool",
            "GET",
            "/v2/addresses/mempool",
            "http://localhost/v2/addresses/mempool",
            "/v2/addresses/mempool",
            {"function": dummy_function},
            {"data": "test"},
            False,
            False,
        ),
        (
            "show_unconfirmed",
            "GET",
            "/v2/transactions",
            "http://localhost/v2/transactions?show_unconfirmed=true",
            "/v2/transactions",
            {"function": dummy_function},
            {"data": "test"},
            False,
            False,
        ),
        (
            "valid_case",
            "GET",
            "/v2/blocks",
            "http://localhost/v2/blocks",
            "/v2/blocks",
            {"function": dummy_function},
            {"data": "test"},
            False,
            True,
        ),
        (
            "route_none",
            "GET",
            "/v2/blocks",
            "http://localhost/v2/blocks",
            "/v2/blocks",
            None,
            {"data": "test"},
            False,
            True,
        ),
        (
            "bitcoin_getmempoolinfo",
            "GET",
            "/v2/bitcoin/getmempoolinfo",
            "http://localhost/v2/bitcoin/getmempoolinfo",
            "/v2/bitcoin/getmempoolinfo",
            {"function": dummy_function},
            {"data": "test"},
            False,
            False,
        ),
        (
            "bitcoin_address_utxos",
            "GET",
            "/v2/bitcoin/addresses/bc1qtest/utxos",
            "http://localhost/v2/bitcoin/addresses/bc1qtest/utxos",
            "/v2/bitcoin/addresses/<address>/utxos",
            {"function": dummy_function},
            {"data": "test"},
            False,
            False,
        ),
        (
            "bitcoin_addresses_utxos",
            "GET",
            "/v2/bitcoin/addresses/utxos",
            "http://localhost/v2/bitcoin/addresses/utxos?addresses=bc1qtest",
            "/v2/bitcoin/addresses/utxos",
            {"function": dummy_function},
            {"data": "test"},
            False,
            False,
        ),
        (
            "bitcoin_address_transactions_unconfirmed",
            "GET",
            "/v2/bitcoin/addresses/bc1qtest/transactions",
            "http://localhost/v2/bitcoin/addresses/bc1qtest/transactions?unconfirmed=true",
            "/v2/bitcoin/addresses/<address>/transactions",
            {"function": dummy_function},
            {"data": "test"},
            False,
            False,
        ),
        (
            "bitcoin_address_transactions_confirmed",
            "GET",
            "/v2/bitcoin/addresses/bc1qtest/transactions",
            "http://localhost/v2/bitcoin/addresses/bc1qtest/transactions",
            "/v2/bitcoin/addresses/<address>/transactions",
            {"function": dummy_function},
            {"data": "test"},
            False,
            True,
        ),
        (
            "bitcoin_transaction",
            "GET",
            "/v2/bitcoin/transactions/abcd",
            "http://localhost/v2/bitcoin/transactions/abcd",
            "/v2/bitcoin/transactions/<tx_hash>",
            {"function": dummy_function},
            {"data": "test"},
            False,
            True,
        ),
        (
            "bitcoin_estimatesmartfee",
            "GET",
            "/v2/bitcoin/estimatesmartfee",
            "http://localhost/v2/bitcoin/estimatesmartfee",
            "/v2/bitcoin/estimatesmartfee",
            {"function": dummy_function},
            {"data": "test"},
            False,
            True,
        ),
    ],
)
def test_is_cachable(
    monkeypatch, test_case, method, path, url, rule, route, result, cache_disabled, expected
):
    """Test is_cachable with various scenarios"""
    monkeypatch.setattr("counterpartycore.lib.config.DISABLE_API_CACHE", cache_disabled)

    mock_request = Mock(
        method=method, path=path, url=url, args=dict(parse_qsl(urlsplit(url).query))
    )
    monkeypatch.setattr("counterpartycore.lib.api.apiserver.request", mock_request)

    actual = apiserver.is_cachable(rule, route=route, result=result)
    assert actual == expected, f"Test case '{test_case}' failed"


def test_limit_param_capped_to_api_limit_rows(apiv2_client, monkeypatch):
    """Limit is capped to config.API_LIMIT_ROWS when caller asks for more."""
    monkeypatch.setattr(config, "API_LIMIT_ROWS", 5)

    response = apiv2_client.get("/v2/transactions?limit=99999")
    assert response.status_code == 200
    assert len(response.json["result"]) <= 5


def test_indexed_address_history_cost_guards_return_400(apiv2_client, defaults):
    address = defaults["addresses"][0]
    deep_offset = queries.ADDRESS_HISTORY_MAX_OFFSET + 1

    offset_response = apiv2_client.get(f"/v2/addresses/{address}/credits?offset={deep_offset}")
    negative_response = apiv2_client.get(f"/v2/addresses/{address}/credits?offset=-1")
    sort_response = apiv2_client.get(f"/v2/addresses/{address}/sends?sort=quantity:asc")

    assert offset_response.status_code == 400
    assert "offset must be between" in offset_response.json["error"]
    assert negative_response.status_code == 400
    assert "offset must be between" in negative_response.json["error"]
    # `sort` was withdrawn from these routes rather than accepted and rejected,
    # so it is now an unknown parameter -- still a 400, and the spec no longer
    # advertises it. See `test_routes_do_not_expose_unsupported_sort`.
    assert sort_response.status_code == 400
    assert "Unrecognized parameter(s): sort" in sort_response.json["error"]


def test_api_cache_size_bounds_block_cache(apiv2_client, monkeypatch):
    """The API response cache fills, stays bounded to config.API_CACHE_SIZE
    entries, and evicts oldest-first (FIFO)."""
    # the shared test app disables the cache; enable it so the eviction path runs
    monkeypatch.setattr(config, "DISABLE_API_CACHE", False)
    monkeypatch.setattr(config, "API_CACHE_SIZE", 2)
    apiserver.BLOCK_CACHE.clear()

    # hit several distinct cachable URLs (each a distinct cache key)
    for limit in (1, 2, 3, 4, 5):
        assert apiv2_client.get(f"/v2/blocks?limit={limit}").status_code == 200

    # cached AND bounded: exactly the cap (proves it filled and then evicted,
    # not that it stayed empty)
    assert len(apiserver.BLOCK_CACHE) == 2
    # FIFO: the two most-recent survive, the oldest are evicted
    keys = list(apiserver.BLOCK_CACHE.keys())
    assert any("limit=5" in k for k in keys)
    assert any("limit=4" in k for k in keys)
    assert not any("limit=1" in k for k in keys)


BLOCK_HEIGHT_RULES = [
    rule for rule in ALL_ROUTES if rule.startswith(apiserver.BLOCK_HEIGHT_RULE_PREFIX)
]
STATE_DB_BLOCK_HEIGHT_RULES = [
    f"{apiserver.BLOCK_HEIGHT_RULE_PREFIX}/expirations",
    f"{apiserver.BLOCK_HEIGHT_RULE_PREFIX}/fairminters",
]
LEDGER_DB_BLOCK_HEIGHT_RULES = [
    rule for rule in BLOCK_HEIGHT_RULES if rule not in STATE_DB_BLOCK_HEIGHT_RULES
]


@pytest.fixture()
def block_route_calls(apiv2_client, monkeypatch):
    """Enable the API cache and count the calls reaching the function of a route."""
    # The first test of a session inherits pooled connections opened by `build_dbs`
    # on files it has since moved: they would not see what the test writes.
    LedgerDBConnectionPool().close()
    StateDBConnectionPool().close()
    monkeypatch.setattr(config, "DISABLE_API_CACHE", False)
    blockcache.reset_block_cache()
    calls = []

    def spy_on(rule):
        function = ROUTES[rule]["function"]

        @functools.wraps(function)  # keeps the signature `function_needs_db` reads
        def spy(*args, **kwargs):
            calls.append(rule)
            return function(*args, **kwargs)

        monkeypatch.setitem(ROUTES, rule, {**ROUTES[rule], "function": spy})
        return calls

    yield spy_on
    blockcache.reset_block_cache()


def block_height_url(rule, block_index):
    return rule.replace("<int:block_index>", str(block_index)).replace("<event>", "BLOCK_PARSED")


def set_last_block_parsed(monkeypatch, block_index):
    last_block = {"block_index": block_index, "event_hash": f"event hash of {block_index}"}
    monkeypatch.setattr(parsedevents, "get_last_block_parsed_event", lambda _state_db: last_block)


def test_state_db_block_height_rules():
    """The split the tests below rely on: which routes read which database."""
    assert len(BLOCK_HEIGHT_RULES) == 20
    for rule in BLOCK_HEIGHT_RULES:
        expected = "state_db" if rule in STATE_DB_BLOCK_HEIGHT_RULES else "ledger_db"
        assert apiserver.function_needs_db(ROUTES[rule]["function"]) == expected


@pytest.mark.parametrize("suffix", ("", "?verbose=true"))
@pytest.mark.parametrize("rule", LEDGER_DB_BLOCK_HEIGHT_RULES)
def test_block_cache_follows_block_hash(
    apiv2_client, ledger_db, current_block_index, monkeypatch, block_route_calls, rule, suffix
):
    """The contents of a block stay cached across the next blocks, until a
    reorganization replaces that block at the same height."""
    calls = block_route_calls(rule)
    url = block_height_url(rule, current_block_index) + suffix

    first = apiv2_client.get(url)
    assert first.status_code == 200
    assert first.headers["Cache-Control"] == "public, max-age=60"
    assert len(calls) == 1

    set_last_block_parsed(monkeypatch, current_block_index + 10)
    hit = apiv2_client.get(url)
    assert hit.json == first.json
    assert hit.headers["Cache-Control"] == "public, max-age=60"
    assert len(calls) == 1

    ledger_db.execute(
        "UPDATE blocks SET block_hash = ? WHERE block_index = ?",
        (hashcodec.hash_to_db("f" * 64), current_block_index),
    )
    replaced = apiv2_client.get(url)
    assert replaced.status_code == 200
    assert len(calls) == 2
    if rule == apiserver.BLOCK_HEIGHT_RULE_PREFIX:
        assert first.json["result"]["block_hash"] != "f" * 64
        assert replaced.json["result"]["block_hash"] == "f" * 64


@pytest.mark.parametrize("rule", BLOCK_HEIGHT_RULES)
def test_block_not_parsed_yet_is_not_cached(
    apiv2_client, current_block_index, monkeypatch, block_route_calls, rule
):
    """Polling the next block must not freeze the empty answer it gets before that
    block is parsed, neither here nor in an HTTP cache."""
    calls = block_route_calls(rule)
    url = block_height_url(rule, current_block_index + 1)

    for expected_calls in (1, 2):
        response = apiv2_client.get(url)
        if rule == apiserver.BLOCK_HEIGHT_RULE_PREFIX:
            assert response.status_code == 404
        else:
            assert response.status_code == 200
            assert response.json["result"] == []
        assert response.headers["Cache-Control"] == "no-store"
        assert len(calls) == expected_calls
    assert not blockcache.BLOCK_CACHE

    if rule in LEDGER_DB_BLOCK_HEIGHT_RULES:
        # known to the State DB only: the Ledger DB has rolled the block back
        set_last_block_parsed(monkeypatch, current_block_index + 1)
        assert apiv2_client.get(url).headers["Cache-Control"] == "no-store"
        assert not blockcache.BLOCK_CACHE


@pytest.mark.parametrize("rule", BLOCK_HEIGHT_RULES)
def test_block_not_in_state_db_yet_is_not_cached(
    apiv2_client, current_block_index, monkeypatch, block_route_calls, rule
):
    """The State DB trails the Ledger DB: a response built in between may miss State
    DB rows or details, so it must not outlive that window."""
    calls = block_route_calls(rule)
    url = block_height_url(rule, current_block_index)

    set_last_block_parsed(monkeypatch, current_block_index - 1)
    response = apiv2_client.get(url)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert not blockcache.BLOCK_CACHE

    set_last_block_parsed(monkeypatch, current_block_index)
    response = apiv2_client.get(url)
    assert response.headers["Cache-Control"] == "public, max-age=60"
    assert len(calls) == 2
    assert len(blockcache.BLOCK_CACHE) == 1


@pytest.mark.parametrize("rule", STATE_DB_BLOCK_HEIGHT_RULES)
def test_state_db_block_routes_are_cached_until_the_next_block(
    apiv2_client, current_block_index, monkeypatch, block_route_calls, rule
):
    """State DB rows of a past block can still change, e.g. a fairminter's status."""
    calls = block_route_calls(rule)
    url = block_height_url(rule, current_block_index)

    apiv2_client.get(url)
    apiv2_client.get(url)
    assert len(calls) == 1

    set_last_block_parsed(monkeypatch, current_block_index + 1)
    apiv2_client.get(url)
    assert len(calls) == 2


@pytest.mark.parametrize(
    "rule",
    [
        "/v2/blocks",
        "/v2/blocks/last",
        "/v2/blocks/<block_hash>",
        "/v2/assets",
        *STATE_DB_BLOCK_HEIGHT_RULES,
    ],
)
def test_cache_does_not_survive_a_reorg_at_the_same_height(
    apiv2_client, ledger_db, state_db, current_block_index, block_route_calls, rule
):
    """Replacing the last block by another one at the same height must invalidate
    the responses cached until the next block."""
    calls = block_route_calls(rule)
    old_hash = queries.get_block_by_height(ledger_db, current_block_index).result["block_hash"]
    new_hash = "f" * 64
    url = block_height_url(rule, current_block_index).replace("<block_hash>", old_hash)

    first = apiv2_client.get(url)
    assert first.status_code == 200
    assert apiv2_client.get(url).json == first.json
    assert len(calls) == 1

    last_block = parsedevents.get_last_block_parsed_event(state_db)
    assert last_block["block_index"] == current_block_index
    ledger_db.execute(
        "UPDATE blocks SET block_hash = ? WHERE block_index = ?",
        (hashcodec.hash_to_db(new_hash), current_block_index),
    )
    state_db.execute(
        "UPDATE parsed_events SET event_hash = ? WHERE event_hash = ?",
        (new_hash, last_block["event_hash"]),
    )
    assert parsedevents.get_last_block_parsed(state_db) == current_block_index

    replaced = apiv2_client.get(url)
    assert len(calls) == 2
    if rule == "/v2/blocks/<block_hash>":
        assert replaced.status_code == 404
    elif rule == "/v2/blocks/last":
        assert first.json["result"]["block_hash"] == old_hash
        assert replaced.json["result"]["block_hash"] == new_hash
    elif rule == "/v2/blocks":
        assert replaced.json["result"][0]["block_hash"] == new_hash


def test_nothing_is_cached_before_the_first_block(apiv2_client, monkeypatch, block_route_calls):
    block_route_calls("/v2/blocks")
    monkeypatch.setattr(parsedevents, "get_last_block_parsed_event", lambda _state_db: None)
    response = apiv2_client.get("/v2/blocks")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert not blockcache.BLOCK_CACHE


def test_limit_param_zero_rejected(apiv2_client):
    """A limit of 0 must be rejected with a clear error."""
    response = apiv2_client.get("/v2/transactions?limit=0")
    assert response.status_code != 200 or "error" in response.json


def test_limit_param_negative_rejected(apiv2_client):
    """A negative limit must be rejected."""
    response = apiv2_client.get("/v2/transactions?limit=-1")
    assert response.status_code != 200 or "error" in response.json


def test_invalid_enum_param_rejected(apiv2_client, defaults):
    """Literal/enum route arguments must reject unsupported values before query execution."""
    response = apiv2_client.get("/v2/orders?status=invalid-status")
    assert response.status_code == 400
    assert "Invalid value for status" in response.json["error"]

    response = apiv2_client.get("/v2/orders?status=open,invalid-status")
    assert response.status_code == 400
    assert "Invalid value for status" in response.json["error"]

    response = apiv2_client.get(
        f"/v2/addresses/balances?addresses={defaults['addresses'][0]}&type=invalid-type"
    )
    assert response.status_code == 400
    assert "Invalid value for type" in response.json["error"]

    response = apiv2_client.get(
        f"/v2/addresses/balances?addresses={defaults['addresses'][0]}&type=address,utxo"
    )
    assert response.status_code == 400
    assert "Invalid value for type" in response.json["error"]


def test_valid_csv_enum_param_accepted(apiv2_client):
    """Enum routes that already support comma-separated filters must keep accepting them."""
    response = apiv2_client.get("/v2/orders?status=open,filled")
    assert response.status_code == 200
    assert "result" in response.json

    response = apiv2_client.get("/v2/transactions?type=send,order")
    assert response.status_code == 200
    assert "result" in response.json

    response = apiv2_client.get("/v2/dispensers?status=0")
    assert response.status_code == 200
    assert "result" in response.json


def test_invalid_bool_param_rejected(apiv2_client):
    """Boolean route arguments must reject unsupported values instead of coercing to false."""
    response = apiv2_client.get("/v2/transactions?show_unconfirmed=maybe")
    assert response.status_code == 400
    assert "Invalid boolean: show_unconfirmed" in response.json["error"]


def test_verbose_param_accepted_when_ignored(apiv2_client):
    """`verbose` is ignored on non-compose routes and must be accepted even with an
    unsupported value, never raising a boolean validation error."""
    response = apiv2_client.get("/v2/transactions?verbose=maybe")
    assert response.status_code == 200
    assert "result" in response.json


def test_limit_param_unlimited_when_zero(apiv2_client, monkeypatch):
    """When config.API_LIMIT_ROWS == 0 the cap is disabled."""
    monkeypatch.setattr(config, "API_LIMIT_ROWS", 0)

    response = apiv2_client.get("/v2/transactions?limit=10")
    assert response.status_code == 200


def test_cache_hit_returns_identical_body(apiv2_client, monkeypatch):
    """Enrichment + serialization now run once (on miss) and the enriched payload
    is cached, so a cache HIT must return a byte-identical body to the initial
    MISS -- for both the verbose and non-verbose forms (which use distinct cache
    keys via the verbose flag in request.url)."""
    monkeypatch.setattr(config, "DISABLE_API_CACHE", False)
    for url in (
        "/v2/transactions?limit=10",
        "/v2/transactions?limit=10&verbose=true",
        "/v2/blocks?limit=5",
        "/v2/blocks?limit=5&verbose=true",
    ):
        apiserver.BLOCK_CACHE.clear()
        miss = apiv2_client.get(url)  # populates the cache with the enriched payload
        assert miss.status_code == 200
        assert len(apiserver.BLOCK_CACHE) >= 1  # the enriched payload was cached
        hit = apiv2_client.get(url)  # served from cache, no re-enrichment
        assert hit.status_code == 200
        assert hit.data == miss.data, f"cache hit body differs from miss for {url}"


def test_estimate_rows():
    assert blockcache.estimate_rows([1, 2, 3]) == 3
    assert blockcache.estimate_rows([]) == 1  # empty -> 1
    assert blockcache.estimate_rows(apiserver.CachedResponse([1, 2], "c", 9)) == 2
    assert blockcache.estimate_rows(123) == 1  # no len() -> 1
    assert blockcache.estimate_rows(None) == 1
    # single-object (dict) results count as one row, not their key count
    assert blockcache.estimate_rows({"a": 1, "b": 2}) == 1
    assert blockcache.estimate_rows(apiserver.CachedResponse({"a": 1, "b": 2}, None, None)) == 1


def test_cache_insert_row_budget_evicts_fifo():
    """With a large entry cap but a small row budget, the row budget binds and
    evicts oldest-first; the running total stays consistent."""
    blockcache.reset_block_cache()
    blockcache.cache_insert("a", [0, 1], max_entries=100, max_rows=5)  # rows=2
    blockcache.cache_insert("b", [0, 1], max_entries=100, max_rows=5)  # rows=4
    blockcache.cache_insert("c", [0, 1], max_entries=100, max_rows=5)  # rows=6 -> evict 'a'
    assert set(blockcache.BLOCK_CACHE) == {"b", "c"}  # 'a' (oldest) evicted
    assert blockcache.BLOCK_CACHE_ROWS == 4
    assert blockcache.BLOCK_CACHE_ROWS == sum(blockcache.BLOCK_CACHE_SIZES.values())


def test_cache_insert_entry_cap_backstop():
    """With the row budget disabled (0), the entry-count cap still bounds."""
    blockcache.reset_block_cache()
    for i in range(5):
        blockcache.cache_insert(str(i), [0], max_entries=2, max_rows=0)
    assert set(blockcache.BLOCK_CACHE) == {"3", "4"}
    assert blockcache.BLOCK_CACHE_ROWS == sum(blockcache.BLOCK_CACHE_SIZES.values())


def test_cache_insert_overwrite_no_double_count():
    """Overwriting a key updates the running total instead of double-counting."""
    blockcache.reset_block_cache()
    blockcache.cache_insert("a", [0, 1, 2], max_entries=100, max_rows=0)
    blockcache.cache_insert("a", [0], max_entries=100, max_rows=0)
    assert len(blockcache.BLOCK_CACHE) == 1
    assert blockcache.BLOCK_CACHE_ROWS == 1
    assert blockcache.BLOCK_CACHE_ROWS == sum(blockcache.BLOCK_CACHE_SIZES.values())
