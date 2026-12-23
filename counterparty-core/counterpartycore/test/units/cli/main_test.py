import configparser
import os
import unittest.mock as mock

import bitcoin as bitcoinlib
import pytest
from bitcoinutils import setup as bitcoinutils_setup
from counterpartycore.lib import cli, config, exceptions
from counterpartycore.lib.cli import initialise, main, setup


@pytest.fixture
def preserve_config():
    """Snapshot and restore module-level `config` attributes around tests
    that call `initialise_config` directly. Without this, tests pollute the
    global config (DATABASE, DATA_DIR, NETWORK_NAME, ...) and break later
    tests relying on the regtest paths set up by the session-scoped
    `build_dbs` fixture. `initialise_config` also selects the network of the
    Bitcoin libraries, which later tests expect to be regtest.
    """
    bitcoinutils_network = bitcoinutils_setup.get_network()
    bitcoinlib_network = bitcoinlib.params.NAME
    snapshot = {k: v for k, v in vars(config).items() if not k.startswith("__")}
    snapshot_keys = set(snapshot.keys())
    yield
    current_keys = {k for k in vars(config) if not k.startswith("__")}
    for key in current_keys - snapshot_keys:
        delattr(config, key)
    for key, value in snapshot.items():
        setattr(config, key, value)
    bitcoinutils_setup.setup(bitcoinutils_network)
    bitcoinlib.SelectParams(bitcoinlib_network)


def test_argparser_multiple_electrs_urls():
    """Test that --electrs-url can be specified multiple times."""
    parser = cli.main.arg_parser(no_config_file=True, app_name="counterparty-test")
    args = parser.parse_args(
        [
            "--regtest",
            "--electrs-url=http://first:3000",
            "--electrs-url=http://second:3000",
            "start",
        ]
    )
    assert vars(args)["electrs_url"] == ["http://first:3000", "http://second:3000"]


def test_argparser_no_electrs_url():
    """Test that omitting --electrs-url results in None."""
    parser = cli.main.arg_parser(no_config_file=True, app_name="counterparty-test")
    args = parser.parse_args(
        [
            "--regtest",
            "start",
        ]
    )
    assert vars(args)["electrs_url"] is None


def test_argparser_accepts_bootstrap_once_catch_up():
    parser = cli.main.arg_parser(no_config_file=True, app_name="counterparty-test")
    args = parser.parse_args(["start", "--catch-up=bootstrap-once"])

    assert args.catch_up == "bootstrap-once"


def test_argparser():
    parser = cli.main.arg_parser(no_config_file=True, app_name="counterparty-test")
    args = parser.parse_args(
        [
            "--regtest",
            "--data-dir=datadir",
            "--wsgi-server=waitress",
            "--gunicorn-workers=2",
            "--no-telemetry",
            "--electrs-url=http://localhost:3002",
            "start",
            "-vv",
        ]
    )
    assert vars(args) == {
        "help": False,
        "verbose": 2,
        "quiet": False,
        "mainnet": True,
        "testnet3": False,
        "testnet4": False,
        "regtest": True,
        "signet": False,
        "api_limit_rows": 1000,
        "api_max_backend_rpc_calls": 1000,
        "backend_name": "addrindex",
        "backend_connect": "localhost",
        "backend_port": None,
        "backend_user": "rpc",
        "backend_password": "rpc",
        "backend_cookie_file": os.path.expanduser("~/.bitcoin/.cookie"),
        "backend_ssl": False,
        "backend_ssl_no_verify": False,
        "backend_poll_interval": 3.0,
        "backend_api_key": None,
        "skip_asset_conservation_check": False,
        "p2sh_dust_return_pubkey": None,
        "rpc_host": "127.0.0.1",
        "rpc_port": None,
        "rpc_user": "rpc",
        "rpc_password": "rpc",
        "rpc_no_allow_cors": False,
        "rpc_batch_size": 20,
        "enable_api_v1": False,
        "api_host": "127.0.0.1",
        "api_port": None,
        "api_user": None,
        "api_password": None,
        "api_no_allow_cors": False,
        "requests_timeout": 20,
        "backend_connect_timeout": 5,
        "force": False,
        "no_confirm": False,
        "data_dir": "datadir",
        "cache_dir": None,
        "disable_api_cache": False,
        "api_cache_max_rows": 50000,
        "log_file": False,
        "api_log_file": False,
        "no_log_files": False,
        "max_log_file_size": 41943040,
        "max_log_file_rotations": 20,
        "log_exclude_filters": None,
        "log_include_filters": None,
        "utxo_locks_max_addresses": 1000,
        "utxo_locks_max_age": 3.0,
        "no_mempool": False,
        "no_telemetry": True,
        "enable_zmq_publisher": False,
        "zmq_publisher_port": None,
        "db_connection_pool_size": 10,
        "db_max_connections": 50,
        "json_logs": False,
        "wsgi_server": "waitress",
        "waitress_threads": 10,
        "gunicorn_workers": 2,
        "gunicorn_threads_per_worker": 2,
        "no_healthz_server": False,
        "healthz_port": None,
        "healthz_saturation_grace": config.DEFAULT_HEALTHZ_SATURATION_GRACE_SECONDS,
        "bootstrap_url": None,
        "electrs_url": ["http://localhost:3002"],
        "refresh_state_db": False,
        "rebuild_state_db": False,
        "action": "start",
        "config_file": None,
        "catch_up": "normal",
        "api_only": False,
        "profile": False,
        "api_cache_size": 1000,
        "memory_profile": False,
        "memory_profile_tracemalloc": False,
        "enable_all_protocol_changes": False,
    }


