import hashlib
import os
import re
import sqlite3

import pytest
import pyzstd
from counterpartycore.lib import config
from counterpartycore.lib.cli import bootstrap
from counterpartycore.lib.cli.bootstrap import verify_signature
from counterpartycore.lib.cli.snapshothashes import SNAPSHOT_SHA256


def test_verify_signature():
    dir = os.path.dirname(os.path.abspath(__file__))
    public_key_path = os.path.join(dir, "..", "..", "fixtures", "test_public_key.asc")
    signature_path = os.path.join(dir, "..", "..", "fixtures", "test_snapshot.sig")
    snapshot_path = os.path.join(dir, "..", "..", "fixtures", "test_snapshot.tar.gz")
    other_path = os.path.join(dir, "..", "..", "fixtures", "rawtransactions.db")
    with open(public_key_path, "rb") as f:
        public_key_data = f.read()

    assert verify_signature(public_key_data, signature_path, snapshot_path)
    assert not verify_signature(public_key_data, signature_path, other_path)


def record_temp_dirs(monkeypatch):
    """Collect the GnuPG homes `verify_signature()` creates, to assert they are removed."""
    temp_dirs = []
    real_mkdtemp = bootstrap.tempfile.mkdtemp

    def recording_mkdtemp(*args, **kwargs):
        temp_dir = real_mkdtemp(*args, **kwargs)
        temp_dirs.append(temp_dir)
        return temp_dir

    monkeypatch.setattr(bootstrap.tempfile, "mkdtemp", recording_mkdtemp)
    return temp_dirs


def signature_fixtures():
    dir = os.path.dirname(os.path.abspath(__file__))
    fixtures_dir = os.path.join(dir, "..", "..", "fixtures")
    with open(os.path.join(fixtures_dir, "test_public_key.asc"), "rb") as f:
        public_key_data = f.read()
    return (
        public_key_data,
        os.path.join(fixtures_dir, "test_snapshot.sig"),
        os.path.join(fixtures_dir, "test_snapshot.tar.gz"),
    )


def test_verify_signature_removes_temp_dir(monkeypatch):
    # Regression test for 301c37ac, which left one gpg-agent and one temporary
    # GnuPG home behind on every call.
    public_key_data, signature_path, snapshot_path = signature_fixtures()
    temp_dirs = record_temp_dirs(monkeypatch)

    assert verify_signature(public_key_data, signature_path, snapshot_path)

    assert temp_dirs
    assert not os.path.exists(temp_dirs[0])


def test_verify_signature_removes_temp_dir_on_error(monkeypatch):
    public_key_data, signature_path, snapshot_path = signature_fixtures()
    temp_dirs = record_temp_dirs(monkeypatch)

    def raising_gpg(*args, **kwargs):
        raise RuntimeError("gpg unavailable")

    monkeypatch.setattr(bootstrap.gnupg, "GPG", raising_gpg)

    with pytest.raises(RuntimeError, match="gpg unavailable"):
        verify_signature(public_key_data, signature_path, snapshot_path)

    assert temp_dirs
    assert not os.path.exists(temp_dirs[0])


def test_verify_signature_cleanup_survives_missing_gpgconf(monkeypatch):
    # A missing `gpgconf` must neither skip the removal nor mask the original error.
    public_key_data, signature_path, snapshot_path = signature_fixtures()
    temp_dirs = record_temp_dirs(monkeypatch)

    def raising_gpg(*args, **kwargs):
        raise RuntimeError("gpg unavailable")

    def missing_gpgconf(*args, **kwargs):
        raise FileNotFoundError(2, "No such file or directory", "gpgconf")

    monkeypatch.setattr(bootstrap.gnupg, "GPG", raising_gpg)
    monkeypatch.setattr(bootstrap.subprocess, "run", missing_gpgconf)

    with pytest.raises(RuntimeError, match="gpg unavailable"):
        verify_signature(public_key_data, signature_path, snapshot_path)

    assert temp_dirs
    assert not os.path.exists(temp_dirs[0])


