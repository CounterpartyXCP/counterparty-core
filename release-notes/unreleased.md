# Unreleased

## Security

- Always mask the Bitcoin Core RPC password in the startup banner printed with
  `-v`. A password containing characters such as `+`, `/`, `=`, `@`, `:` or `%`
  was printed in clear. If such a banner was stored or shared, change the
  password.
- Mask the credentials embedded in URLs (`BACKEND_URL`, `API_ROOT` and `RPC`) in
  the configuration logged at debug level.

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
