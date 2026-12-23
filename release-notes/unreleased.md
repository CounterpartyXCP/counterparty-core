# Unreleased

## Bootstrap

- Pin the SHA-256 digest of every published bootstrap snapshot in the source
  (`counterpartycore/lib/cli/snapshothashes.py`) and check each downloaded
  snapshot against it, in addition to its GnuPG signature. The default
  snapshots must match a pinned digest, so their integrity no longer rests on
  the Ed25519 signing key alone, an elliptic-curve scheme that will need
  replacing by a post-quantum one. A pinned digest is also enforced for a
  snapshot downloaded with `--bootstrap-url`; a snapshot this release does not
  know still relies on its signature only, with a warning.
- `counterparty-server prepare-bootstrap` prints the digests to pin for the
  snapshots it prepares.

## Telemetry

- Switch node telemetry to `https://telemetry.counterparty.io` (`gzip` JSON over
  HTTPS with a 3-second timeout) and remove the `influxdb-client` dependency.
- Dispatch block telemetry heartbeats asynchronously so telemetry network
  errors or timeouts never block `receive_rawblock` or report false Sentry
  exceptions.
- Persist `.counterparty-node-uuid` in `DATA_DIR` so containerized nodes keep a
  single anonymous identifier across restarts. An existing identifier is copied
  there from its previous location, which is left in place.
- Automatically disable telemetry, with a log message, when `backend-connect`
  uses a `.onion` address.

## API

- Stop serving `/v2/bitcoin/getmempoolinfo`, `/v2/bitcoin/addresses/utxos`,
  `/v2/bitcoin/addresses/<address>/utxos` and
  `/v2/bitcoin/addresses/<address>/transactions?unconfirmed=true` from the
  per-block API cache. Their answers follow the node's mempool, so they could be
  up to one block old: stale mempool info, outputs already spent in the mempool,
  and missing unconfirmed outputs. They are now sent with
  `Cache-Control: no-store`. Other `/v2/bitcoin/` routes stay cached.
- Document the `address` path parameter of
  `/v2/bitcoin/addresses/<address>/utxos` (description and example).

## Reliability

- Retry the blockchain watcher startup in a loop. With misconfigured ZMQ
  notifications, the recursive retry crashed the server with `RecursionError`
  after about 1,000 attempts (about 1.5 hours) instead of logging the real
  error.
- Stop the blockchain watcher from pinning a CPU core with `--no-mempool` by
  idling 0.1 seconds per loop iteration.

## Codebase

- Upgrade the Docker image from Alpine 3.18, which is end-of-life, to Alpine
  3.23, and apply pending Alpine security updates when the image is built. The
  image now runs Python 3.12 instead of 3.11.
- Remove `httpie`, `busybox-extras` (`telnet`), `netcat-openbsd` and `htop`
  from the Docker image, along with the build-only `pip` and `maturin`. The
  BusyBox `nc`, `wget`, `ps` and `top` remain available for debugging.