def test_argparser_disable_api_cache():
    parser = cli.main.arg_parser(no_config_file=True, app_name="counterparty-test")
    args = parser.parse_args(["--regtest", "--disable-api-cache", "start"])

    assert vars(args)["disable_api_cache"] is True


WELCOME_MSG_CONFIG_STUBS = [
    ("VERBOSE", 0),
    ("QUIET", False),
    ("NETWORK_NAME", "mainnet"),
    ("DATABASE", "test.db"),
    ("STATE_DATABASE", "state.db"),
    ("FETCHER_DB", "fetcher.db"),
    ("LOG", "test.log"),
    ("API_LOG", "api.log"),
]


def test_welcome_message_default_urls_warning(preserve_config):
    """Test that welcome_message prints a warning when using default Electrs URLs."""
    config.ELECTRS_URLS_IS_DEFAULT = True
    for attr, val in WELCOME_MSG_CONFIG_STUBS:
        if not hasattr(config, attr):
            setattr(config, attr, val)

    with mock.patch("counterpartycore.lib.cli.main.cprint") as mock_cprint:
        main.welcome_message("start", "server.conf")
        warning_calls = [c for c in mock_cprint.call_args_list if "default Electrs URLs" in str(c)]
        assert len(warning_calls) == 1
        assert warning_calls[0][0][1] == "yellow"


def test_welcome_message_no_warning_when_custom_urls(preserve_config):
    """Test that welcome_message does not warn when user provided custom URLs."""
    config.ELECTRS_URLS_IS_DEFAULT = False
    for attr, val in WELCOME_MSG_CONFIG_STUBS:
        if not hasattr(config, attr):
            setattr(config, attr, val)

    with mock.patch("counterpartycore.lib.cli.main.cprint") as mock_cprint:
        main.welcome_message("start", "server.conf")
        warning_calls = [c for c in mock_cprint.call_args_list if "default Electrs URLs" in str(c)]
        assert len(warning_calls) == 0


