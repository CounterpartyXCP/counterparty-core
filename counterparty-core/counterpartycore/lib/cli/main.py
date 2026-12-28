import argparse
import logging
import os
import sys

from termcolor import cprint

from counterpartycore.lib import config
from counterpartycore.lib.api import dbbuilder
from counterpartycore.lib.cli import bootstrap, server, setup
from counterpartycore.lib.cli.initialise import initialise_log_and_config
from counterpartycore.lib.monitors import sentry

logger = logging.getLogger(config.LOGGER_NAME)

APP_NAME = "counterparty-server"
APP_VERSION = config.VERSION_STRING


def float_range(min_value):
    def float_range_checker(arg):
        try:
            f = float(arg)
        except ValueError as e:
            raise argparse.ArgumentTypeError("must be a floating point number") from e
        if f < min_value:
            raise argparse.ArgumentTypeError(f"must be in greater than or equal to {min_value}")
        return f

    return float_range_checker


CONFIG_ARGS = [
    [
        ("-v", "--verbose"),
        {
            "dest": "verbose",
            "action": "count",
            "default": 0,
            "help": "verbose output (-v for DEBUG, -vv for TRACE)",
        },
    ],
    [
        ("--quiet",),
        {
            "dest": "quiet",
            "action": "store_true",
            "default": False,
            "help": "sets log level to ERROR",
        },
    ],
    [
        ("--mainnet",),
        {
            "action": "store_true",
            "default": True,
            "help": f"use {config.BTC_NAME} mainet addresses and block numbers",
        },
    ],
    [
        ("--testnet3",),
        {
            "action": "store_true",
            "default": False,
            "help": f"use {config.BTC_NAME} testnet addresses and block numbers",
        },
    ],
    [
        ("--testnet4",),
        {
            "action": "store_true",
            "default": False,
            "help": f"use {config.BTC_NAME} testnet4 addresses and block numbers",
        },
    ],
    [
        ("--regtest",),
        {
            "action": "store_true",
            "default": False,
            "help": f"use {config.BTC_NAME} regtest addresses and block numbers",
        },
    ],
    [
        ("--signet",),
        {
            "action": "store_true",
            "default": False,
            "help": f"use {config.BTC_NAME} signet addresses and block numbers",
        },
    ],
    [
        ("--api-limit-rows",),
        {
            "type": int,
            "default": 1000,
            "help": "limit api calls to the set results (defaults to 1000). Setting to 0 removes the limit.",
        },
    ],
    [
        ("--api-max-backend-rpc-calls",),
        {
            "type": int,
            "default": 1000,
            "help": "max Bitcoin backend RPC calls a single API request may trigger before "
            "it is rejected with a 400 (defaults to 1000). Setting to 0 removes the limit.",
        },
    ],
    [("--backend-name",), {"default": "addrindex", "help": "the backend name to connect to"}],
    [
        ("--backend-connect",),
        {"default": "localhost", "help": "the hostname or IP of the backend server"},
    ],
    [("--backend-port",), {"type": int, "help": "the backend port to connect to"}],
    [
        ("--backend-user",),
        {
            "default": "rpc",
            "help": "the username used to communicate with backend (DEPRECATED, use --backend-cookie-file)",
        },
    ],
    [
        ("--backend-password",),
        {
            "default": "rpc",
            "help": "the password used to communicate with backend (DEPRECATED, use --backend-cookie-file)",
        },
    ],
    [
        ("--backend-cookie-file",),
        {
            "default": os.path.expanduser("~/.bitcoin/.cookie"),
            "help": "the cookie file used to communicate with backend",
        },
    ],
    [
        ("--backend-ssl",),
        {
            "action": "store_true",
            "default": False,
            "help": "use SSL to connect to backend (default: false)",
        },
    ],
    [
        ("--backend-ssl-no-verify",),
        {
            "action": "store_true",
            "default": False,
            "help": "verify SSL certificate of backend; disallow use of self‐signed certificates (default: true)",
        },
    ],
    [
        ("--backend-poll-interval",),
        {
            "type": float_range(3.0),
            "default": 3.0,
            "help": "poll interval, in seconds. Minimum 3.0. (default: 3.0)",
        },
    ],
    [
        ("--backend-api-key",),
        {
            "default": None,
            "help": "optional API key sent as the `X-API-Key` HTTP header on every backend RPC request, used by Cloud-Armor-like rate limiters to grant a higher quota (default: none)",
        },
    ],
    [
        ("--skip-asset-conservation-check",),
        {
            "action": "store_true",
            "default": False,
            "help": "Skip asset conservation checking (default: false)",
        },
    ],
    [
        ("--p2sh-dust-return-pubkey",),
        {
            "help": "pubkey to receive dust when multisig encoding is used for P2SH source (default: none)"
        },
    ],
    [
        ("--rpc-host",),
        {
            "default": "127.0.0.1",
            "help": "the IP of the interface to bind to for providing JSON-RPC API access (0.0.0.0 for all interfaces)",
        },
    ],
    [
        ("--rpc-port",),
        {"type": int, "help": f"port on which to provide the {config.APP_NAME} JSON-RPC API"},
    ],
    [
        ("--rpc-user",),
        {
            "default": "rpc",
            "help": f"required username to use the {config.APP_NAME} JSON-RPC API (via HTTP basic auth)",
        },
    ],
    [
        ("--rpc-password",),
        {
            "default": "rpc",
            "help": f"required password (for rpc-user) to use the {config.APP_NAME} JSON-RPC API (via HTTP basic auth)",
        },
    ],
    [
        ("--rpc-no-allow-cors",),
        {"action": "store_true", "default": False, "help": "allow ajax cross domain request"},
    ],
    [
        ("--rpc-batch-size",),
        {
            "type": int,
            "default": config.DEFAULT_RPC_BATCH_SIZE,
            "help": f"number of RPC queries by batch (default: {config.DEFAULT_RPC_BATCH_SIZE})",
        },
    ],
    [
        ("--enable-api-v1",),
        {
            "action": "store_true",
            "default": False,
            "help": "enable the deprecated legacy v1 JSON-RPC API (disabled by default; exposes a denial-of-service surface, not recommended on public deployments)",
        },
    ],
    [
        ("--api-host",),
        {
            "default": "127.0.0.1",
            "help": "the IP of the interface to bind to for providing  API access (0.0.0.0 for all interfaces)",
        },
    ],
    [
        ("--api-port",),
        {"type": int, "help": f"port on which to provide the {config.APP_NAME} API"},
    ],
    [
        ("--api-user",),
        {
            "default": None,
            "help": f"required username to use the {config.APP_NAME} API (via HTTP basic auth)",
        },
    ],
    [
        ("--api-password",),
        {
            "default": None,
            "help": f"required password (for api-user) to use the {config.APP_NAME} API (via HTTP basic auth)",
        },
    ],
    [
        ("--api-no-allow-cors",),
        {"action": "store_true", "default": False, "help": "allow ajax cross domain request"},
    ],
    [
        ("--requests-timeout",),
        {
            "type": int,
            "default": config.DEFAULT_REQUESTS_TIMEOUT,
            "help": "read timeout (in seconds) used for all HTTP requests (default: 20)",
        },
    ],
    [
        ("--backend-connect-timeout",),
        {
            "type": int,
            "default": config.DEFAULT_BACKEND_CONNECT_TIMEOUT,
            "help": "TCP connect timeout (in seconds) for backend RPC requests, so an "
            "unreachable backend fails fast instead of pinning an API worker (default: 5)",
        },
    ],
    [
        ("--force",),
        {
            "action": "store_true",
            "default": False,
            "help": "skip backend check, version check, process lock (NOT FOR USE ON PRODUCTION SYSTEMS)",
        },
    ],
    [
        ("--no-confirm",),
        {"action": "store_true", "default": False, "help": "don't ask for confirmation"},
    ],
    [("--data-dir",), {"default": None, "help": "the path to the data directory"}],
    [("--cache-dir",), {"default": None, "help": "the path to the cache directory"}],
    [
        ("--disable-api-cache",),
        {"action": "store_true", "default": False, "help": "disable the API response cache"},
    ],
    [
        ("--api-cache-max-rows",),
        {
            "type": int,
            "default": 50000,
            "help": "Max total rows held in the API response cache (BLOCK_CACHE); bounds its memory while keeping many small entries cached. 0 disables the row bound.",
        },
    ],
    [
        ("--log-file",),
        {"nargs": "?", "const": None, "default": False, "help": "log to the specified file"},
    ],
    [
        ("--api-log-file",),
        {
            "nargs": "?",
            "const": None,
            "default": False,
            "help": "log API requests to the specified file",
        },
    ],
    [
        ("--no-log-files",),
        {"action": "store_true", "default": False, "help": "Don't write log files"},
    ],
    [
        ("--max-log-file-size",),
        {"type": int, "default": 40 * 1024 * 1024, "help": "maximum size of log files in bytes"},
    ],
    [
        ("--max-log-file-rotations",),
        {"type": int, "default": 20, "help": "maximum number of log file rotations"},
    ],
    [
        ("--log-exclude-filters",),
        {"nargs": "*", "help": "excludes messages whose topic starts with the provided values"},
    ],
    [
        ("--log-include-filters",),
        {
            "nargs": "*",
            "help": "includes only messages whose topic starts with the provided values",
        },
    ],
    [
        ("--utxo-locks-max-addresses",),
        {
            "type": int,
            "default": config.DEFAULT_UTXO_LOCKS_MAX_ADDRESSES,
            "help": "max number of addresses for which to track UTXO locks",
        },
    ],
    [
        ("--utxo-locks-max-age",),
        {
            "type": int,
            "default": config.DEFAULT_UTXO_LOCKS_MAX_AGE,
            "help": "how long to keep a lock on a UTXO being tracked",
        },
    ],
    [
        ("--no-mempool",),
        {"action": "store_true", "default": False, "help": "Disable mempool parsing"},
    ],
    [
        ("--no-telemetry",),
        {
            "action": "store_true",
            "default": False,
            "help": "Do not send anonymous node telemetry data to telemetry server",
        },
    ],
    [
        ("--enable-zmq-publisher",),
        {"action": "store_true", "default": False, "help": "Enable ZeroMQ events publisher"},
    ],
    [
        ("--zmq-publisher-port",),
        {
            "type": int,
            "help": "port on which Counterparty server will publish ZeroMQ notificiations for every event",
        },
    ],
    [
        ("--db-connection-pool-size",),
        {
            "type": int,
            "default": config.DEFAULT_DB_CONNECTION_POOL_SIZE,
            "help": "size of the database connection pool per thread",
        },
    ],
    [
        ("--db-max-connections",),
        {
            "type": int,
            "default": config.DEFAULT_DB_MAX_CONNECTIONS,
            "help": "Maximum total database connections across all threads (0 = unlimited)",
        },
    ],
    [
        ("--json-logs",),
        {
            "action": "store_true",
            "default": False,
            "help": "show logs in JSON format",
        },
    ],
    [
        ("--wsgi-server",),
        {
            "default": "waitress",
            "help": "WSGI server to use (waitress, gunicorn or werkzeug)",
            "choices": ["waitress", "gunicorn", "werkzeug"],
        },
    ],
    [
        ("--waitress-threads",),
        {
            "type": int,
            "default": 10,
            "help": "number of threads for the Waitress WSGI server (if enabled)",
        },
    ],
    [
        ("--gunicorn-workers",),
        {
            "type": int,
            "default": 2 * os.cpu_count()
            + 1
            - 2,  # - 2 to account for the follow and api watcher processes
            "help": "number of worker processes for gunicorn (if enabled)",
        },
    ],
    [
        ("--gunicorn-threads-per-worker",),
        {
            "type": int,
            "default": 2,
            "help": "number of threads per worker for the Gunicorn WSGI server (if enabled)",
        },
    ],
    [
        ("--no-healthz-server",),
        {
            "action": "store_true",
            "default": False,
            "help": "disable the dedicated health-check listener isolated from the API worker pool",
        },
    ],
    [
        ("--healthz-port",),
        {
            "type": int,
            "help": "port for the dedicated health-check listener (default: API port + 2)",
        },
    ],
    [
        ("--healthz-saturation-grace",),
        {
            "type": int,
            "default": config.DEFAULT_HEALTHZ_SATURATION_GRACE_SECONDS,
            "help": "seconds the API worker pool must stay saturated before readiness reports "
            "degraded (503); 0 disables the saturation axis of readiness",
        },
    ],
    [("--bootstrap-url",), {"type": str, "help": "the URL of the bootstrap snapshot to use"}],
    [
        ("--electrs-url",),
        {
            "action": "append",
            "help": "the complete URL of an Electrs API. Can be specified multiple times for failover. Example: `https://mempool.space/api`",
        },
    ],
    [
        ("--refresh-state-db",),
        {
            "help": "On startup, rebuild non rollbackable tables in the state database",
            "action": "store_true",
            "default": False,
        },
    ],
    [
        ("--rebuild-state-db",),
        {
            "help": "On startup, rebuild all tables in the state database",
            "action": "store_true",
            "default": False,
        },
    ],
    [
        ("--api-only",),
        {
            "action": "store_true",
            "default": False,
            "help": "Don't parse new blocks, only run the API server",
        },
    ],
    [
        ("--catch-up",),
        {
            "choices": ["normal", "bootstrap", "bootstrap-once", "bootstrap-always"],
            "default": "normal",
            "help": "Catch up mode (default: normal)",
        },
    ],
    [
        ("--profile",),
        {
            "action": "store_true",
            "default": False,
            "help": "Enable cProfile profiling for catchup; dumps output to a file in the cache dir",
        },
    ],
    [
        ("--api-cache-size",),
        {
            "type": int,
            "default": 1000,
            "help": "Max entries in the API response cache (BLOCK_CACHE). Lower bounds memory; 0 effectively disables caching.",
        },
    ],
    [
        ("--memory-profile",),
        {
            "action": "store_true",
            "default": False,
            "help": "Enable memory profiling; logs memory usage and cache sizes periodically",
        },
    ],
    [
        ("--memory-profile-tracemalloc",),
        {
            "action": "store_true",
            "default": False,
            "help": "Enable tracemalloc allocation tracking in the memory profiler; logs top allocation sites (adds overhead, implies --memory-profile)",
        },
    ],
    [
        ("--enable-all-protocol-changes",),
        {
            "action": "store_true",
            "default": False,
            "help": "Enable all protocol changes. For testing only.",
        },
    ],
]


