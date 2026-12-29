# Release Notes - Counterparty Core v11.7.0 (2026-12-28)

This release keeps credentials out of the startup banner, logs, error messages and Sentry reports, fixes API responses that were served stale after a reorganization or from the node's mempool, pins the SHA-256 digests of the bootstrap snapshots in the source, and moves node telemetry to non-blocking HTTPS heartbeats. It also fixes two blockchain watcher bugs, upgrades the Docker image to Alpine 3.23, and updates dependencies for security advisories.

# Upgrading

To upgrade, download the latest version of `counterparty-core` and restart `counterparty-server`.

**No reparse, rollback or State DB rebuild is required, and the API stays available throughout.** This release contains no database migration and no protocol change.

**Nodes still running v11.5.0 or earlier must roll back before starting v11.7.0.** Database upgrade actions only run for the version being installed, so skipping v11.6.0 also skips its mainnet rollback to block 973,417, and skipping v11.5.0 skips its rollback to the `require_reveal_source_signature` activation height. From v11.5.0, run `counterparty-server rollback 973417` on mainnet once with v11.7.0 installed, then start the server; nothing is needed on the other networks. From v11.4.0 or earlier, run `counterparty-server rollback 969320` instead (testnet3: 5151805, testnet4: 154564, signet: 324359). This rolls back both the Ledger DB and the State DB. Alternatively, bootstrap again.

With Docker Compose:

```bash
cd counterparty-core
git pull
docker compose stop counterparty-core
docker compose --profile mainnet up -d
```

or use `ctrl-c` to interrupt the server:

```bash
cd counterparty-core
git pull
cd counterparty-rs
pip install -e .
cd ../counterparty-core
pip install -e .
counterparty-server start
```

The v11.6.0 bootstrap snapshots remain valid and are selected automatically by `counterparty-server bootstrap`, which now also checks them against the SHA-256 digests pinned in this release.

Check the following before upgrading:

- **Bitcoin Core RPC password.** Before this release, the startup banner printed with `-v` showed a password containing `+`, `/`, `=`, `@`, `:` or `%` in clear. If such a banner was stored or shared, change the password.
- **`electrs-url`.** The server refuses to start when the credentials of an `electrs-url` contain a raw `/`, `?` or `#`, or when its path contains an `@`. Percent-encode the special characters of the credentials and write an `@` in the path as `%40`.
- **Telemetry.** Heartbeats are now sent to `https://telemetry.counterparty.io` (port 443) instead of port 8086. Nodes behind an egress firewall must allow the new destination, or the heartbeats are dropped without affecting the node. `--no-telemetry` still disables them.
- **Docker.** The image runs Python 3.12 on Alpine 3.23 and no longer ships `httpie`, `telnet`, `netcat-openbsd`, `htop`, `pip` or `maturin`. Scripts that run these tools inside the container must be adapted.

# ChangeLog

## Security

- Always mask the Bitcoin Core RPC password in the startup banner printed with `-v`. A password containing characters such as `+`, `/`, `=`, `@`, `:` or `%` was printed in clear. If such a banner was stored or shared, change the password.
- Mask the credentials embedded in URLs (`BACKEND_URL`, `API_ROOT` and `RPC`) in the configuration logged at debug level.
- Send the Bitcoin Core RPC credentials separately from the backend URL, which is quoted in error messages. A `backend-password` containing `/`, `?` or `#` now works instead of failing with an error that shows it, and one containing `%` is sent as written: do not percent-encode it.
- Keep the credentials of an `electrs-url` out of error messages and logs. Special characters in them must be percent-encoded, and an `@` in the path must be written `%40`: the server now refuses to start with an ambiguous URL.
- Mask passwords, cookies, tokens, keys and URL credentials in the output of `counterparty-server show-params`, and URL credentials inside lists such as `ELECTRS_URLS` in the configuration logged at debug level.
- Stop logging the key of the Sentry DSN, and stop sending the command line and the local variables of stack frames to Sentry, since they can contain credentials.
- Keep the Slack webhook URL (`SLACK_HOOK`) out of error messages and Sentry reports. `counterparty-server rebuild` no longer stops when Slack cannot be reached.
- Mask the credentials of a `--bootstrap-url` in the output of `counterparty-server bootstrap`.
- Accept a bare `%` in `server.conf` values. It stopped the server with an error that quoted the value. `%%` is still read as `%`, except in a value that also contains a bare `%`, which is read as written.

## Bootstrap