@pytest.mark.parametrize(
    "password",
    [
        "plainpass",
        "ab+cd/ef==",
        "p@ss:word%20$1",
        "has/slash@and:colon",
    ],
)
def test_welcome_message_redacts_backend_password_special_chars(preserve_config, password):
    """Verbose startup banner must never print BACKEND_PASSWORD even with URL-special chars."""
    for attr, val in WELCOME_MSG_CONFIG_STUBS:
        setattr(config, attr, val)
    config.VERBOSE = 1
    config.ELECTRS_URLS_IS_DEFAULT = False
    config.BACKEND_SSL = False
    config.BACKEND_USER = "rpcuser"
    config.BACKEND_PASSWORD = password
    config.BACKEND_CONNECT = "bitcoind.internal"
    config.BACKEND_PORT = 8332
    config.BACKEND_URL = f"http://rpcuser:{password}@bitcoind.internal:8332"
    config.API_USER = None
    config.API_PASSWORD = None
    config.API_HOST = "127.0.0.1"
    config.API_PORT = 4000

    with mock.patch("counterpartycore.lib.cli.main.cprint") as mock_cprint:
        main.welcome_message("start", "server.conf")
        rendered = "\n".join(str(c.args[0]) for c in mock_cprint.call_args_list if c.args)
        assert password not in rendered
        assert "Bitcoin Core: http://rpcuser:*****@bitcoind.internal:8332" in rendered


INITIALISE_DEFAULTS = {
    "backend_password": "rpc",
    "backend_connect": "localhost",
}


def test_initialise_config_electrs_mainnet_defaults(tmp_path, preserve_config):
    """Test that mainnet defaults set ELECTRS_URLS and IS_DEFAULT correctly."""
    initialise.initialise_config(
        electrs_url=None, data_dir=str(tmp_path), cache_dir=str(tmp_path), **INITIALISE_DEFAULTS
    )

    assert config.ELECTRS_URLS == config.DEFAULT_ELECTRS_URLS_MAINNET
    assert config.ELECTRS_URLS_IS_DEFAULT is True


def test_initialise_config_electrs_custom_list(tmp_path, preserve_config):
    """Test that a custom URL list sets IS_DEFAULT to False."""
    initialise.initialise_config(
        electrs_url=["http://my-server:3000"],
        data_dir=str(tmp_path),
        cache_dir=str(tmp_path),
        **INITIALISE_DEFAULTS,
    )

    assert config.ELECTRS_URLS == ["http://my-server:3000"]
    assert config.ELECTRS_URLS_IS_DEFAULT is False


def test_initialise_config_electrs_string_coerced_to_list(tmp_path, preserve_config):
    """Test that a plain string electrs_url is coerced to a list."""
    initialise.initialise_config(
        electrs_url="http://my-server:3000",
        data_dir=str(tmp_path),
        cache_dir=str(tmp_path),
        **INITIALISE_DEFAULTS,
    )

    assert config.ELECTRS_URLS == ["http://my-server:3000"]
    assert config.ELECTRS_URLS_IS_DEFAULT is False


def test_initialise_config_disable_api_cache(tmp_path, preserve_config):
    initialise.initialise_config(
        disable_api_cache=True,
        electrs_url=None,
        data_dir=str(tmp_path),
        cache_dir=str(tmp_path),
        **INITIALISE_DEFAULTS,
    )

    assert config.DISABLE_API_CACHE is True


def test_initialise_config_electrs_regtest_none(tmp_path, preserve_config):
    """Test that regtest with no electrs_url sets ELECTRS_URLS to None."""
    initialise.initialise_config(
        electrs_url=None,
        regtest=True,
        data_dir=str(tmp_path),
        cache_dir=str(tmp_path),
        **INITIALISE_DEFAULTS,
    )

    assert config.ELECTRS_URLS is None
    assert config.ELECTRS_URLS_IS_DEFAULT is False


def test_add_config_arguments_append_action():
    """Test that add_config_arguments wraps append-action values from config file in a list."""
    parser = cli.main.argparse.ArgumentParser()
    configfile = configparser.ConfigParser()
    configfile["Default"] = {"electrs-url": "http://from-config:3000"}

    config_args = [
        [
            ("--electrs-url",),
            {
                "action": "append",
                "help": "test",
            },
        ],
    ]

    setup.add_config_arguments(parser, config_args, configfile, add_default=True)
    args = parser.parse_args([])
    assert args.electrs_url == ["http://from-config:3000"]