def test_generate_urls():
    version = config.BOOTSTRAP_VERSION
    counterparty_url = f"https://example.com/counterparty.db.{version}.zst"
    urls = bootstrap.generate_urls(counterparty_url)
    assert urls == [
        (
            f"https://example.com/counterparty.db.{version}.zst",
            f"https://example.com/counterparty.db.{version}.sig",
        ),
        (
            f"https://example.com/state.db.{version}.zst",
            f"https://example.com/state.db.{version}.sig",
        ),
    ]


# --- checkpoint_and_clean ---


def test_checkpoint_and_clean_removes_empty_sidecars(tmp_path):
    db_path = str(tmp_path / "counterparty.db")
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE t (id INTEGER)")
    conn.commit()
    conn.close()
    # Plant empty -wal / -shm side-cars that should be removed.
    for ext in ["-wal", "-shm"]:
        open(db_path + ext, "wb").close()

    bootstrap.checkpoint_and_clean(db_path)

    assert os.path.exists(db_path)
    assert not os.path.exists(db_path + "-wal")
    assert not os.path.exists(db_path + "-shm")


def test_checkpoint_and_clean_raises_on_non_empty_wal(tmp_path, monkeypatch):
    db_path = str(tmp_path / "counterparty.db")
    open(db_path, "wb").close()
    # A non-empty WAL side-car that survives the checkpoint must abort the snapshot.
    with open(db_path + "-wal", "wb") as wal:
        wal.write(b"not empty")

    class DummyConn:
        def execute(self, *args, **kwargs):
            pass

        def commit(self):
            pass

        def close(self):
            pass

    # Stub the checkpoint so the planted (non-empty) WAL is left in place.
    monkeypatch.setattr(bootstrap.sqlite3, "connect", lambda *a, **k: DummyConn())

    with pytest.raises(RuntimeError, match="is not empty"):
        bootstrap.checkpoint_and_clean(db_path)


# --- compress_db ---


def test_compress_db_roundtrip(tmp_path):
    db_path = str(tmp_path / "counterparty.db")
    payload = b"counterparty" * 10_000
    with open(db_path, "wb") as f:
        f.write(payload)

    zst_path = bootstrap.compress_db(db_path, config.BOOTSTRAP_VERSION, compression_level=1)

    assert zst_path == db_path + f".{config.BOOTSTRAP_VERSION}.zst"
    assert os.path.exists(zst_path)
    with open(zst_path, "rb") as f:
        assert pyzstd.decompress(f.read()) == payload


# --- verify_prepared_signature ---


def test_verify_prepared_signature_ok(tmp_path, monkeypatch, capsys):
    zst_path = str(tmp_path / f"counterparty.db.{config.BOOTSTRAP_VERSION}.zst")
    sig_path = str(tmp_path / f"counterparty.db.{config.BOOTSTRAP_VERSION}.sig")
    open(zst_path, "wb").close()
    open(sig_path, "wb").close()

    monkeypatch.setattr(bootstrap, "verify_signature", lambda *a, **k: True)

    # Returns without raising when a trusted key verifies the signature.
    assert bootstrap.verify_prepared_signature(zst_path, sig_path) is None
    assert "Signature OK" in capsys.readouterr().out


def test_verify_prepared_signature_raises(tmp_path, monkeypatch):
    zst_path = str(tmp_path / f"counterparty.db.{config.BOOTSTRAP_VERSION}.zst")
    sig_path = str(tmp_path / f"counterparty.db.{config.BOOTSTRAP_VERSION}.sig")
    open(zst_path, "wb").close()
    open(sig_path, "wb").close()

    monkeypatch.setattr(bootstrap, "verify_signature", lambda *a, **k: False)

    with pytest.raises(RuntimeError, match="not signed by any trusted key"):
        bootstrap.verify_prepared_signature(zst_path, sig_path)


# --- prepare_bootstrap ---


def test_prepare_bootstrap_no_db(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))

    with pytest.raises(SystemExit) as exc:
        bootstrap.prepare_bootstrap()
    assert exc.value.code == 1


