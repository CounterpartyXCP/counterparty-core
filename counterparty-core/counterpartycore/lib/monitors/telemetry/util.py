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


class ID:
    def __init__(self):
        state_dir = appdirs.user_state_dir(
            appauthor=config.XCP_NAME, appname=config.APP_NAME, roaming=True
        )
        legacy_state_filepath = os.path.join(state_dir, ".counterparty-node-uuid")
        legacy_home_filepath = os.path.join(os.path.expanduser("~"), ".counterparty-node-uuid")

        data_dir = getattr(config, "DATA_DIR", None)
        target_dir = data_dir if isinstance(data_dir, str) and data_dir else state_dir
        try:
            os.makedirs(target_dir, mode=0o755, exist_ok=True)
            node_uid_filepath = os.path.join(target_dir, ".counterparty-node-uuid")
        except OSError:
            os.makedirs(state_dir, mode=0o755, exist_ok=True)
            node_uid_filepath = legacy_state_filepath

        for old_path in (legacy_home_filepath, legacy_state_filepath):
            if (
                old_path != node_uid_filepath
                and os.path.exists(old_path)
                and not os.path.exists(node_uid_filepath)
            ):
                try:
                    with open(old_path, encoding="utf-8") as src:
                        migrated = src.read().strip()
                    if migrated:
                        with open(node_uid_filepath, "w", encoding="utf-8") as dst:
                            dst.write(migrated)
                        os.remove(old_path)
                except OSError:
                    pass

        if os.path.exists(node_uid_filepath):
            with open(node_uid_filepath, encoding="utf-8") as f:
                user_id = f.read().strip()
        else:
            user_id = str(uuid4())
            with open(node_uid_filepath, "w", encoding="utf-8") as f:
                f.write(user_id)

        self.id = user_id