- Pin the SHA-256 digest of every published bootstrap snapshot in the source (`counterpartycore/lib/cli/snapshothashes.py`) and check each downloaded snapshot against it, in addition to its GnuPG signature. The default snapshots must match a pinned digest, so their integrity no longer rests on the Ed25519 signing key alone, an elliptic-curve scheme that will need replacing by a post-quantum one. A pinned digest is also enforced for a snapshot downloaded with `--bootstrap-url`; a snapshot this release does not know still relies on its signature only, with a warning.
- `counterparty-server prepare-bootstrap` prints the digests to pin for the snapshots it prepares.

## Telemetry

- Switch node telemetry to `https://telemetry.counterparty.io` (`gzip` JSON over HTTPS with a 3-second timeout) and remove the `influxdb-client` dependency.
- Dispatch block telemetry heartbeats asynchronously so telemetry network errors or timeouts never block `receive_rawblock` or report false Sentry exceptions.
- Persist `.counterparty-node-uuid` in `DATA_DIR` so containerized nodes keep a single anonymous identifier across restarts. An existing identifier is copied there from its previous location, which is left in place.
- Automatically disable telemetry, with a log message, when `backend-connect` uses a `.onion` address.

## API

- Stop serving `/v2/bitcoin/getmempoolinfo`, `/v2/bitcoin/addresses/utxos`, `/v2/bitcoin/addresses/<address>/utxos` and `/v2/bitcoin/addresses/<address>/transactions?unconfirmed=true` from the per-block API cache. Their answers follow the node's mempool, so they could be up to one block old: stale mempool info, outputs already spent in the mempool, and missing unconfirmed outputs. They are now sent with `Cache-Control: no-store`. Other `/v2/bitcoin/` routes stay cached.
- Fix stale `/v2/blocks/<block_index>` and `/v2/blocks/<block_index>/...` responses. They were cached by URL alone, so they could be served until they were evicted from the cache or the server restarted: empty lists for a block requested before it was parsed, and the contents of an orphaned block after a reorganization. They are now cached by block hash, and a block that is not parsed yet is not cached and is sent with `Cache-Control: no-store`. `/v2/blocks/<block_index>/expirations`, `/v2/blocks/<block_index>/fairminters` and `/v2/blocks/<block_hash>` are cached until the next block, so a fairminter's status is no longer frozen at its first request.
- Stop serving the responses cached until the next block, such as `/v2/blocks/last`, after a reorganization that replaces the last block at the same height. They were cached by block height, which does not change in that case, so the orphaned block kept being served until the next one.
- Document the `address` path parameter of `/v2/bitcoin/addresses/<address>/utxos` (description and example).
- Fix `/v2/pools/<asset1>/<asset2>/quote/withdraw?verbose=true`, which failed with a 500 error (`KeyError: 'divisible'`) for any pool with liquidity. The quote now includes `supply_normalized` (#3497).
- Fix intermittent 500 errors (`ThreadingViolationError`) on concurrent `/v2/transactions/info` requests. The UTXO balance lookup now uses the database connection of the request instead of one shared between threads (#3498). The asset lookup of the `pooldeposit` and `poolwithdraw` compose endpoints had the same problem.

## Reliability

- Retry the blockchain watcher startup in a loop. With misconfigured ZMQ notifications, the recursive retry crashed the server with `RecursionError` after about 1,000 attempts (about 1.5 hours) instead of logging the real error.
- Stop the blockchain watcher from pinning a CPU core with `--no-mempool` by idling 0.1 seconds per loop iteration.

## Codebase

- Upgrade the Docker image from Alpine 3.18, which is end-of-life, to Alpine 3.23, and apply pending Alpine security updates when the image is built. The image now runs Python 3.12 instead of 3.11.
- Remove `httpie`, `busybox-extras` (`telnet`), `netcat-openbsd` and `htop` from the Docker image, along with the build-only `pip` and `maturin`. The BusyBox `nc`, `wget`, `ps` and `top` remain available for debugging.
- Bump `serde_json` to 1.0.157 (RUSTSEC-2026-0649, RUSTSEC-2026-0650, RUSTSEC-2026-0659) and `serde` to 1.0.230 in `counterparty-rs` and `counterparty-client`, and replace the yanked `serde` 1.0.229 and `pin-project-lite` releases (now 0.2.19).
- Bump `zbus` to 5.19.1 (RUSTSEC-2026-0724) in `counterparty-client`. The crate is only built on Linux, for the system keyring.

# Credits

- Ouziel Slama
- Adam Krellenstein
- namuyang
