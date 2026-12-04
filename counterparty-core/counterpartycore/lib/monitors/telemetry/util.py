import os
import platform
import time
from uuid import uuid4

import appdirs
from counterpartycore.lib import config

start_time = time.time()


def get_system():
    return platform.system()


def get_version():
    return config.__version__


def get_uptime():
    return time.time() - start_time


def is_docker():
    """
    Checks if the current process is running inside a Docker container.
    Returns:
        bool: True if running inside a Docker container, False otherwise.
    """
    return (
        os.path.exists("/.dockerenv")
        or "DOCKER_HOST" in os.environ
        or "KUBERNETES_SERVICE_HOST" in os.environ
    )


def get_network():
    if __read_config_with_default("TESTNET4", False):
        return "TESTNET4"
    if __read_config_with_default("TESTNET3", False):
        return "TESTNET3"
    if __read_config_with_default("SIGNET", False):
        return "SIGNET"
    return "MAINNET"


def is_force_enabled():
    return __read_config_with_default("FORCE", False)


def __read_config_with_default(key, default):
    return getattr(config, key, default)


NODE_UUID_FILENAME = ".counterparty-node-uuid"


def _read_node_uuid(filepath):
    """Return the identifier stored in `filepath`, or None if it is missing, unreadable or empty."""
    try:
        with open(filepath, encoding="utf-8") as f:
            return f.read().strip() or None
    except OSError:
        return None


class ID:
    """Anonymous node identifier, kept in DATA_DIR so that it survives container restarts."""

    def __init__(self):
        state_dir = appdirs.user_state_dir(
            appauthor=config.XCP_NAME, appname=config.APP_NAME, roaming=True
        )
        legacy_filepaths = (
            os.path.join(os.path.expanduser("~"), NODE_UUID_FILENAME),
            os.path.join(state_dir, NODE_UUID_FILENAME),
        )

        data_dir = getattr(config, "DATA_DIR", None)
        target_dir = data_dir if isinstance(data_dir, str) and data_dir else state_dir
        try:
            os.makedirs(target_dir, mode=0o755, exist_ok=True)
        except OSError:
            target_dir = state_dir
            os.makedirs(target_dir, mode=0o755, exist_ok=True)
        node_uuid_filepath = os.path.join(target_dir, NODE_UUID_FILENAME)

        node_uuid = _read_node_uuid(node_uuid_filepath)
        if node_uuid is None:
            # Adopt the identifier of an existing installation. The legacy file
            # is copied, never moved: it lives outside DATA_DIR, so a node
            # started with another data directory must not take it away from
            # the installation that already uses it.
            legacy_uuids = (
                _read_node_uuid(filepath)
                for filepath in legacy_filepaths
                if filepath != node_uuid_filepath
            )
            node_uuid = next((uuid for uuid in legacy_uuids if uuid), None) or str(uuid4())
            with open(node_uuid_filepath, "w", encoding="utf-8") as f:
                f.write(node_uuid)

        self.id = node_uuid