def welcome_message(action, server_configfile):
    cprint(f"\nCounterparty Core v{config.__version__}", "white", attrs=["bold"])

    # print some info
    cprint(f"Verbosity: {config.VERBOSE}", "light_grey")
    cprint(f"Quiet: {config.QUIET}", "light_grey")
    cprint(f"Network: {config.NETWORK_NAME}", "light_grey")
    cprint(f"Configuration File: {server_configfile}", "light_grey")
    cprint(f"Counterparty Database: {config.DATABASE}", "light_grey")
    cprint(f"Counterparty State Database: {config.STATE_DATABASE}", "light_grey")
    cprint(f"Rust Fetcher Database: {config.FETCHER_DB}", "light_grey")

    if config.VERBOSE:
        scheme = "https" if getattr(config, "BACKEND_SSL", False) else "http"
        backend_url = f"{scheme}://"
        if getattr(config, "BACKEND_USER", None) and getattr(config, "BACKEND_PASSWORD", None):
            backend_url += f"{config.BACKEND_USER}:*****@"
        backend_url += f"{config.BACKEND_CONNECT}:{config.BACKEND_PORT}"
        cprint(f"Bitcoin Core: {backend_url}", "light_grey")

        api_url = "http://"
        if config.API_USER and config.API_PASSWORD:
            api_url += f"{config.API_USER}:*****@"
        api_url += f"{config.API_HOST}:{config.API_PORT}/v2/"
        cprint(f"Counterparty API Server: {api_url}", "light_grey")

    if config.LOG:
        cprint(f"Server Log: {config.LOG}", "light_grey")
    else:
        cprint("Warning: Server logging disabled", "yellow")
    if config.API_LOG:
        cprint(f"API Access Log: {config.API_LOG}", "light_grey")
    else:
        cprint("Warning: API access log disabled", "yellow")

    if getattr(config, "ELECTRS_URLS_IS_DEFAULT", False):
        cprint(
            "Warning: Using default Electrs URLs; not recommended for production. "
            "Set --electrs-url to your own Electrs server.",
            "yellow",
        )

    cprint(f"Python version: {sys.version}", "light_grey")

    cprint(f"\n{'-' * 30} {action.upper()} {'-' * 30}\n", "green")


