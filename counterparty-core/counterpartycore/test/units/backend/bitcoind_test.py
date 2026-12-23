import base64
import json
import re
import time
from unittest.mock import patch

import pytest
import requests
from bitcoinutils.transactions import Script
from counterpartycore.lib import config, exceptions
from counterpartycore.lib.backend import bitcoind
from counterpartycore.lib.parser import gettxinfo
from counterpartycore.lib.utils import helpers, script
from counterpartycore.test.fixtures import decodedtxs
from counterpartycore.test.mocks.bitcoind import (
    original_get_reveal_prevouts,
    original_get_vin_info,
)
from counterpartycore.test.mocks.counterpartydbs import ProtocolChangesDisabled

ORIGINAL_GET_UTXO_ADDRESS_AND_VALUE = bitcoind.get_utxo_address_and_value
MULTISIG_PUBKEYS = [
    "0427db4059d24bab05df3f6bcc768fb01bd976b973f93e72cce2dfbfbed5a32056c9040a2c2ea4c10c812a54fed7ff2e6a917dbc843362d398f6ace4000fafa5c6",
    "043e12a6cb1c7c156f789110abf8397b714047414b5a32c742f17ccf93ff23bdf3128f946207086bcef012558240cd16182c741123e93ed18327c4cd6ebac668a9",
    "04e4168c172283c7dfaa85d2004f763a28bf6d0f1602fc1452ccec62a7c8a66e422af1410fbf24a47355ddc43dfe3491cb1b806574ccd1c434680466dcff926f01",
]
MULTISIG_ADDRESS = "2_16KsHvVQj6aGvVQpAUgRcfpVug3regjiUs_17yjtboB7RjK2BoQ78k51NtJ4cDQGYZQyb_1NNXBUF3rqXtFbWhK5nujSpvt9yApsRUT7_3"


def multisig_script_pub_key():
    return {
        "asm": f"2 {' '.join(MULTISIG_PUBKEYS)} 3 OP_CHECKMULTISIG",
        "hex": Script([2, *MULTISIG_PUBKEYS, 3, "OP_CHECKMULTISIG"]).to_hex(),
        "type": "multisig",
    }


def clear_get_utxo_address_and_value_cache():
    if hasattr(ORIGINAL_GET_UTXO_ADDRESS_AND_VALUE, "cache_clear"):
        ORIGINAL_GET_UTXO_ADDRESS_AND_VALUE.cache_clear()


class MockResponse:
    def __init__(self, status_code, json_data, reason=None):
        self.status_code = status_code
        self.json_data = json_data
        self.reason = reason
        self.text = json.dumps(json_data)

    def json(self):
        return self.json_data


def mock_requests_post(*args, **kwargs):
    payload = json.loads(kwargs["data"])
    if payload["method"] == "getblockhash":
        return MockResponse(200, {"error": {"message": "Block height out of range", "code": -8}})
    if payload["method"] == "return_none":
        return None
    if payload["method"] == "return_401":
        return MockResponse(401, {}, "Unauthorized")
    if payload["method"] == "return_800":
        return MockResponse(800, {}, "because I want a 500")
    if payload["method"] == "return_batch_list":
        return MockResponse(200, ["ok", "ok"])
    if payload["method"] == "return_200":
        return MockResponse(200, {"result": "ok"})
    if payload["method"] == "return_code_28":
        return MockResponse(200, {"error": {"message": "Error 28", "code": -28}})
    if payload["method"] == "return_code_5":
        return MockResponse(200, {"error": {"message": "Error 5", "code": -5}})
    if payload["method"] == "return_code_30":
        return MockResponse(200, {"error": {"message": "Error 30", "code": -30}})
    if payload["method"] == "return_none_error":
        return MockResponse(200, {"error": None})
    if payload["method"] == "return_result_and_error":
        return MockResponse(200, {"result": "ok", "error": {"message": "Error 30", "code": -30}})
    if payload["method"] == "return_none_result":
        return MockResponse(200, {"result": None})
    if payload["method"] == "return_empty":
        return MockResponse(200, {})
    if payload["method"] == "return_string":
        return MockResponse(200, "string")
    if payload["method"] == "return_error_string":
        return MockResponse(200, {"error": "an error"})
    if payload["method"] == "return_error_without_message":
        return MockResponse(200, {"error": {"code": -32603}})
    if payload["method"] == "return_error_not_a_dict":
        return MockResponse(200, {"error": ["boom"]})
    if payload["method"] == "return_json_list_at_top_level":
        return MockResponse(200, [{"result": "ok", "id": 0}])


@pytest.fixture(scope="function")
def init_mock(monkeypatch):
    monkeypatch.setattr("requests.post", mock_requests_post)
    monkeypatch.setattr("counterpartycore.lib.backend.bitcoind.should_retry", lambda: False)
    # config.BACKEND_URL = "http://localhost:14000"
    # config.BACKEND_SSL_NO_VERIFY = True
    # config.REQUESTS_TIMEOUT = 5


def test_rpc_call(init_mock):
    with pytest.raises(exceptions.BlockOutOfRange):
        bitcoind.rpc("getblockhash", [1])

    with pytest.raises(exceptions.BitcoindRPCError) as exc_info:
        bitcoind.rpc("return_none", [])
    assert (
        str(exc_info.value)
        == "Cannot communicate with Bitcoin Core at `http://localhost:18443`. (server is set to run on regtest, is backend?)"
    )

    with pytest.raises(exceptions.BitcoindRPCError) as exc_info:
        bitcoind.rpc("return_401", [])
    assert (
        str(exc_info.value)
        == "Authorization error connecting to http://localhost:18443: 401 Unauthorized"
    )

    with pytest.raises(exceptions.BitcoindRPCError) as exc_info:
        bitcoind.rpc("return_500", [])
    assert (
        str(exc_info.value)
        == "Cannot communicate with Bitcoin Core at `http://localhost:18443`. (server is set to run on regtest, is backend?)"
    )

    result = bitcoind.rpc("return_batch_list", [])
    assert result == ["ok", "ok"]

    result = bitcoind.rpc("return_200", [])
    assert result == "ok"

    with pytest.raises(exceptions.BitcoindRPCError) as exc_info:
        bitcoind.rpc("return_code_28", [])
    assert (
        str(exc_info.value)
        == "Error calling {'method': 'return_code_28', 'params': [], 'jsonrpc': '2.0', 'id': 0}: {'message': 'Error 28', 'code': -28}. Sleeping for ten seconds and retrying."
    )

    with pytest.raises(exceptions.BitcoindRPCError) as exc_info:
        bitcoind.rpc("return_code_5", [])
    assert (
        str(exc_info.value)
        == "Error calling {'method': 'return_code_5', 'params': [], 'jsonrpc': '2.0', 'id': 0}: {'message': 'Error 5', 'code': -5}. Sleeping for ten seconds and retrying. Is `txindex` enabled in Bitcoin Core?"
    )

    with pytest.raises(exceptions.BitcoindRPCError) as exc_info:
        bitcoind.rpc("return_code_30", [])
    assert str(exc_info.value) == "Error 30"

    time_before = time.time()
    with pytest.raises(
        exceptions.BitcoindRPCError,
        match='Received invalid JSON from backend with a response of 200: "string"',
    ):
        bitcoind.rpc("return_string", [])
    time_after = time.time()
    assert time_after - time_before >= 6 * 5  # 6 retries with 5 seconds wait time

    with pytest.raises(
        exceptions.BitcoindRPCError,
        match=re.escape(
            "Error calling {'method': 'return_error_string', 'params': [], 'jsonrpc': '2.0', 'id': 0}: {'message': 'an error', 'code': -1}. Sleeping for ten seconds and retrying."
        ),
    ):
        bitcoind.rpc("return_error_string", [])


def test_rpc_safe(init_mock):
    with pytest.raises(exceptions.BitcoindRPCError):
        bitcoind.safe_rpc("getblockhash", [1])

    with pytest.raises(exceptions.BitcoindRPCError) as exc_info:
        bitcoind.safe_rpc("return_none", [])
    assert (
        str(exc_info.value)
        == "Cannot communicate with Bitcoin Core at `http://localhost:18443`. (server is set to run on regtest, is backend?)"
    )

    with pytest.raises(exceptions.BitcoindRPCError, match="Unknown error"):
        bitcoind.safe_rpc("return_none_error", [])

    result = bitcoind.safe_rpc("return_200", [])
    assert result == "ok"

    result = bitcoind.safe_rpc("return_result_and_error", [])
    assert result == "ok"

    with pytest.raises(exceptions.BitcoindRPCError, match="Error 30"):
        bitcoind.safe_rpc("return_code_30", [])

    with pytest.raises(exceptions.BitcoindRPCError, match="No result returned"):
        bitcoind.safe_rpc("return_none_result", [])

    with pytest.raises(exceptions.BitcoindRPCError, match="Error 28"):
        bitcoind.safe_rpc("return_code_28", [])

    with pytest.raises(exceptions.BitcoindRPCError, match="Error calling return_empty: 'result'"):
        bitcoind.safe_rpc("return_empty", [])


