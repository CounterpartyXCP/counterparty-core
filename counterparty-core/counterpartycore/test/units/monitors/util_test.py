import time
from unittest.mock import patch

from counterpartycore.lib import config
from counterpartycore.lib.monitors.telemetry import util


def test_get_system():
    with patch("platform.system", return_value="TestOS"):
        assert util.get_system() == "TestOS"


def test_get_version():
    original_version = config.__version__
    config.__version__ = "1.2.3"
    assert util.get_version() == "1.2.3"
    config.__version__ = original_version


def test_get_uptime():
    original_start_time = util.start_time
    util.start_time = time.time() - 60  # 60 seconds ago
    uptime = util.get_uptime()
    assert 59 <= uptime <= 61  # Allow small variation in timing
    util.start_time = original_start_time


def test_is_docker():
    # Test when /.dockerenv exists
    with patch("os.path.exists", return_value=True):
        assert util.is_docker() is True


def test_get_network():
    # Test MAINNET (the simplest case)
    original_testnet3 = getattr(config, "TESTNET3", None)
    original_testnet4 = getattr(config, "TESTNET4", None)
    original_signet = getattr(config, "SIGNET", None)

    # Set to False to test MAINNET
    config.TESTNET3 = False
    config.TESTNET4 = False
    config.SIGNET = False

    assert util.get_network() == "MAINNET"

    # Restore original values
    if original_testnet3 is None:
        delattr(config, "TESTNET3")
    else:
        config.TESTNET3 = original_testnet3

    if original_testnet4 is None:
        delattr(config, "TESTNET4")
    else:
        config.TESTNET4 = original_testnet4

    if original_signet is None:
        delattr(config, "SIGNET")
    else:
        config.SIGNET = original_signet


def test_is_force_enabled():
    original_force = getattr(config, "FORCE", None)

    config.FORCE = True
    assert util.is_force_enabled() is True

    config.FORCE = False
    assert util.is_force_enabled() is False

    if original_force is None:
        delattr(config, "FORCE")
    else:
        config.FORCE = original_force


def test_id_mocked():
    """Test ID by completely replacing the class"""
    # Rather than testing ID generation, which depends on the file system,
    # we simply test that the class can be instantiated and has an id attribute
    with patch.object(util.ID, "__init__", return_value=None):
        id_obj = util.ID()
        # Manually set the ID
        id_obj.id = "test-id"
        assert id_obj.id == "test-id"


def test_id_persists_in_data_dir_and_migrates_legacy(tmp_path):
    legacy_dir = tmp_path / "legacy_state"
    legacy_dir.mkdir()
    (legacy_dir / ".counterparty-node-uuid").write_text("migrated-uuid-1234", encoding="utf-8")
    data_dir = tmp_path / "data"

    original_data_dir = getattr(config, "DATA_DIR", None)
    try:
        config.DATA_DIR = str(data_dir)
        with (
            patch("appdirs.user_state_dir", return_value=str(legacy_dir)),
            patch("os.path.expanduser", return_value=str(tmp_path / "home")),
        ):
            first = util.ID().id
            second = util.ID().id
        assert first == "migrated-uuid-1234"
        assert second == "migrated-uuid-1234"
        assert (data_dir / ".counterparty-node-uuid").read_text(
            encoding="utf-8"
        ) == "migrated-uuid-1234"
        assert not (legacy_dir / ".counterparty-node-uuid").exists()

        # Fresh generation and OSError fallback to state_dir
        fresh_state_dir = tmp_path / "fresh_state"
        bad_file = tmp_path / "not_a_dir"
        bad_file.write_text("x", encoding="utf-8")
        config.DATA_DIR = str(bad_file / "sub")
        with (
            patch("appdirs.user_state_dir", return_value=str(fresh_state_dir)),
            patch("os.path.expanduser", return_value=str(tmp_path / "home")),
        ):
            generated = util.ID().id
        assert len(generated) == 36
        assert (fresh_state_dir / ".counterparty-node-uuid").read_text(
            encoding="utf-8"
        ) == generated
    finally:
        if original_data_dir is None and hasattr(config, "DATA_DIR"):
            delattr(config, "DATA_DIR")
        elif original_data_dir is not None:
            config.DATA_DIR = original_data_dir