def arg_parser(no_config_file=False, app_name=APP_NAME):
    # Parse command-line arguments.
    parser = argparse.ArgumentParser(
        prog=app_name,
        description=f"Server for the {config.XCP_NAME} protocol",
        add_help=False,
        exit_on_error=False,
        conflict_handler="resolve",
    )
    parser.add_argument(
        "-h", "--help", dest="help", action="store_true", help="show this help message and exit"
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"{APP_NAME} v{APP_VERSION}; counterparty-core v{config.VERSION_STRING}",
    )
    if not no_config_file:
        parser.add_argument("--config-file", help="the path to the configuration file")
        cmd_args = parser.parse_known_args()[0]
        config_file_path = getattr(cmd_args, "config_file", None)
        configfile = setup.read_config_file("server.conf", config_file_path)
    else:
        configfile = {"Default": {}}

    setup.add_config_arguments(parser, CONFIG_ARGS, configfile, add_default=True)

    subparsers = parser.add_subparsers(dest="action", help="the action to be taken")

    parser_server = subparsers.add_parser("start", help="run the server")
    parser_server.add_argument("--config-file", help="the path to the configuration file")
    setup.add_config_arguments(parser_server, CONFIG_ARGS, configfile)

    parser_rebuild = subparsers.add_parser(
        "rebuild", help="re-sync from scratch and stop the server"
    )
    setup.add_config_arguments(parser_rebuild, CONFIG_ARGS, configfile)

    parser_reparse = subparsers.add_parser(
        "reparse", help="reparse all transactions in the database"
    )
    parser_reparse.add_argument(
        "block_index", type=int, help="the index of the last known good block"
    )
    setup.add_config_arguments(parser_reparse, CONFIG_ARGS, configfile)

    parser_vacuum = subparsers.add_parser(
        "vacuum", help="VACUUM the database (to improve performance)"
    )
    setup.add_config_arguments(parser_vacuum, CONFIG_ARGS, configfile)

    parser_rollback = subparsers.add_parser("rollback", help="rollback database")
    parser_rollback.add_argument(
        "block_index", type=int, help="the index of the last known good block"
    )
    setup.add_config_arguments(parser_rollback, CONFIG_ARGS, configfile)

    parser_bootstrap = subparsers.add_parser(
        "bootstrap", help="bootstrap database with hosted snapshot"
    )
    setup.add_config_arguments(parser_bootstrap, CONFIG_ARGS, configfile)

    parser_prepare_bootstrap = subparsers.add_parser(
        "prepare-bootstrap",
        help="prepare, compress and sign bootstrap snapshots from the local databases",
    )
    parser_prepare_bootstrap.add_argument(
        "--signing-key",
        default=bootstrap.DEFAULT_SIGNING_KEY,
        help="GnuPG local-user (key id or email) used to sign the snapshots "
        f"(default: {bootstrap.DEFAULT_SIGNING_KEY})",
    )
    parser_prepare_bootstrap.add_argument(
        "--bootstrap-version",
        default=None,
        help="version tag used in the snapshot file names (default: v<current version>)",
    )
    parser_prepare_bootstrap.add_argument(
        "--compression-level",
        type=int,
        default=bootstrap.DEFAULT_COMPRESSION_LEVEL,
        help=f"zstd compression level (default: {bootstrap.DEFAULT_COMPRESSION_LEVEL})",
    )
    setup.add_config_arguments(parser_prepare_bootstrap, CONFIG_ARGS, configfile)

    parser_backup_key = subparsers.add_parser(
        "backup-bootstrap-key",
        help="export the bootstrap signing key into a password-protected backup file",
    )
    parser_backup_key.add_argument(
        "--output",
        default=None,
        help=f"path of the backup file to create (default: ./{bootstrap.DEFAULT_KEY_BACKUP_FILENAME})",
    )
    parser_backup_key.add_argument(
        "--signing-key",
        default=bootstrap.DEFAULT_SIGNING_KEY,
        help=f"GnuPG key id or email to back up (default: {bootstrap.DEFAULT_SIGNING_KEY})",
    )
    setup.add_config_arguments(parser_backup_key, CONFIG_ARGS, configfile)

    parser_restore_key = subparsers.add_parser(
        "restore-bootstrap-key",
        help="restore the bootstrap signing key from a password-protected backup file",
    )
    parser_restore_key.add_argument(
        "backup_file", help="path to the backup file created by backup-bootstrap-key"
    )
    setup.add_config_arguments(parser_restore_key, CONFIG_ARGS, configfile)

    parser_checkdb = subparsers.add_parser("check-db", help="do an integrity check on the database")
    setup.add_config_arguments(parser_checkdb, CONFIG_ARGS, configfile)

    parser_show_config = subparsers.add_parser(
        "show-params", help="Show counterparty-server configuration"
    )
    setup.add_config_arguments(parser_show_config, CONFIG_ARGS, configfile)

    parser_show_config = subparsers.add_parser(
        "build-state-db", help="Build the API database from the ledger database"
    )
    setup.add_config_arguments(parser_show_config, CONFIG_ARGS, configfile)

    return parser