def test_search_pubkey_in_transactions(monkeypatch):
    helpers.setup_bitcoinutils("mainnet")

    # mainnet tx
    txhashes = ["db9f87cdc32a09f58e129d89f5f1d466e3ae0bae6f7d919d0a620385dc2f9070"]

    monkeypatch.setattr(
        "counterpartycore.lib.backend.bitcoind.getrawtransaction",
        lambda x, y: decodedtxs.DECODED_TX_1,
    )

    assert (
        bitcoind.search_pubkey_in_transactions("1JDogZS6tQcSxwfxhv6XKKjcyicYA4Feev", txhashes)
        is None
    )

    assert (
        bitcoind.search_pubkey_in_transactions("17V7DyAbwt1CEM2WT3FPm1b9RpPmLRy1oY", txhashes)
        == "033b3ca7e4ef960cd8346e291524dacc93f6647d9df37ae5eedbb92b0f7b53b28d"
    )

    helpers.setup_bitcoinutils("regtest")


def test_search_pubkey_in_transactions_bech32(monkeypatch):
    monkeypatch.setattr(
        "counterpartycore.lib.backend.bitcoind.getrawtransaction",
        lambda x, y: {
            "txid": "f8d74847198e409c3aa79eeb2c101e8fbb894a03858493d2ac3deb7970d12015",
            "hash": "3eb5099f83612f406a4953c92692447da0b219182a7b29f1509c91a426a4db75",
            "version": 2,
            "size": 222,
            "vsize": 141,
            "weight": 561,
            "locktime": 0,
            "vin": [
                {
                    "txid": "e05a9501ac6f4cdc3f393a20e0e65a5079e6c346201722493294fe6033895219",
                    "vout": 1,
                    "scriptSig": {"asm": "", "hex": ""},
                    "txinwitness": [
                        "304402206c7475c0ef65f369ec2ff0bdb35b433f3ad2215b75b0856965e92b575f112d030220515a8aeeb4dc460a545e40c174879d80c9467b4926a328531078ab3d6c67e86101",
                        "03821862113e63dcc139fb2e2c752ddcf64b2aaf40bf13ad6a0a29790f3ead77ac",
                    ],
                    "sequence": 4294967295,
                }
            ],
            "vout": [
                {
                    "value": 0.00010000,
                    "n": 0,
                    "scriptPubKey": {
                        "asm": "0 ece41d226060118079cbea4f35ac5c1dbd11fe86",
                        "desc": "addr(tb1qanjp6gnqvqgcq7wtaf8nttzurk73rl5xqk08hs)#y2dx8ctv",
                        "hex": "0014ece41d226060118079cbea4f35ac5c1dbd11fe86",
                        "address": "tb1qanjp6gnqvqgcq7wtaf8nttzurk73rl5xqk08hs",
                        "type": "witness_v0_keyhash",
                    },
                },
                {
                    "value": 0.00487958,
                    "n": 1,
                    "scriptPubKey": {
                        "asm": "0 6150f9d41f5f0b7841f6be50eda0b5f9a7a81357",
                        "desc": "addr(tb1qv9g0n4qltu9hss0khegwmg94lxn6sy6haqhj7a)#c0fuzzfc",
                        "hex": "00146150f9d41f5f0b7841f6be50eda0b5f9a7a81357",
                        "address": "tb1qv9g0n4qltu9hss0khegwmg94lxn6sy6haqhj7a",
                        "type": "witness_v0_keyhash",
                    },
                },
            ],
            "hex": "020000000001011952893360fe94324922172046c3e679505ae6e0203a393fdc4c6fac01955ae00100000000ffffffff021027000000000000160014ece41d226060118079cbea4f35ac5c1dbd11fe8616720700000000001600146150f9d41f5f0b7841f6be50eda0b5f9a7a813570247304402206c7475c0ef65f369ec2ff0bdb35b433f3ad2215b75b0856965e92b575f112d030220515a8aeeb4dc460a545e40c174879d80c9467b4926a328531078ab3d6c67e861012103821862113e63dcc139fb2e2c752ddcf64b2aaf40bf13ad6a0a29790f3ead77ac00000000",
            "blockhash": "000000000bf9eab2adae97280fbf4a352385c932e93f0a042da4c125a4ec493e",
            "confirmations": 102,
            "time": 1738780028,
            "blocktime": 1738780028,
        },
    )

    helpers.setup_bitcoinutils("testnet")

    assert (
        bitcoind.search_pubkey_in_transactions(
            "tb1qanjp6gnqvqgcq7wtaf8nttzurk73rl5xqk08hs",
            ["e05a9501ac6f4cdc3f393a20e0e65a5079e6c346201722493294fe6033895219"],
        )
        is None
    )
    assert (
        bitcoind.search_pubkey_in_transactions(
            "tb1qv9g0n4qltu9hss0khegwmg94lxn6sy6haqhj7a",
            ["e05a9501ac6f4cdc3f393a20e0e65a5079e6c346201722493294fe6033895219"],
        )
        == "03821862113e63dcc139fb2e2c752ddcf64b2aaf40bf13ad6a0a29790f3ead77ac"
    )

    helpers.setup_bitcoinutils("regtest")


def test_search_pubkey_in_transactions_p2wsh_multisig(monkeypatch):
    monkeypatch.setattr(
        "counterpartycore.lib.backend.bitcoind.getrawtransaction",
        lambda x, y: {
            "txid": "d4387de0bb04a9952e421caab34104e007f9776ffc3bbff023695f2fdd74b1ce",
            "hash": "fa6c4b77b577ec45ed56cbf0fdb575fdda574f5935bbef7366f2cb58d6346f87",
            "version": 1,
            "size": 382,
            "locktime": 0,
            "vin": [
                {
                    "txid": "f274037b92cd0a90d7cf6f34be025d02065e7d032980edf955a3f2c66c278bfb",
                    "vout": 1,
                    "scriptSig": {"asm": "", "hex": ""},
                    "txinwitness": [
                        "",
                        "30440220776030e83ebd30b9461169df4e6b9e4ff63f940564fdc5691db220a7c12387720220639257fe96ea4fb64128a110f16a5b3e6fab84cd843f4686cd405be9fe783e9f01",
                        "3044022042e06cf65a08aac0ee6d4db4eb1bae5518628583ca9e942120bb22c99c6b070e02204011dddbe64e8f14a23c8182dfe78e814d3deb3ac704d94ef19b38507a200d4701",
                        "52210209d604337bcb785d1fba1fec16556e6ed914d12ee08bc8a87e7fe4f81607c3fd210387d133ae86d83ae28c6615882b88e53cbcf9cad9aaeaf55816dfba9b55ee4f3a21024cc0c0ec7d678c70606cf07c373f1b7db86d0f41f404cea48512b37379395a6f53ae",
                    ],
                    "sequence": 4294967293,
                }
            ],
            "vout": [
                {
                    "value": 0.00102146,
                    "n": 0,
                    "scriptPubKey": {
                        "address": "14xyFwHGmrGJjGtMbjJoJHqrLZvf6MibYU",
                        "asm": "OP_DUP OP_HASH160 2b7e3776eb8e160e2fd628e8d1cacbe44cec013e OP_EQUALVERIFY OP_CHECKSIG",
                        "hex": "76a9142b7e3776eb8e160e2fd628e8d1cacbe44cec013e88ac",
                        "type": "pubkeyhash",
                    },
                },
            ],
            "hex": "01000000000101fb8b276cc6f2a355f9ed8029037d5e06025d02be346fcfd7900acd927b0374f20100000000fdffffff02028f0100000000001976a9142b7e3776eb8e160e2fd628e8d1cacbe44cec013e88ac152d2800000000002200203722913c3426c12d25a4747f93f351e4f00c96a1514b2d6f7c46cef1a463808c04004730440220776030e83ebd30b9461169df4e6b9e4ff63f940564fdc5691db220a7c12387720220639257fe96ea4fb64128a110f16a5b3e6fab84cd843f4686cd405be9fe783e9f01473044022042e06cf65a08aac0ee6d4db4eb1bae5518628583ca9e942120bb22c99c6b070e02204011dddbe64e8f14a23c8182dfe78e814d3deb3ac704d94ef19b38507a200d47016952210209d604337bcb785d1fba1fec16556e6ed914d12ee08bc8a87e7fe4f81607c3fd210387d133ae86d83ae28c6615882b88e53cbcf9cad9aaeaf55816dfba9b55ee4f3a21024cc0c0ec7d678c70606cf07c373f1b7db86d0f41f404cea48512b37379395a6f53ae00000000",
        },
    )

    helpers.setup_bitcoinutils("mainnet")

    assert (
        bitcoind.search_pubkey_in_transactions(
            "14xyFwHGmrGJjGtMbjJoJHqrLZvf6MibYU",
            ["d4387de0bb04a9952e421caab34104e007f9776ffc3bbff023695f2fdd74b1ce"],
        )
        is None
    )

    helpers.setup_bitcoinutils("regtest")


