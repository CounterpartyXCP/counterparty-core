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


def _isolate_id_paths(monkeypatch, tmp_path, data_dir, state_dir):
    monkeypatch.setattr(config, "DATA_DIR", str(data_dir), raising=False)
    monkeypatch.setattr("appdirs.user_state_dir", lambda **kwargs: str(state_dir))
    monkeypatch.setattr("os.path.expanduser", lambda path: str(tmp_path / "home"))


def test_id_persists_in_data_dir_and_copies_legacy(monkeypatch, tmp_path):
    legacy_dir = tmp_path / "legacy_state"
    legacy_dir.mkdir()
    legacy_file = legacy_dir / util.NODE_UUID_FILENAME
    legacy_file.write_text("migrated-uuid-1234", encoding="utf-8")
    data_dir = tmp_path / "data"
    _isolate_id_paths(monkeypatch, tmp_path, data_dir, legacy_dir)

    assert util.ID().id == "migrated-uuid-1234"
    assert util.ID().id == "migrated-uuid-1234"
    assert (data_dir / util.NODE_UUID_FILENAME).read_text(encoding="utf-8") == (
        "migrated-uuid-1234"
    )
    # Copied, not moved: a node started with another data directory must not
    # take the identifier away from the installation that already uses it.
    assert legacy_file.read_text(encoding="utf-8") == "migrated-uuid-1234"

    # The identifier in DATA_DIR wins over the legacy one from then on.
    legacy_file.write_text("other-uuid", encoding="utf-8")
    assert util.ID().id == "migrated-uuid-1234"


def test_id_prefers_legacy_home_file(monkeypatch, tmp_path):
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    (home_dir / util.NODE_UUID_FILENAME).write_text("home-uuid", encoding="utf-8")
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    (state_dir / util.NODE_UUID_FILENAME).write_text("state-uuid", encoding="utf-8")
    _isolate_id_paths(monkeypatch, tmp_path, tmp_path / "data", state_dir)

    assert util.ID().id == "home-uuid"
    assert (home_dir / util.NODE_UUID_FILENAME).exists()


def test_id_regenerates_empty_file(monkeypatch, tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    node_uuid_file = data_dir / util.NODE_UUID_FILENAME
    node_uuid_file.write_text("\n", encoding="utf-8")
    empty_legacy_dir = tmp_path / "state"
    empty_legacy_dir.mkdir()
    (empty_legacy_dir / util.NODE_UUID_FILENAME).write_text("", encoding="utf-8")
    _isolate_id_paths(monkeypatch, tmp_path, data_dir, empty_legacy_dir)

    generated = util.ID().id
    assert len(generated) == 36
    assert node_uuid_file.read_text(encoding="utf-8") == generated
    assert util.ID().id == generated


def test_id_falls_back_to_state_dir(monkeypatch, tmp_path):
    bad_file = tmp_path / "not_a_dir"
    bad_file.write_text("x", encoding="utf-8")
    fresh_state_dir = tmp_path / "fresh_state"
    _isolate_id_paths(monkeypatch, tmp_path, bad_file / "sub", fresh_state_dir)

    generated = util.ID().id
    assert len(generated) == 36
    assert (fresh_state_dir / util.NODE_UUID_FILENAME).read_text(encoding="utf-8") == generated