def main():
    sentry.init()
    # Post installation tasks
    server_configfile = setup.generate_server_config_file(CONFIG_ARGS)

    try:
        parser = arg_parser()
        args = parser.parse_args()
    except argparse.ArgumentError as e:
        parser.error(e.message)

    # Help message
    if args.help:
        parser.print_help()
        sys.exit(0)

    if args.action is None:
        parser.print_help()
        sys.exit(1)

    # Configuration and logging
    initialise_log_and_config(args)

    welcome_message(args.action, server_configfile)

    # Bootstrapping
    if args.action == "bootstrap":
        bootstrap.bootstrap(no_confirm=args.no_confirm, snapshot_url=args.bootstrap_url)

    elif args.action == "prepare-bootstrap":
        bootstrap.prepare_bootstrap(
            signing_key=args.signing_key,
            version=args.bootstrap_version,
            compression_level=args.compression_level,
        )

    elif args.action == "backup-bootstrap-key":
        bootstrap.backup_bootstrap_key(output_path=args.output, key=args.signing_key)

    elif args.action == "restore-bootstrap-key":
        bootstrap.restore_bootstrap_key(args.backup_file)

    # PARSING
    elif args.action == "reparse":
        server.reparse(block_index=args.block_index)

    elif args.action == "rollback":
        server.rollback(block_index=args.block_index)

    elif args.action == "start":
        server.start_all(args)

    elif args.action == "rebuild":
        server.rebuild(args)

    elif args.action == "show-params":
        server.show_params()

    elif args.action == "vacuum":
        server.vacuum()

    elif args.action == "check-db":
        server.check_database()

    elif args.action == "build-state-db":
        dbbuilder.build_state_db()

    else:
        parser.print_help()