def test_search_pubkey_in_transactions_p2pkh(monkeypatch):
    monkeypatch.setattr(
        "counterpartycore.lib.backend.bitcoind.getrawtransaction",
        lambda x, y: {
            "txid": "c9affbbc45a8749dcb96632356976578fa9f72d4578a34b6bba23e9021b30b32",
            "hash": "c9affbbc45a8749dcb96632356976578fa9f72d4578a34b6bba23e9021b30b32",
            "version": 2,
            "size": 254,
            "vsize": 254,
            "weight": 1016,
            "locktime": 0,
            "vin": [
                {
                    "txid": "33e3ce1cd0c5a956ba6e253d6ebb9ce3b391bce1c7d07a95468c842ea4a07e02",
                    "vout": 1,
                    "scriptSig": {
                        "asm": "30440220087bd28db6494b706e59a8e019a00f98b47e04abc77c0aa1b6abdf9c79039c6a0220680eec608563c7827e69d50d199652e4e4ca61a1c6eba3711e87180658e4dde7[ALL] 03a3770379e091cf67ee8a30752c4df2b5bcc61e2bca1e061da78438f18efe8be6",
                        "hex": "4730440220087bd28db6494b706e59a8e019a00f98b47e04abc77c0aa1b6abdf9c79039c6a0220680eec608563c7827e69d50d199652e4e4ca61a1c6eba3711e87180658e4dde7012103a3770379e091cf67ee8a30752c4df2b5bcc61e2bca1e061da78438f18efe8be6",
                    },
                    "sequence": 4294967295,
                }
            ],
            "vout": [
                {
                    "value": 0.00000000,
                    "n": 0,
                    "scriptPubKey": {
                        "asm": "OP_RETURN 696f6e3a312e516d5a5a6534715150626774314d68453645534771464d57763855786f59505768735654355a59627535756d6947",
                        "desc": "raw(6a34696f6e3a312e516d5a5a6534715150626774314d68453645534771464d57763855786f59505768735654355a59627535756d6947)#6k5z85th",
                        "hex": "6a34696f6e3a312e516d5a5a6534715150626774314d68453645534771464d57763855786f59505768735654355a59627535756d6947",
                        "type": "nulldata",
                    },
                },
                {
                    "value": 0.52310396,
                    "n": 1,
                    "scriptPubKey": {
                        "asm": "OP_DUP OP_HASH160 412463039be25be1bef6e6dbc5eb8eb18cf95694 OP_EQUALVERIFY OP_CHECKSIG",
                        "desc": "addr(mmTPoijZbv5sLkCpbG6JkjFkWR89WCJL7G)#ajysks2a",
                        "hex": "76a914412463039be25be1bef6e6dbc5eb8eb18cf9569488ac",
                        "address": "mmTPoijZbv5sLkCpbG6JkjFkWR89WCJL7G",
                        "type": "pubkeyhash",
                    },
                },
            ],
            "hex": "0200000001027ea0a42e848c46957ad0c7e1bc91b3e39cbb6e3d256eba56a9c5d01ccee333010000006a4730440220087bd28db6494b706e59a8e019a00f98b47e04abc77c0aa1b6abdf9c79039c6a0220680eec608563c7827e69d50d199652e4e4ca61a1c6eba3711e87180658e4dde7012103a3770379e091cf67ee8a30752c4df2b5bcc61e2bca1e061da78438f18efe8be6ffffffff020000000000000000366a34696f6e3a312e516d5a5a6534715150626774314d68453645534771464d57763855786f59505768735654355a59627535756d69477c311e03000000001976a914412463039be25be1bef6e6dbc5eb8eb18cf9569488ac00000000",
            "blockhash": "0000000056ed6b0f69fb51d0a690b78b1ffaf44ef01f1380d3528fc430903f76",
            "confirmations": 2996,
            "time": 1737479508,
            "blocktime": 1737479508,
        },
    )

    helpers.setup_bitcoinutils("testnet")
    assert (
        bitcoind.search_pubkey_in_transactions(
            "mmTPoijZbv5sLkCpbG6JkjFkWR89WCJL7G",
            ["c9affbbc45a8749dcb96632356976578fa9f72d4578a34b6bba23e9021b30b32"],
        )
        == "03a3770379e091cf67ee8a30752c4df2b5bcc61e2bca1e061da78438f18efe8be6"
    )
    assert (
        bitcoind.search_pubkey_in_transactions(
            "tb1qv9g0n4qltu9hss0khegwmg94lxn6sy6haqhj7a",
            ["c9affbbc45a8749dcb96632356976578fa9f72d4578a34b6bba23e9021b30b32"],
        )
        is None
    )
    helpers.setup_bitcoinutils("regtest")


def test_search_pubkey_in_transactions_p2pk(monkeypatch):
    monkeypatch.setattr(
        "counterpartycore.lib.backend.bitcoind.getrawtransaction",
        lambda x, y: {
            "txid": "c9affbbc45a8749dcb96632356976578fa9f72d4578a34b6bba23e9021b30b32",
            "hash": "c9affbbc45a8749dcb96632356976578fa9f72d4578a34b6bba23e9021b30b32",
            "version": 2,
            "size": 254,
            "vsize": 254,
            "weight": 1016,
            "locktime": 0,
            "vin": [
                {
                    "txid": "33e3ce1cd0c5a956ba6e253d6ebb9ce3b391bce1c7d07a95468c842ea4a07e02",
                    "vout": 1,
                    "scriptSig": {
                        "asm": "30440220087bd28db6494b706e59a8e019a00f98b47e04abc77c0aa1b6abdf9c79039c6a0220680eec608563c7827e69d50d199652e4e4ca61a1c6eba3711e87180658e4dde7[ALL] 03a3770379e091cf67ee8a30752c4df2b5bcc61e2bca1e061da78438f18efe8be6",
                        "hex": "4730440220087bd28db6494b706e59a8e019a00f98b47e04abc77c0aa1b6abdf9c79039c6a0220680eec608563c7827e69d50d199652e4e4ca61a1c6eba3711e87180658e4dde7012103a3770379e091cf67ee8a30752c4df2b5bcc61e2bca1e061da78438f18efe8be6",
                    },
                    "sequence": 4294967295,
                }
            ],
            "vout": [
                {
                    "value": 0.00000000,
                    "n": 0,
                    "scriptPubKey": {
                        "asm": "OP_RETURN 696f6e3a312e516d5a5a6534715150626774314d68453645534771464d57763855786f59505768735654355a59627535756d6947",
                        "desc": "raw(6a34696f6e3a312e516d5a5a6534715150626774314d68453645534771464d57763855786f59505768735654355a59627535756d6947)#6k5z85th",
                        "hex": "6a34696f6e3a312e516d5a5a6534715150626774314d68453645534771464d57763855786f59505768735654355a59627535756d6947",
                        "type": "nulldata",
                    },
                },
                {
                    "value": 0.52310396,
                    "n": 1,
                    "scriptPubKey": {
                        "asm": "OP_PUSHBYTES_65 049464205950188c29d377eebca6535e0f3699ce4069ecd77ffebfbd0bcf95e3c134cb7d2742d800a12df41413a09ef87a80516353a2f0a280547bb5512dc03da8 OP_CHECKSIG",
                        "desc": "addr(ms1J6ZT5X2n7vRiDdoJeNomprGsTrSEXUd)#ajysks2a",
                        "hex": "76a914412463039be25be1bef6e6dbc5eb8eb18cf9569488ac",
                        "address": "ms1J6ZT5X2n7vRiDdoJeNomprGsTrSEXUd",
                        "type": "p2pk",
                    },
                },
            ],
            "hex": "0200000001027ea0a42e848c46957ad0c7e1bc91b3e39cbb6e3d256eba56a9c5d01ccee333010000006a4730440220087bd28db6494b706e59a8e019a00f98b47e04abc77c0aa1b6abdf9c79039c6a0220680eec608563c7827e69d50d199652e4e4ca61a1c6eba3711e87180658e4dde7012103a3770379e091cf67ee8a30752c4df2b5bcc61e2bca1e061da78438f18efe8be6ffffffff020000000000000000366a34696f6e3a312e516d5a5a6534715150626774314d68453645534771464d57763855786f59505768735654355a59627535756d69477c311e03000000001976a914412463039be25be1bef6e6dbc5eb8eb18cf9569488ac00000000",
            "blockhash": "0000000056ed6b0f69fb51d0a690b78b1ffaf44ef01f1380d3528fc430903f76",
            "confirmations": 2996,
            "time": 1737479508,
            "blocktime": 1737479508,
        },
    )

    helpers.setup_bitcoinutils("testnet")
    assert (
        bitcoind.search_pubkey_in_transactions(
            "ms1J6ZT5X2n7vRiDdoJeNomprGsTrSEXUd",
            ["c9affbbc45a8749dcb96632356976578fa9f72d4578a34b6bba23e9021b30b32"],
        )
        == "049464205950188c29d377eebca6535e0f3699ce4069ecd77ffebfbd0bcf95e3c134cb7d2742d800a12df41413a09ef87a80516353a2f0a280547bb5512dc03da8"
    )
    assert (
        bitcoind.search_pubkey_in_transactions(
            "tb1qv9g0n4qltu9hss0khegwmg94lxn6sy6haqhj7a",
            ["c9affbbc45a8749dcb96632356976578fa9f72d4578a34b6bba23e9021b30b32"],
        )
        is None
    )
    helpers.setup_bitcoinutils("regtest")


