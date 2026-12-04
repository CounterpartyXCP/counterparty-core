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
