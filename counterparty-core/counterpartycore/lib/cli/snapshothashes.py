# SHA-256 digests of the published bootstrap snapshots, pinned in the source.
#
# `counterparty-server bootstrap` checks every downloaded snapshot against this
# table in addition to its GnuPG signature (see `publickeys.py`). A snapshot
# whose file name is listed here must match its digest, whatever URL it was
# downloaded from. The default snapshots (`config.BOOTSTRAP_URLS`) must be
# listed here, so their integrity no longer rests on the signing key alone:
# Ed25519, like any elliptic-curve or RSA signature scheme, is expected to need
# replacing by a post-quantum scheme, while SHA-256 remains secure. A snapshot
# from `--bootstrap-url` whose file name is not listed falls back to the
# signature check only.
#
# `counterparty-server prepare-bootstrap` prints the entries to add here for
# the snapshots it prepares. Add them in the same pull request that bumps
# `config.BOOTSTRAP_VERSION`, and never replace a published snapshot in the
# bucket: releases that pinned its digest would reject the new file.

SNAPSHOT_SHA256 = {
    # v11.6.0
    "counterparty.db.v11.6.0.zst": "f1525e708a22d16c3c96d14b8d13d146c5a2cb3cf10d25030b2f89658fa65834",
    "state.db.v11.6.0.zst": "62ec4c6c86622bd175a63f0f1da427fd1beec889883517d720c2d6e432fcd4d1",
    "counterparty.testnet4.db.v11.6.0.zst": "80791e2611f341fae63d751397565a36a5038872e36902047272052cdd67626f",
    "state.testnet4.db.v11.6.0.zst": "c51de91d0c09cbb977e997c6b33c92a407c21e0cac28dddc8587238b895a52fc",
    "counterparty.signet.db.v11.6.0.zst": "6548a47f04493f37eea1d6bcedc81778b5fb33d447b83ea21c5ea9a1ea03d67a",
    "state.signet.db.v11.6.0.zst": "d4936db68ce2bd9c185d3335e44f2279fba3dda3eced7da3a249b0c9dc2b8bc2",
}