def test_get_vin_info(monkeypatch):
    monkeypatch.setattr(
        bitcoind,
        "get_decoded_transaction",
        lambda *args, **kwargs: {
            "vout": [
                {"value": 1, "script_pub_key": "76a914412463039be25be1bef6e6dbc5eb8eb18cf9569488ac"}
            ]
        },
    )
    assert original_get_vin_info({"hash": "hash", "n": 0}) == (
        1,
        "76a914412463039be25be1bef6e6dbc5eb8eb18cf9569488ac",
        False,
    )


def test_get_vin_info_legacy(monkeypatch):
    monkeypatch.setattr(
        bitcoind,
        "get_decoded_transaction",
        lambda *args, **kwargs: {
            "vout": [
                {"value": 1, "script_pub_key": "76a914412463039be25be1bef6e6dbc5eb8eb18cf9569488ac"}
            ]
        },
    )
    assert bitcoind.get_vin_info_legacy({"hash": "hash", "n": 0}) == (
        1,
        "76a914412463039be25be1bef6e6dbc5eb8eb18cf9569488ac",
        False,
    )


# ---------------------------------------------------------------------------
# Inscription reveal transactions resolve their source one hop further back: to
# the output that funded the *commit* transaction, not to the commit output the
# reveal spends. The Rust deserializer normally does that rewrite and returns it
# as `vin["info"]`; when its batch RPC call fails it returns no `info`, and the
# Python fallback must reproduce the rewrite instead of resolving the input
# normally -- otherwise this node computes a different `source` (and `fee`) than
# every node whose RPC succeeded, and forks the ledger silently.
# ---------------------------------------------------------------------------
COMMIT_TXID = "aa" * 32
FUNDING_TXID = "bb" * 32
OTHER_TXID = "cc" * 32


def reveal_decoded_tx(vins):
    # parsed_vouts = (destinations, btc_amount, fee, data, potential_dispensers, is_reveal_tx)
    return {"vin": vins, "parsed_vouts": ([], 0, 0, b"data", [], True)}


def commit_transaction(vin_hash=FUNDING_TXID, vin_n=3):
    return {"vin": [{"hash": vin_hash, "n": vin_n}], "vout": []}


def test_get_reveal_prevouts_points_at_the_commit_parent(monkeypatch):
    monkeypatch.setattr(
        bitcoind, "get_decoded_transaction", lambda *args, **kwargs: commit_transaction()
    )
    decoded_tx = reveal_decoded_tx([{"hash": COMMIT_TXID, "n": 0, "info": None}])
    assert original_get_reveal_prevouts(decoded_tx) == [(FUNDING_TXID, 3)]


def test_get_reveal_prevouts_mirrors_rust_for_extra_inputs(monkeypatch):
    """The Rust rewrite keys the output index off the *resolved* prevout txid, so
    any other input spending the same funding transaction also uses the commit
    parent's output index. Reproduce that exactly, quirk included."""
    monkeypatch.setattr(
        bitcoind, "get_decoded_transaction", lambda *args, **kwargs: commit_transaction()
    )
    decoded_tx = reveal_decoded_tx(
        [
            {"hash": COMMIT_TXID, "n": 0, "info": None},
            {"hash": FUNDING_TXID, "n": 7, "info": None},
            {"hash": OTHER_TXID, "n": 1, "info": None},
        ]
    )
    assert original_get_reveal_prevouts(decoded_tx) == [
        (FUNDING_TXID, 3),
        (FUNDING_TXID, 3),
        (OTHER_TXID, 1),
    ]


def test_get_reveal_prevouts_no_override_for_coinbase_commit(monkeypatch):
    """A coinbase has one null-prevout input but no funding transaction."""
    monkeypatch.setattr(
        bitcoind,
        "get_decoded_transaction",
        lambda *args, **kwargs: {
            "coinbase": True,
            "vin": [{"hash": "00" * 32, "n": 0xFFFFFFFF}],
            "vout": [],
        },
    )
    decoded_tx = reveal_decoded_tx([{"hash": COMMIT_TXID, "n": 0, "info": None}])
    assert original_get_reveal_prevouts(decoded_tx) is None


def test_get_reveal_prevouts_error_halts_during_catchup(monkeypatch):
    """A backend failure on the commit lookup must halt, exactly like any other
    unresolvable prevout -- never fall back to resolving the commit output."""

    def raise_error(*args, **kwargs):
        raise exceptions.BitcoindRPCError("No such mempool or blockchain transaction")

    monkeypatch.setattr(bitcoind, "get_decoded_transaction", raise_error)
    monkeypatch.setattr(bitcoind.CurrentState, "parsing_mempool", lambda self: False)
    monkeypatch.setattr(bitcoind.CurrentState, "stopping", lambda self: False)

    decoded_tx = reveal_decoded_tx([{"hash": COMMIT_TXID, "n": 0, "info": None}])
    with pytest.raises(exceptions.BitcoindRPCError, match="Refusing to silently skip") as exc:
        original_get_reveal_prevouts(decoded_tx)
    assert COMMIT_TXID in str(exc.value)


def test_get_reveal_prevouts_error_skips_in_mempool(monkeypatch):
    def raise_error(*args, **kwargs):
        raise exceptions.BitcoindRPCError

    monkeypatch.setattr(bitcoind, "get_decoded_transaction", raise_error)
    monkeypatch.setattr(bitcoind.CurrentState, "parsing_mempool", lambda self: True)

    decoded_tx = reveal_decoded_tx([{"hash": COMMIT_TXID, "n": 0, "info": None}])
    with pytest.raises(exceptions.DecodeError, match="vin not found"):
        original_get_reveal_prevouts(decoded_tx, no_retry=True)


def test_get_vin_info_uses_the_prevout_override(monkeypatch):
    """The fallback must fetch the overridden prevout, not the input's own."""
    fetched = {}

    def fake_get_decoded_transaction(tx_hash, *args, **kwargs):
        fetched["tx_hash"] = tx_hash
        return {
            "vout": [
                {"value": 0, "script_pub_key": "00"},
                {"value": 0, "script_pub_key": "00"},
                {"value": 0, "script_pub_key": "00"},
                {
                    "value": 42,
                    "script_pub_key": "76a914412463039be25be1bef6e6dbc5eb8eb18cf9569488ac",
                },
            ],
            "segwit": False,
        }

    monkeypatch.setattr(bitcoind, "get_decoded_transaction", fake_get_decoded_transaction)
    assert original_get_vin_info(
        {"hash": COMMIT_TXID, "n": 0, "info": None}, prevout=(FUNDING_TXID, 3)
    ) == (42, "76a914412463039be25be1bef6e6dbc5eb8eb18cf9569488ac", False)
    assert fetched["tx_hash"] == FUNDING_TXID