def test_prepare_bootstrap_happy_path(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(bootstrap, "BOOTSTRAP_NETWORKS", ["mainnet"])
    # Provide the two mainnet databases prepare_bootstrap looks for.
    for db_name in ["counterparty", "state"]:
        open(os.path.join(str(tmp_path), f"{db_name}.db"), "wb").close()

    calls = []
    monkeypatch.setattr(bootstrap, "checkpoint_and_clean", lambda db: calls.append(db))
    monkeypatch.setattr(bootstrap, "compress_db", lambda db, version, level=None: db + ".zst")
    monkeypatch.setattr(bootstrap, "sign_file", lambda zst, key: zst.replace(".zst", ".sig"))
    monkeypatch.setattr(bootstrap, "verify_prepared_signature", lambda zst, sig: None)
    monkeypatch.setattr(bootstrap, "sha256_file", lambda path: "ab" * 32)

    bootstrap.prepare_bootstrap(
        signing_key="dev@counterparty.io", version=f"v{config.VERSION_STRING}"
    )

    assert len(calls) == 2
    out = capsys.readouterr().out
    assert "Prepared 2 snapshot(s)" in out
    # The digests to pin are printed as ready-to-paste SNAPSHOT_SHA256 entries.
    assert f'"counterparty.db.zst": "{"ab" * 32}",' in out
    assert f'"state.db.zst": "{"ab" * 32}",' in out


# --- bootstrap (download) ---


def test_bootstrap_no_snapshot_for_network(monkeypatch):
    monkeypatch.setattr(bootstrap, "clean_data_dir", lambda data_dir: None)
    monkeypatch.setattr(config, "NETWORK_NAME", "unknownnet")
    monkeypatch.setattr(config, "BOOTSTRAP_URLS", {"mainnet": []})

    with pytest.raises(SystemExit) as exc:
        bootstrap.bootstrap(no_confirm=True)
    assert exc.value.code == 1


def test_bootstrap_requires_pinned_hash_for_default_snapshots(monkeypatch):
    monkeypatch.setattr(bootstrap, "clean_data_dir", lambda data_dir: None)
    monkeypatch.setattr(config, "NETWORK_NAME", "mainnet")
    calls = []
    monkeypatch.setattr(
        bootstrap,
        "download_bootstrap_files",
        lambda data_dir, files, require_pinned_hash=False: calls.append(
            (files, require_pinned_hash)
        ),
    )

    bootstrap.bootstrap(no_confirm=True)
    bootstrap.bootstrap(
        no_confirm=True, snapshot_url="https://example.com/counterparty.db.v0.0.0.zst"
    )

    assert calls[0] == (config.BOOTSTRAP_URLS["mainnet"], True)
    assert calls[1][1] is False


# --- pinned snapshot digests ---


def test_default_snapshots_have_pinned_digests():
    # Bumping config.BOOTSTRAP_VERSION without pinning the new snapshots would
    # make `bootstrap` reject every default snapshot.
    for network, files in config.BOOTSTRAP_URLS.items():
        assert files, network
        for zst_url, _sig_url in files:
            filename = os.path.basename(zst_url)
            assert filename in SNAPSHOT_SHA256, f"{filename} has no pinned SHA-256 digest"
            assert re.fullmatch(r"[0-9a-f]{64}", SNAPSHOT_SHA256[filename]), filename


def write_snapshot(tmp_path, filename="counterparty.db.v0.0.0.zst", payload=b"snapshot"):
    zst_path = str(tmp_path / filename)
    with open(zst_path, "wb") as f:
        f.write(payload)
    return zst_path, hashlib.sha256(payload).hexdigest()


def test_sha256_file(tmp_path):
    zst_path, digest = write_snapshot(tmp_path, payload=b"x" * (3 * 1024 * 1024 + 7))
    assert bootstrap.sha256_file(zst_path) == digest


@pytest.mark.parametrize("require_pinned_hash", [True, False])
def test_check_snapshot_hash_match(tmp_path, monkeypatch, require_pinned_hash):
    zst_path, digest = write_snapshot(tmp_path)
    monkeypatch.setattr(bootstrap, "SNAPSHOT_SHA256", {os.path.basename(zst_path): digest})

    bootstrap.check_snapshot_hash(zst_path, require_pinned_hash)

    assert os.path.exists(zst_path)


@pytest.mark.parametrize("require_pinned_hash", [True, False])
def test_check_snapshot_hash_mismatch(tmp_path, monkeypatch, require_pinned_hash):
    # A pinned digest is enforced whatever URL the snapshot came from.
    zst_path, _digest = write_snapshot(tmp_path)
    monkeypatch.setattr(bootstrap, "SNAPSHOT_SHA256", {os.path.basename(zst_path): "00" * 32})

    with pytest.raises(SystemExit) as exc:
        bootstrap.check_snapshot_hash(zst_path, require_pinned_hash)

    assert exc.value.code == 1
    assert not os.path.exists(zst_path)


def test_check_snapshot_hash_unpinned_required(tmp_path, monkeypatch):
    zst_path, _digest = write_snapshot(tmp_path)
    monkeypatch.setattr(bootstrap, "SNAPSHOT_SHA256", {})

    with pytest.raises(SystemExit) as exc:
        bootstrap.check_snapshot_hash(zst_path, require_pinned_hash=True)

    assert exc.value.code == 1
    assert not os.path.exists(zst_path)


def test_check_snapshot_hash_unpinned_optional(tmp_path, monkeypatch, capsys):
    zst_path, _digest = write_snapshot(tmp_path)
    monkeypatch.setattr(bootstrap, "SNAPSHOT_SHA256", {})

    bootstrap.check_snapshot_hash(zst_path, require_pinned_hash=False)

    assert os.path.exists(zst_path)
    assert "relying on its signature only" in capsys.readouterr().out


def test_verify_and_decompress_checks_hash_before_signature(monkeypatch):
    calls = []
    monkeypatch.setattr(
        bootstrap,
        "check_snapshot_hash",
        lambda path, require_pinned_hash: calls.append(("hash", require_pinned_hash)),
    )
    monkeypatch.setattr(bootstrap, "check_signature", lambda path, url: calls.append(("sig",)))
    monkeypatch.setattr(bootstrap, "decompress_zst", lambda path: calls.append(("decompress",)))

    bootstrap.verify_and_decompress("snapshot.zst", "snapshot.sig", None, True)

    assert calls == [("hash", True), ("sig",), ("decompress",)]


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://user:s3cret@mirror.internal/counterparty.db.v0.0.0.zst",
            "Failed to download https://XXXXXXXX@mirror.internal/counterparty.db.v0.0.0.zst: "
            "InvalidURL",
        ),
        (
            "unknown://mirror.internal/counterparty.db.v0.0.0.zst",
            "Failed to download unknown://mirror.internal/counterparty.db.v0.0.0.zst: "
            "<urlopen error unknown url type: unknown>",
        ),
    ],
)
def test_download_error_hides_url_credentials(tmp_path, monkeypatch, capsys, url, expected):
    monkeypatch.setattr("urllib.request.getproxies", dict)
    monkeypatch.setattr("urllib.request._opener", None)

    with pytest.raises(SystemExit):
        bootstrap.download_bootstrap_files(str(tmp_path), bootstrap.generate_urls(url))

    out = capsys.readouterr().out
    assert expected in out
    assert "s3cret" not in out


def test_download_zst_hides_url_credentials(tmp_path, monkeypatch, capsys):
    url = "ftp://user:s3cret@mirror.internal/counterparty.db.v0.0.0.zst"
    requested = []

    def urlretrieve(requested_url, filepath):
        requested.append(requested_url)
        with open(filepath, "wb") as f:
            f.write(b"snapshot")

    monkeypatch.setattr("urllib.request.urlretrieve", urlretrieve)

    filepath = bootstrap.download_zst(str(tmp_path), url)

    assert requested == [url]
    assert filepath == str(tmp_path / "counterparty.db.v0.0.0.zst")
    out = capsys.readouterr().out
    assert "Downloaded ftp://XXXXXXXX@mirror.internal/counterparty.db.v0.0.0.zst" in out
    assert "s3cret" not in out