@pytest.mark.parametrize(
    "backend_connect,disabled",
    [
        ("abcdef1234567890.onion", True),
        ("ABCDEF1234567890.ONION.", True),
        ("localhost", False),
        ("onion.example.com", False),
    ],
)
def test_initialise_config_onion_backend_disables_telemetry(
    tmp_path, preserve_config, backend_connect, disabled
):
    with mock.patch.object(initialise, "logger") as mock_logger:
        initialise.initialise_config(
            regtest=True,
            no_telemetry=False,
            data_dir=str(tmp_path),
            cache_dir=str(tmp_path),
            **(INITIALISE_DEFAULTS | {"backend_connect": backend_connect}),
        )
    assert config.NO_TELEMETRY is disabled
    disabled_logs = [
        call for call in mock_logger.info.call_args_list if "Telemetry disabled" in str(call)
    ]
    assert len(disabled_logs) == (1 if disabled else 0)


def test_initialise_config_keeps_credentials_out_of_backend_url(tmp_path, preserve_config):
    initialise.initialise_config(
        backend_user="rpcuser",
        backend_password="ab+cd/ef==",  # noqa: S106
        backend_connect="bitcoind.internal",
        backend_port=8332,
        data_dir=str(tmp_path),
        cache_dir=str(tmp_path),
    )

    assert config.BACKEND_URL == "http://bitcoind.internal:8332"
    assert (config.BACKEND_USER, config.BACKEND_PASSWORD) == ("rpcuser", "ab+cd/ef==")


def test_initialise_config_backend_cookie_file(tmp_path, preserve_config):
    cookie_file = tmp_path / ".cookie"
    cookie_file.write_text("__cookie__:c00kie", encoding="utf-8")

    initialise.initialise_config(
        backend_cookie_file=str(cookie_file),
        data_dir=str(tmp_path),
        cache_dir=str(tmp_path),
        **INITIALISE_DEFAULTS,
    )

    assert config.BACKEND_URL == "http://localhost:8332"
    assert (config.BACKEND_USER, config.BACKEND_PASSWORD) == ("__cookie__", "c00kie")


@pytest.mark.parametrize(
    "url",
    [
        "https://user:s3/cret@electrs.internal",
        "https://user:12/s3cret@electrs.internal",
        "https://user:s3#cret@electrs.internal",
        "https://user:s3?cret@electrs.internal",
        "user:s3cret@electrs.internal",
    ],
)
def test_initialise_config_refuses_ambiguous_electrs_url(tmp_path, preserve_config, url):
    with pytest.raises(exceptions.ConfigurationError, match="Invalid Electrs URL") as error:
        initialise.initialise_config(
            electrs_url=[url],
            data_dir=str(tmp_path),
            cache_dir=str(tmp_path),
            **INITIALISE_DEFAULTS,
        )

    assert "XXXXXXXX@electrs.internal" in str(error.value)
    assert "cret" not in str(error.value)


def test_initialise_config_electrs_url_with_at_sign_in_path(tmp_path, preserve_config):
    """A raw `@` in the path is refused, with an error that says how to write it."""

    def initialise_electrs(url):
        initialise.initialise_config(
            electrs_url=[url],
            data_dir=str(tmp_path),
            cache_dir=str(tmp_path),
            **INITIALISE_DEFAULTS,
        )

    with pytest.raises(exceptions.ConfigurationError, match="any `@` in the path as `%40`"):
        initialise_electrs("https://gateway.internal/@electrs/api")

    initialise_electrs("https://gateway.internal/%40electrs/api")
    assert config.ELECTRS_URLS == ["https://gateway.internal/%40electrs/api"]


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ("plainpass", "plainpass"),
        ("p@ss:word%20$1", "p@ss:word%20$1"),
        ("ab%(x)s", "ab%(x)s"),
        ("50%", "50%"),
        # Accepted before: must keep the same meaning.
        ("50%%", "50%"),
        ("%(backend-user)s-pass", "rpcuser-pass"),
    ],
)
def test_read_config_file_accepts_percent_signs(tmp_path, written, expected):
    config_file = tmp_path / "server.conf"
    config_file.write_text(
        f"[Default]\nbackend-user = rpcuser\nbackend-password = {written}\t# help\n",
        encoding="utf-8",
    )

    configfile = setup.read_config_file("server.conf", str(config_file))

    assert configfile["Default"]["backend-password"] == expected