def test_get_vin_info_prefers_the_override_over_a_stale_info(monkeypatch):
    """An override only exists when the deserializer failed to resolve the reveal
    as a whole -- and in that state it recorded no `commit_parent_txid`, so any
    `info` it *did* return was computed at the input's own output index instead
    of the commit parent's. A node whose RPC succeeded uses the commit parent's.
    So the override must win over `info`, or that difference silently reaches
    `source` and `fee`."""
    fetched = {}

    def fake_get_decoded_transaction(tx_hash, *args, **kwargs):
        fetched["tx_hash"] = tx_hash
        return {
            "vout": [{"value": 0, "script_pub_key": "00"}] * 3
            + [
                {
                    "value": 42,
                    "script_pub_key": "76a914412463039be25be1bef6e6dbc5eb8eb18cf9569488ac",
                }
            ],
            "segwit": False,
        }

    monkeypatch.setattr(bitcoind, "get_decoded_transaction", fake_get_decoded_transaction)
    stale = {
        "hash": FUNDING_TXID,
        "n": 7,
        "info": {"value": 7, "script_pub_key": "0011", "is_segwit": True},
    }
    assert original_get_vin_info(stale, prevout=(FUNDING_TXID, 3)) == (
        42,
        "76a914412463039be25be1bef6e6dbc5eb8eb18cf9569488ac",
        False,
    )
    assert fetched["tx_hash"] == FUNDING_TXID


def test_get_vin_info_uses_info_when_there_is_no_override(monkeypatch):
    """The normal path: the deserializer resolved everything, so no override is
    produced and no extra RPC round-trip happens."""

    def fail(*args, **kwargs):
        raise AssertionError("should not hit the backend")

    monkeypatch.setattr(bitcoind, "get_decoded_transaction", fail)
    vin = {
        "hash": COMMIT_TXID,
        "n": 0,
        "info": {"value": 7, "script_pub_key": "0011", "is_segwit": True},
    }
    assert original_get_vin_info(vin) == (7, "0011", True)


def test_get_vin_info_legacy_error_halts_during_catchup(monkeypatch):
    """During catch-up (a confirmed block) a failure to resolve the parent
    transaction must HALT (raise), never be swallowed into a silent skip.
    Silently skipping a confirmed Counterparty tx forks the ledger -- this is
    the regression that caused the block 510556 divergence. The diagnostic must
    point operators at the cause (parent txid + `txindex`)."""

    def raise_error(*args, **kwargs):
        raise exceptions.BitcoindRPCError("No such mempool or blockchain transaction")

    monkeypatch.setattr(bitcoind, "get_decoded_transaction", raise_error)
    monkeypatch.setattr(bitcoind.CurrentState, "parsing_mempool", lambda self: False)
    monkeypatch.setattr(bitcoind.CurrentState, "stopping", lambda self: False)

    parent_txid = "fba2aa8d334a6c74eaa8b0998be6c29477ff4d927449e9a07efa0ec374fc73bf"
    with pytest.raises(exceptions.BitcoindRPCError, match="Refusing to silently skip") as exc:
        bitcoind.get_vin_info_legacy({"hash": parent_txid, "n": 1})
    assert parent_txid in str(exc.value)
    assert "txindex" in str(exc.value)


def test_get_vin_info_legacy_error_skips_in_mempool(monkeypatch):
    """While parsing the mempool an unresolvable parent is acceptable: the
    *unconfirmed* tx is skipped (DecodeError) and a warning is logged. It is
    re-evaluated once it confirms."""

    def raise_error(*args, **kwargs):
        raise exceptions.BitcoindRPCError

    monkeypatch.setattr(bitcoind, "get_decoded_transaction", raise_error)
    monkeypatch.setattr(bitcoind.CurrentState, "parsing_mempool", lambda self: True)

    parent_txid = "fba2aa8d334a6c74eaa8b0998be6c29477ff4d927449e9a07efa0ec374fc73bf"
    with patch.object(bitcoind.logger, "warning") as mock_warning:
        with pytest.raises(exceptions.DecodeError, match="vin not found"):
            bitcoind.get_vin_info_legacy({"hash": parent_txid, "n": 1})

    mock_warning.assert_called_once()
    logged_message = mock_warning.call_args[0][0] % mock_warning.call_args[0][1:]
    assert parent_txid in logged_message


def test_get_vin_info_falls_back_to_legacy(monkeypatch):
    """When Rust VIN info is None, get_vin_info falls back to legacy lookup."""
    monkeypatch.setattr(
        bitcoind,
        "get_decoded_transaction",
        lambda *args, **kwargs: {
            "vout": [
                {
                    "value": 10554,
                    "script_pub_key": "76a9140132c2887759f123166b3048b5ec599ea0d5b8f988ac",
                }
            ]
        },
    )
    vin = {
        "hash": "01f38776b07990118cb3720b9143adbde3725af12e0394cdd02c36458c6b3a03",
        "n": 0,
        "info": None,
    }
    value, script_pub_key, is_segwit = original_get_vin_info(vin)
    assert value == 10554
    assert script_pub_key == "76a9140132c2887759f123166b3048b5ec599ea0d5b8f988ac"
    assert is_segwit is False


def test_get_vin_info_fallback_halts_during_catchup(monkeypatch):
    """When Rust VIN info is None AND the legacy fallback also fails during
    catch-up, the node must HALT rather than silently skip the confirmed
    transaction. This is the scenario that silently forked a user's ledger at
    block 510556."""

    def raise_error(*args, **kwargs):
        raise exceptions.BitcoindRPCError("No such mempool or blockchain transaction")

    monkeypatch.setattr(bitcoind, "get_decoded_transaction", raise_error)
    monkeypatch.setattr(bitcoind.CurrentState, "parsing_mempool", lambda self: False)
    monkeypatch.setattr(bitcoind.CurrentState, "stopping", lambda self: False)

    parent_txid = "01f38776b07990118cb3720b9143adbde3725af12e0394cdd02c36458c6b3a03"
    vin_without_info = {"hash": parent_txid, "n": 1, "info": None}

    with pytest.raises(exceptions.BitcoindRPCError, match="Refusing to silently skip") as exc:
        original_get_vin_info(vin_without_info)
    assert parent_txid in str(exc.value)


def test_reset_caches_clears_dicts():
    """reset_caches() must clear TRANSACTIONS_CACHE and BLOCKS_CACHE so that
    a reorg does not leave block-indexed deserialised data behind."""
    bitcoind.TRANSACTIONS_CACHE["sentinel_tx"] = {"foo": "bar"}
    bitcoind.BLOCKS_CACHE[123] = {"baz": "qux"}

    bitcoind.reset_caches()

    assert "sentinel_tx" not in bitcoind.TRANSACTIONS_CACHE
    assert 123 not in bitcoind.BLOCKS_CACHE


def test_get_multisig_address_from_script_pub_key():
    old_address_version = config.ADDRESSVERSION
    config.ADDRESSVERSION = config.ADDRESSVERSION_MAINNET
    try:
        address = bitcoind.get_multisig_address_from_script_pub_key(multisig_script_pub_key())
    finally:
        config.ADDRESSVERSION = old_address_version

    assert address == MULTISIG_ADDRESS


def test_get_utxo_address_and_value_supports_multisig_when_protocol_enabled(monkeypatch):
    def mock_getrawtransaction(*args, **kwargs):
        return {"vout": [{"scriptPubKey": multisig_script_pub_key(), "value": 0.001}]}

    old_address_version = config.ADDRESSVERSION
    config.ADDRESSVERSION = config.ADDRESSVERSION_MAINNET
    clear_get_utxo_address_and_value_cache()
    monkeypatch.setattr(bitcoind, "getrawtransaction", mock_getrawtransaction)
    try:
        assert ORIGINAL_GET_UTXO_ADDRESS_AND_VALUE("multisig-txid:0") == (
            MULTISIG_ADDRESS,
            0.001,
        )
    finally:
        clear_get_utxo_address_and_value_cache()
        config.ADDRESSVERSION = old_address_version


def test_get_utxo_address_and_value_rejects_multisig_when_protocol_disabled(monkeypatch):
    def mock_getrawtransaction(*args, **kwargs):
        return {"vout": [{"scriptPubKey": multisig_script_pub_key(), "value": 0.001}]}

    old_address_version = config.ADDRESSVERSION
    config.ADDRESSVERSION = config.ADDRESSVERSION_MAINNET
    clear_get_utxo_address_and_value_cache()
    monkeypatch.setattr(bitcoind, "getrawtransaction", mock_getrawtransaction)
    try:
        with ProtocolChangesDisabled(["multisig_utxo_addresses"]):
            with pytest.raises(exceptions.InvalidUTXOError, match="vout does not have an address"):
                ORIGINAL_GET_UTXO_ADDRESS_AND_VALUE("legacy-multisig-txid:0")
    finally:
        clear_get_utxo_address_and_value_cache()
        config.ADDRESSVERSION = old_address_version


def test_safe_get_utxo_address_returns_unknown_only_for_address_less_output(monkeypatch):
    """A *resolved* output with no decodable address is deterministic across
    nodes: safe_get_utxo_address returns the consensus "unknown" sentinel."""

    def raise_invalid(utxo, no_retry=False):
        raise exceptions.InvalidUTXOError("vout does not have an address")

    monkeypatch.setattr(bitcoind, "get_utxo_address_and_value", raise_invalid)
    assert bitcoind.safe_get_utxo_address("addressless-txid:0") == "unknown"


def test_safe_get_utxo_address_halts_on_rpc_failure(monkeypatch):
    """A transient RPC failure is node-local and must NOT be silently turned into
    the consensus "unknown" sentinel (that would fork the ledger). It propagates
    as BitcoindRPCError so the parser halts and retries instead."""

    def raise_rpc(utxo, no_retry=False):
        raise exceptions.BitcoindRPCError("Could not connect to bitcoind")

    monkeypatch.setattr(bitcoind, "get_utxo_address_and_value", raise_rpc)
    with pytest.raises(exceptions.BitcoindRPCError):
        bitcoind.safe_get_utxo_address("some-txid:0")


def test_is_valid_utxo_false_on_rpc_failure(monkeypatch):
    """Compose-time validation reports an unresolvable UTXO as invalid rather
    than propagating the RPC error."""

    def raise_rpc(utxo, no_retry=False):
        raise exceptions.BitcoindRPCError("No such mempool or blockchain transaction")

    monkeypatch.setattr(bitcoind, "get_utxo_address_and_value", raise_rpc)
    assert bitcoind.is_valid_utxo("nonexistent-txid:0") is False


def test_reset_caches_handles_missing_lru_cache_clear(monkeypatch):
    """Test fixtures monkey-patch lru_cache wrappers with plain functions
    that don't carry a `cache_clear` attribute. reset_caches() must guard
    against this with hasattr() instead of raising AttributeError."""

    def fake_func(*args, **kwargs):
        return None

    monkeypatch.setattr(bitcoind, "getrawtransaction", fake_func)
    monkeypatch.setattr(bitcoind, "get_utxo_address_and_value", fake_func)

    assert not hasattr(fake_func, "cache_clear")

    bitcoind.reset_caches()


# ---------------------------------------------------------------------------
# Bounded backend RPC retries / overload protection (issue #3459)
# ---------------------------------------------------------------------------


def make_failing_post(fail_times, call_log, exc=requests.exceptions.ConnectionError):
    """Return a ``requests.post`` replacement that raises ``exc`` for the first
    ``fail_times`` calls, then returns a valid response. Records every call in
    ``call_log`` so tests can assert the number of attempts."""

    def _post(*args, **kwargs):
        call_log.append(1)
        if len(call_log) <= fail_times:
            raise exc("backend unavailable")
        payload = json.loads(kwargs["data"])
        if isinstance(payload, list):
            # Shaped like a real verbose `getrawtransaction` result: the batch
            # path now checks it (see `check_raw_transaction_result`).
            return MockResponse(
                200,
                [{"id": item["id"], "result": {"txid": "ok", "vout": []}} for item in payload],
            )
        return MockResponse(200, {"result": "ok"})

    return _post


@pytest.mark.parametrize(
    "exc",
    [requests.exceptions.ConnectionError, requests.exceptions.ReadTimeout],
    ids=["connection_refused", "slow_response"],
)
def test_rpc_api_request_fails_fast(monkeypatch, exc):
    """A synchronous API request must fail fast (single attempt) instead of
    entering the unbounded connection-retry loop that would pin a worker."""
    monkeypatch.setattr(bitcoind, "is_api_request", lambda: True)
    calls = []
    monkeypatch.setattr("requests.post", make_failing_post(1_000, calls, exc=exc))

    with pytest.raises(exceptions.BitcoindRPCError):
        bitcoind.rpc("getblockcount", [])

    assert len(calls) == 1


@pytest.mark.parametrize(
    "exc",
    [requests.exceptions.ConnectionError, requests.exceptions.ReadTimeout],
    ids=["connection_refused", "slow_response"],
)
def test_getrawtransaction_batch_api_request_fails_fast(monkeypatch, exc):
    """Regression for issue #3459: the batch RPC path used to ignore
    is_api_request() and always call rpc_call(), retrying forever and pinning
    the API worker. It must now fail fast for API requests, exactly like the
    single-call dispatcher."""
    monkeypatch.setattr(bitcoind, "is_api_request", lambda: True)
    calls = []
    monkeypatch.setattr("requests.post", make_failing_post(1_000, calls, exc=exc))

    with pytest.raises(exceptions.BitcoindRPCError):
        bitcoind.getrawtransaction_batch(["deadbeef"], verbose=True)

    assert len(calls) == 1


def test_getrawtransaction_batch_no_retry_flag_fails_fast(monkeypatch):
    """Explicit no_retry=True (e.g. mempool parsing) must also fail fast even
    outside an API context."""
    monkeypatch.setattr(bitcoind, "is_api_request", lambda: False)
    calls = []
    monkeypatch.setattr("requests.post", make_failing_post(1_000, calls))

    with pytest.raises(exceptions.BitcoindRPCError):
        bitcoind.getrawtransaction_batch(["deadbeef"], verbose=True, no_retry=True)

    assert len(calls) == 1


def test_rpc_call_parser_retries_then_recovers(monkeypatch):
    """The parser/indexing path keeps retrying a transiently-failing backend
    (consensus correctness) and succeeds once the backend recovers."""
    monkeypatch.setattr(bitcoind, "is_api_request", lambda: False)
    # don't actually sleep between retries
    monkeypatch.setattr(bitcoind, "interruptible_sleep", lambda *a, **k: True)
    calls = []
    monkeypatch.setattr("requests.post", make_failing_post(3, calls))

    result = bitcoind.rpc("getblockcount", [])

    assert result == "ok"
    assert len(calls) == 4  # 3 transient failures + 1 success


def test_batch_parser_retries_then_recovers(monkeypatch):
    """Same intermittent-recovery guarantee for the batch path on the parser
    side."""
    monkeypatch.setattr(bitcoind, "is_api_request", lambda: False)
    monkeypatch.setattr(bitcoind, "interruptible_sleep", lambda *a, **k: True)
    calls = []
    monkeypatch.setattr("requests.post", make_failing_post(2, calls))

    result = bitcoind.getrawtransaction_batch(["deadbeef"], verbose=True, return_dict=True)

    assert result == {"deadbeef": {"txid": "ok", "vout": []}}
    assert len(calls) == 3  # 2 transient failures + 1 success


def test_request_timeout_uses_connect_tuple(monkeypatch):
    """request_timeout() returns a (connect, read) tuple when a connect timeout
    is configured, so an unreachable backend fails the connect quickly."""
    monkeypatch.setattr(config, "BACKEND_CONNECT_TIMEOUT", 5)
    monkeypatch.setattr(config, "REQUESTS_TIMEOUT", 20)
    assert bitcoind.request_timeout() == (5, 20)

    monkeypatch.setattr(config, "BACKEND_CONNECT_TIMEOUT", None)
    assert bitcoind.request_timeout() == 20


def test_rpc_passes_connect_timeout_to_requests(monkeypatch):
    """The connect timeout must actually reach requests.post."""
    monkeypatch.setattr(bitcoind, "is_api_request", lambda: False)
    monkeypatch.setattr(config, "BACKEND_CONNECT_TIMEOUT", 3)
    captured = {}

    def _post(*args, **kwargs):
        captured["timeout"] = kwargs["timeout"]
        return MockResponse(200, {"result": "ok"})

    monkeypatch.setattr("requests.post", _post)
    bitcoind.rpc("getblockcount", [])
    assert captured["timeout"] == (3, config.REQUESTS_TIMEOUT)


def test_retry_backoff_is_bounded_and_jittered(monkeypatch):
    """Backoff grows with the attempt count but stays within [base, cap], and
    is randomized so recovering nodes do not reconnect in lockstep."""
    monkeypatch.setattr(config, "BACKEND_RETRY_BASE_SLEEP", 1)
    monkeypatch.setattr(config, "BACKEND_RETRY_MAX_SLEEP", 30)
    values = set()
    for tries in range(1, 60):
        backoff = bitcoind.retry_backoff(tries)
        assert 1 <= backoff <= 30
        values.add(backoff)
    # jitter should produce a spread of distinct values, not a constant
    assert len(values) > 1


def test_skip_rpc_retry(monkeypatch):
    monkeypatch.setattr(bitcoind, "is_api_request", lambda: False)
    assert bitcoind.skip_rpc_retry(no_retry=False) is False
    assert bitcoind.skip_rpc_retry(no_retry=True) is True
    monkeypatch.setattr(bitcoind, "is_api_request", lambda: True)
    assert bitcoind.skip_rpc_retry(no_retry=False) is True


# ---------------------------------------------------------------------------
# Per-request backend RPC fan-out budget (issue #3461)
# ---------------------------------------------------------------------------


@pytest.fixture
def rpc_budget_reset():
    # The budget lives on the (pytest) thread; always disarm after the test so
    # armed state never leaks into unrelated tests running on the same thread.
    yield
    bitcoind.end_api_rpc_accounting()


def _always_ok_post():
    """requests.post replacement that always returns a valid response, handling
    both single (dict) and batch (list) payloads."""
    return make_failing_post(0, [])


def test_rpc_accounting_counts_actual_calls(monkeypatch, rpc_budget_reset):
    monkeypatch.setattr("requests.post", _always_ok_post())
    bitcoind.begin_api_rpc_accounting(10)
    for _ in range(4):
        bitcoind.rpc("getblockcount", [])
    assert bitcoind.end_api_rpc_accounting() == 4


def test_rpc_accounting_rejects_over_budget(monkeypatch, rpc_budget_reset):
    monkeypatch.setattr("requests.post", _always_ok_post())
    bitcoind.begin_api_rpc_accounting(2)
    bitcoind.rpc("getblockcount", [])
    bitcoind.rpc("getblockcount", [])
    with pytest.raises(exceptions.ApiRPCBudgetExceededError) as exc_info:
        bitcoind.rpc("getblockcount", [])
    # message names the limit so the client error is actionable
    assert "2" in str(exc_info.value)


def test_rpc_accounting_batch_counts_per_transaction(monkeypatch, rpc_budget_reset):
    monkeypatch.setattr("requests.post", _always_ok_post())
    # a batch of 4 hashes under a budget of 5 consumes 4 (one call per tx, not per POST)
    bitcoind.begin_api_rpc_accounting(5)
    bitcoind.getrawtransaction_batch(["a", "b", "c", "d"], verbose=True, no_retry=True)
    assert bitcoind.end_api_rpc_accounting() == 4


def test_rpc_accounting_batch_over_budget_rejected(monkeypatch, rpc_budget_reset):
    monkeypatch.setattr("requests.post", _always_ok_post())
    bitcoind.begin_api_rpc_accounting(3)
    with pytest.raises(exceptions.ApiRPCBudgetExceededError):
        bitcoind.getrawtransaction_batch(["a", "b", "c", "d"], verbose=True, no_retry=True)


def test_rpc_accounting_cache_hits_are_free(monkeypatch, rpc_budget_reset):
    bitcoind.getrawtransaction.cache_clear()
    monkeypatch.setattr("requests.post", _always_ok_post())
    bitcoind.begin_api_rpc_accounting(1)
    tx_hash = "aa" * 32
    bitcoind.getrawtransaction(tx_hash)  # first: real backend call, consumes 1
    bitcoind.getrawtransaction(tx_hash)  # second: lru_cache hit, free (else budget of 1 trips)
    assert bitcoind.end_api_rpc_accounting() == 1
    bitcoind.getrawtransaction.cache_clear()


def test_rpc_accounting_unarmed_is_noop(monkeypatch):
    """Parser threads (and any thread that never armed the budget) are never
    bounded: many backend calls neither raise nor are capped."""
    monkeypatch.setattr("requests.post", _always_ok_post())
    bitcoind.end_api_rpc_accounting()  # ensure disarmed (remaining is None)
    for _ in range(50):
        bitcoind.rpc("getblockcount", [])  # no ApiRPCBudgetExceededError


def test_rpc_accounting_zero_is_unlimited_but_counts(monkeypatch, rpc_budget_reset):
    monkeypatch.setattr("requests.post", _always_ok_post())
    bitcoind.begin_api_rpc_accounting(0)  # 0 = unlimited
    for _ in range(50):
        bitcoind.rpc("getblockcount", [])  # never raises
    assert bitcoind.end_api_rpc_accounting() == 50  # still counted for telemetry


def test_rpc_accounting_retry_recursion_counts_once(monkeypatch, rpc_budget_reset):
    """rpc_call retries backend-warming errors (-28) by recursing with the same
    payload; the budget must count that payload once, not once per retry."""
    monkeypatch.setattr(bitcoind, "is_api_request", lambda: False)
    monkeypatch.setattr(bitcoind, "interruptible_sleep", lambda *a, **k: True)
    # -28 twice, then success (mock_requests_post handles return_code_28 / return_200)
    calls = []

    def _post(*args, **kwargs):
        calls.append(1)
        if len(calls) <= 2:
            return MockResponse(200, {"error": {"message": "Error 28", "code": -28}})
        return MockResponse(200, {"result": "ok"})

    monkeypatch.setattr("requests.post", _post)
    bitcoind.begin_api_rpc_accounting(1)  # budget of 1: a double-count would trip it
    assert bitcoind.rpc("getblockcount", []) == "ok"
    assert bitcoind.end_api_rpc_accounting() == 1


# ---------------------------------------------------------------------------
# A malformed *backend response* is an infrastructure failure, never a data
# error: `gettxinfo.MALFORMED_TRANSACTION_ERRORS` absorbs KeyError/TypeError as
# "not a Counterparty transaction", so a KeyError escaping rpc_call would make
# the node whose backend glitched silently drop a real transaction while healthy
# nodes parse it. Every shape below must surface as BitcoindRPCError.
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "method",
    [
        "return_empty",  # 200 body with neither "result" nor "error"
        "return_none_result",  # {"result": null}
        "return_error_without_message",  # error object with no "message"
        "return_error_not_a_dict",  # error that is neither str nor dict
    ],
)
def test_rpc_call_malformed_response_raises_backend_error(init_mock, method):
    with pytest.raises(exceptions.BitcoindRPCError):
        bitcoind.rpc(method, [])


def test_rpc_call_malformed_response_is_outside_the_parser_safety_net(init_mock):
    """The net must let these through; assert the type relationship directly so
    a future widening of MALFORMED_TRANSACTION_ERRORS trips this test."""
    with pytest.raises(exceptions.BitcoindRPCError) as exc_info:
        bitcoind.rpc("return_empty", [])
    assert not isinstance(exc_info.value, gettxinfo.MALFORMED_TRANSACTION_ERRORS)


def test_rpc_call_batch_response_is_returned_unchanged(init_mock):
    """A batch reply is a list and each element carries its own result/error;
    getrawtransaction_batch() filters those itself."""
    assert bitcoind.rpc("return_json_list_at_top_level", []) == [{"result": "ok", "id": 0}]


# ---------------------------------------------------------------------------
# A backend result that is *shaped* wrong. `rpc_call()` validates the JSON-RPC
# envelope; nothing validated what the method put in `result`. A malformed
# non-null result reached the native deserializer and failed there as a pyo3
# `TypeError`/`ValueError` -- data-shaped errors that `get_vin_info_legacy()`
# does not catch (it catches only `BitcoindRPCError`) and that
# `gettxinfo.MALFORMED_TRANSACTION_ERRORS` then absorbs as "not a Counterparty
# transaction". The node whose backend glitched would silently drop a confirmed
# transaction that healthy nodes parse: the block 510556 fork class, one
# boundary further out than the envelope checks.
# ---------------------------------------------------------------------------
def _post_returning(result):
    def _post(*args, **kwargs):
        payload = json.loads(kwargs["data"])
        if isinstance(payload, list):
            return MockResponse(200, [{"id": item["id"], "result": result} for item in payload])
        return MockResponse(200, {"result": result})

    return _post


@pytest.mark.parametrize(
    "bad_result", [{"txid": "ok"}, 12345, ["00"], True], ids=["dict", "int", "list", "bool"]
)
def test_getrawtransaction_rejects_a_malformed_result(monkeypatch, bad_result):
    bitcoind.getrawtransaction.cache_clear()
    monkeypatch.setattr(bitcoind, "is_api_request", lambda: False)
    monkeypatch.setattr("requests.post", _post_returning(bad_result))

    with pytest.raises(exceptions.BitcoindRPCError, match="Malformed"):
        bitcoind.getrawtransaction("dd" * 32)
    bitcoind.getrawtransaction.cache_clear()


def test_getrawtransaction_rejects_a_verbose_result_without_vout(monkeypatch):
    bitcoind.getrawtransaction.cache_clear()
    monkeypatch.setattr(bitcoind, "is_api_request", lambda: False)
    monkeypatch.setattr("requests.post", _post_returning({"txid": "ok"}))

    with pytest.raises(exceptions.BitcoindRPCError, match="Malformed verbose"):
        bitcoind.getrawtransaction("dd" * 32, True)
    bitcoind.getrawtransaction.cache_clear()


def test_a_malformed_result_does_not_poison_the_cache(monkeypatch):
    """The check runs before the value is cached, so one bad answer cannot make
    every later lookup of that hash fail for the life of the process."""
    bitcoind.getrawtransaction.cache_clear()
    monkeypatch.setattr(bitcoind, "is_api_request", lambda: False)
    tx_hash = "ee" * 32

    monkeypatch.setattr("requests.post", _post_returning({"txid": "ok"}))
    with pytest.raises(exceptions.BitcoindRPCError):
        bitcoind.getrawtransaction(tx_hash)

    monkeypatch.setattr("requests.post", _post_returning("0100"))
    assert bitcoind.getrawtransaction(tx_hash) == "0100"
    bitcoind.getrawtransaction.cache_clear()


def test_getrawtransaction_batch_rejects_a_malformed_member(monkeypatch):
    monkeypatch.setattr(bitcoind, "is_api_request", lambda: False)
    monkeypatch.setattr("requests.post", _post_returning("not-a-dict"))

    with pytest.raises(exceptions.BitcoindRPCError, match="Malformed verbose"):
        bitcoind.getrawtransaction_batch(["dd" * 32], verbose=True, return_dict=True)


@pytest.mark.parametrize("raw_tx", ["zzzz", "", "00"], ids=["not_hex", "empty", "truncated"])
def test_get_decoded_transaction_reports_a_decode_failure_as_infrastructure(monkeypatch, raw_tx):
    """`raw_tx` is what the backend answered, not bytes from the block being
    parsed, so failing to decode it is an infrastructure failure. Left as the
    deserializer's `ValueError` it would reach the malformed-child net and drop
    a confirmed transaction on this node alone."""
    monkeypatch.setattr(bitcoind, "getrawtransaction", lambda *a, **k: raw_tx)
    bitcoind.TRANSACTIONS_CACHE.clear()

    with pytest.raises(exceptions.BitcoindRPCError, match="Could not deserialize"):
        bitcoind.get_decoded_transaction("ff" * 32, block_index=1)


def test_a_backend_decode_failure_halts_vin_resolution_during_catchup(monkeypatch):
    """End of the chain: `get_vin_info_legacy()` catches `BitcoindRPCError` and
    applies the usual policy -- halt while parsing a confirmed block rather than
    let the transaction be silently reclassified."""
    monkeypatch.setattr(bitcoind, "getrawtransaction", lambda *a, **k: "zzzz")
    monkeypatch.setattr(bitcoind.CurrentState, "parsing_mempool", lambda self: False)
    monkeypatch.setattr(bitcoind.CurrentState, "stopping", lambda self: False)
    bitcoind.TRANSACTIONS_CACHE.clear()

    with pytest.raises(exceptions.BitcoindRPCError, match="Refusing to silently skip"):
        bitcoind.get_vin_info_legacy({"hash": "ff" * 32, "n": 0})


# ---------------------------------------------------------------------------
# `is_segwit` on the Python fallback must be computed the way the Rust fetcher
# computes it. `script.is_segwit_output()` disassembles the script, so it raised
# `DecodeError` on an empty scriptPubKey -- which `get_tx_info()` turns into "not
# a Counterparty transaction" -- where the Rust side simply reports non-witness.
# ---------------------------------------------------------------------------
def test_empty_prevout_script_is_non_witness_not_a_decode_error(monkeypatch):
    monkeypatch.setattr(
        bitcoind,
        "get_decoded_transaction",
        lambda *a, **k: {"vout": [{"value": 5, "script_pub_key": b""}], "segwit": False},
    )
    monkeypatch.setattr(bitcoind.protocol, "enabled", lambda name, **k: name == "fix_is_segwit")

    assert bitcoind.get_vin_info_legacy({"hash": COMMIT_TXID, "n": 0}) == (5, b"", False)


@pytest.mark.parametrize(
    ("script_pub_key", "expected"),
    [
        (b"", False),
        (b"\x00\x14" + b"\x11" * 20, True),  # P2WPKH
        (b"\x00\x20" + b"\x11" * 32, True),  # P2WSH
        (b"\x51\x20" + b"\x11" * 32, True),  # P2TR
        (b"\x52\x20" + b"\x11" * 32, True),  # witness v2: "UNKNOWN" to get_output_type
        (b"\x60\x02\x11\x11", True),  # witness v16, minimum length
        (b"\x51\x28" + b"\x11" * 40, True),  # maximum length
        (b"\x51\x29" + b"\x11" * 41, False),  # one byte too long
        (b"\x00\x01\x11", False),  # too short for a witness program
        (b"\x00\x14" + b"\x11" * 19, False),  # push length does not match
        (b"\x50\x20" + b"\x11" * 32, False),  # OP_RESERVED is not a witness version
        (b"\x76\xa9\x14" + b"\x11" * 20 + b"\x88\xac", False),  # P2PKH
    ],
)
def test_is_witness_program_matches_rust_bitcoin(script_pub_key, expected):
    """Byte-for-byte against rust-bitcoin 0.32's `Script::witness_version()`,
    which is what `is_witness_program()` calls in `indexer/bitcoin_client.rs`."""
    assert script.is_witness_program(script_pub_key) is expected
    assert script.is_witness_program(script_pub_key.hex()) is expected


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://user:plain@localhost:8332", "http://XXXXXXXX@localhost:8332"),
        ("https://user:ab+cd/ef==@localhost:8332", "https://XXXXXXXX@localhost:8332"),
        ("http://user:p@ss:word%20$1@localhost:8332", "http://XXXXXXXX@localhost:8332"),
        ("http://localhost:8332", "http://localhost:8332"),
        ("no-scheme-url", "no-scheme-url"),
    ],
)
def test_clean_url_for_log_redacts_special_chars(url, expected):
    assert bitcoind.clean_url_for_log(url) == expected


@pytest.mark.parametrize("password", ["plainpass", "ab+cd/ef==", "p@ss:word", "ab%20cd", "a#b?c"])
@pytest.mark.parametrize("call", [bitcoind.rpc_call, bitcoind.safe_rpc_payload])
def test_rpc_password_sent_as_is_and_never_in_url(monkeypatch, call, password):
    """The password reaches Bitcoin Core unchanged, whatever its characters, and
    stays out of the URL that `requests` quotes in its error messages."""
    sent = []

    def send(_adapter, request, **_kwargs):
        sent.append(request)
        response = requests.Response()
        response.status_code = 200
        response._content = b'{"result": 42, "error": null, "id": 0}'
        return response

    monkeypatch.setattr("requests.adapters.HTTPAdapter.send", send)
    monkeypatch.setattr(config, "BACKEND_URL", "http://bitcoind.internal:8332")
    monkeypatch.setattr(config, "BACKEND_USER", "rpcuser")
    monkeypatch.setattr(config, "BACKEND_PASSWORD", password)

    payload = {"method": "getblockcount", "params": [], "jsonrpc": "2.0", "id": 0}
    assert call(payload) == 42

    assert sent[0].url == "http://bitcoind.internal:8332/"
    scheme, credentials = sent[0].headers["Authorization"].split(" ")
    assert scheme == "Basic"
    assert base64.b64decode(credentials).decode() == f"rpcuser:{password}"
