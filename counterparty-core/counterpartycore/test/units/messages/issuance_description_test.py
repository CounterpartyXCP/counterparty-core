"""`protocol_fixes_11_7_0`: issuances that keep the description of an asset.

Once the description of an asset was locked, no issuance of that asset was valid
any more (issue #3520), and the lock itself did not survive a sweep. And an
issuance that kept the description of an asset reset its MIME type. The
transactions of these tests are composed, signed and mined like the ones of a
node.
"""

import pytest
from counterpartycore.lib import exceptions, ledger
from counterpartycore.lib.messages import sweep
from counterpartycore.test.fixtures.defaults import DEFAULT_PARAMS as DP
from counterpartycore.test.mocks.counterpartydbs import ProtocolChangesDisabled, run_scenario

OWNER = DP["addresses"][0]
OTHER = DP["addresses"][1]
ASSET = "LOCKEDDESC"
DESCRIPTION = "A description to keep"
LEGACY = ["protocol_fixes_11_7_0"]
PNG = "89504e470d0a1a0a"  # the content of a binary MIME type is in hexadecimal
REJECTED = "invalid: Cannot update a locked description"


def mine(db, bitcoind_mock, step, disabled=None):
    """Compose, sign and mine a transaction, below the activation height of the
    `disabled` protocol changes."""
    # Not the fourth element of a scenario step: a compose error would leave
    # the changes disabled for the tests that follow.
    with ProtocolChangesDisabled(disabled or []):
        run_scenario(db, bitcoind_mock, [step])


def issue(db, bitcoind_mock, source=OWNER, asset=ASSET, disabled=None, validate=True, **params):
    """Mine an issuance and return the record it left, valid or not. Without
    `validate`, the transaction is composed whatever validate() says about it,
    as by somebody who does not use this software: only the parser judges it."""
    step = [
        "issuance",
        {
            "source": source,
            "asset": asset,
            "quantity": 0,
            "transfer_destination": None,
            "divisible": True,
            "lock": None,
            "reset": None,
            "description": None,
        }
        | params,
        {"validate": validate},
    ]
    mine(db, bitcoind_mock, step, disabled)
    return last_issuance(db, asset)


def sweep_ownership(db, bitcoind_mock, source=OWNER, destination=OTHER, disabled=None):
    step = [
        "sweep",
        {
            "source": source,
            "destination": destination,
            "flags": sweep.FLAG_OWNERSHIP,
            "memo": None,
        },
        {},
    ]
    mine(db, bitcoind_mock, step, disabled)


def last_issuance(db, asset=ASSET):
    return ledger.issuances.get_issuances(db, asset=asset, first=True)[-1]


def lock_description(db, bitcoind_mock, description=DESCRIPTION, mime_type="", disabled=None):
    """Create ASSET with 1000 units and lock its description."""
    created = issue(db, bitcoind_mock, quantity=1000, description=description, mime_type=mime_type)
    assert created["status"] == "valid"
    locked = issue(db, bitcoind_mock, description="LOCK_DESCRIPTION", disabled=disabled)
    assert locked["status"] == "valid"
    assert locked["description_locked"]
    assert locked["description"] == description
    return locked


def test_no_issuance_was_valid_before_activation(ledger_db, bitcoind_mock):
    lock_description(ledger_db, bitcoind_mock)

    # The transfer of ownership of the issue: nothing but a destination.
    with pytest.raises(exceptions.ComposeError, match="Cannot update a locked description"):
        issue(ledger_db, bitcoind_mock, transfer_destination=OTHER, disabled=LEGACY)

    # The parser read it the same way, with or without a description.
    for params in (
        {"transfer_destination": OTHER},
        {"quantity": 500},
        {"lock": True},
        {"description": DESCRIPTION},
    ):
        rejected = issue(ledger_db, bitcoind_mock, validate=False, disabled=LEGACY, **params)
        assert rejected["status"] == REJECTED, params

    assert ledger.issuances.get_asset(ledger_db, ASSET)["issuer"] == OWNER
    assert ledger.supplies.asset_supply(ledger_db, ASSET) == 1000


def test_ownership_of_a_description_locked_asset_can_be_transferred(ledger_db, bitcoind_mock):
    lock_description(ledger_db, bitcoind_mock)

    transfer = issue(ledger_db, bitcoind_mock, transfer_destination=OTHER)

    assert transfer["status"] == "valid"
    assert transfer["transfer"]
    assert transfer["issuer"] == OTHER
    assert transfer["description"] == DESCRIPTION
    assert transfer["asset_events"] == "transfer"

    # The new owner is bound by the lock as well, although the issuance of the
    # transfer does not carry the flag.
    assert not transfer["description_locked"]
    with pytest.raises(exceptions.ComposeError, match="Cannot update a locked description"):
        issue(ledger_db, bitcoind_mock, source=OTHER, description="Another description")
    rejected = issue(
        ledger_db,
        bitcoind_mock,
        source=OTHER,
        description="Another description",
        validate=False,
    )
    assert rejected["status"] == REJECTED
    assert ledger.issuances.get_asset(ledger_db, ASSET)["description"] == DESCRIPTION

    # And it owns the asset: it can transfer it back.
    back = issue(ledger_db, bitcoind_mock, source=OTHER, transfer_destination=OWNER)
    assert back["status"] == "valid"
    assert back["issuer"] == OWNER


def test_supply_of_a_description_locked_asset_can_be_issued_and_locked(ledger_db, bitcoind_mock):
    lock_description(ledger_db, bitcoind_mock)

    more = issue(ledger_db, bitcoind_mock, quantity=500)
    assert more["status"] == "valid"
    assert more["description"] == DESCRIPTION
    assert ledger.supplies.asset_supply(ledger_db, ASSET) == 1500
    assert ledger.balances.get_balance(ledger_db, OWNER, ASSET) == 1500

    locked = issue(ledger_db, bitcoind_mock, lock=True)
    assert locked["status"] == "valid"
    assert locked["locked"]
    assert locked["description"] == DESCRIPTION

    rejected = issue(ledger_db, bitcoind_mock, quantity=1, validate=False)
    assert rejected["status"] == "invalid: locked asset and non‐zero quantity"


def test_the_current_description_can_be_sent_back(ledger_db, bitcoind_mock):
    """Some wallets send the description of the asset with every issuance."""
    lock_description(ledger_db, bitcoind_mock)

    transfer = issue(ledger_db, bitcoind_mock, transfer_destination=OTHER, description=DESCRIPTION)

    assert transfer["status"] == "valid"
    assert transfer["issuer"] == OTHER
    assert transfer["description"] == DESCRIPTION
    assert transfer["asset_events"] == "transfer"


@pytest.mark.parametrize(
    "params",
    [
        {"description": "Another description"},
        {"description": ""},  # an empty description is not a missing one: it erases
        {"description": DESCRIPTION.upper()},
        {"description": "LOCK"},
        {"description": "Another description", "transfer_destination": OTHER},
    ],
)
def test_a_locked_description_cannot_be_changed(ledger_db, bitcoind_mock, params):
    lock_description(ledger_db, bitcoind_mock)

    with pytest.raises(exceptions.ComposeError, match="Cannot update a locked description"):
        issue(ledger_db, bitcoind_mock, **params)
    rejected = issue(ledger_db, bitcoind_mock, validate=False, **params)

    assert rejected["status"] == REJECTED
    asset = ledger.issuances.get_asset(ledger_db, ASSET)
    assert asset["description"] == DESCRIPTION
    assert asset["issuer"] == OWNER
    assert not asset["locked"]


def test_a_description_locked_asset_cannot_be_reset(ledger_db, bitcoind_mock):
    lock_description(ledger_db, bitcoind_mock)

    with pytest.raises(
        exceptions.ComposeError, match="Cannot reset issuance with locked description"
    ):
        issue(ledger_db, bitcoind_mock, reset=True)


def test_a_sweep_lifted_the_lock_before_activation(ledger_db, bitcoind_mock):
    lock_description(ledger_db, bitcoind_mock)
    sweep_ownership(ledger_db, bitcoind_mock, disabled=LEGACY)
    assert last_issuance(ledger_db)["issuer"] == OTHER

    changed = issue(
        ledger_db, bitcoind_mock, source=OTHER, description="Another description", disabled=LEGACY
    )

    assert changed["status"] == "valid"
    assert changed["description"] == "Another description"


def test_a_sweep_does_not_lift_the_lock(ledger_db, bitcoind_mock):
    lock_description(ledger_db, bitcoind_mock)
    sweep_ownership(ledger_db, bitcoind_mock)
    swept = last_issuance(ledger_db)
    assert swept["issuer"] == OTHER
    assert not swept["description_locked"]

    with pytest.raises(exceptions.ComposeError, match="Cannot update a locked description"):
        issue(ledger_db, bitcoind_mock, source=OTHER, description="Another description")
    rejected = issue(
        ledger_db,
        bitcoind_mock,
        source=OTHER,
        description="Another description",
        validate=False,
    )
    assert rejected["status"] == REJECTED

    # The new owner can still do everything else.
    assert issue(ledger_db, bitcoind_mock, source=OTHER, quantity=10)["status"] == "valid"
    assert ledger.issuances.get_asset(ledger_db, ASSET)["description"] == DESCRIPTION


def test_a_lock_lifted_before_activation_is_back(ledger_db, bitcoind_mock):
    """The assets whose lock a sweep lifted are locked again from the activation
    height: the lock is read from every issuance, not from the latest one."""
    lock_description(ledger_db, bitcoind_mock)
    sweep_ownership(ledger_db, bitcoind_mock, disabled=LEGACY)

    rejected = issue(
        ledger_db,
        bitcoind_mock,
        source=OTHER,
        description="Another description",
        validate=False,
    )

    assert rejected["status"] == REJECTED
    assert ledger.issuances.is_asset_description_locked(ledger_db, ASSET)


def test_the_mime_type_is_locked_with_the_description(ledger_db, bitcoind_mock):
    locked = lock_description(ledger_db, bitcoind_mock, description=PNG, mime_type="image/png")
    # The issuance that locks the description declares no MIME type.
    assert locked["mime_type"] == "image/png"

    # Neither does a transfer of ownership ...
    transfer = issue(ledger_db, bitcoind_mock, transfer_destination=OTHER)
    assert transfer["status"] == "valid"
    assert transfer["description"] == PNG
    assert transfer["mime_type"] == "image/png"

    # ... and the one an issuance declares is not taken, even with the same
    # content: read as text/html, this content is another description.
    relabelled = issue(
        ledger_db, bitcoind_mock, source=OTHER, description=PNG, mime_type="text/html", lock=True
    )
    assert relabelled["status"] == "valid"
    assert relabelled["locked"]
    assert relabelled["description"] == PNG
    assert relabelled["mime_type"] == "image/png"

    sweep_ownership(ledger_db, bitcoind_mock, source=OTHER, destination=OWNER)
    swept = last_issuance(ledger_db)
    assert swept["issuer"] == OWNER
    assert swept["mime_type"] == "image/png"


def test_the_mime_type_was_reset_before_activation(ledger_db, bitcoind_mock):
    locked = lock_description(
        ledger_db, bitcoind_mock, description=PNG, mime_type="image/png", disabled=LEGACY
    )
    assert locked["description"] == PNG
    assert locked["mime_type"] == "text/plain"

    sweep_ownership(ledger_db, bitcoind_mock, disabled=LEGACY)
    assert last_issuance(ledger_db)["mime_type"] == "text/plain"


def test_an_issuance_that_keeps_the_description_keeps_its_mime_type(ledger_db, bitcoind_mock):
    """Whether the description is locked or not."""
    created = issue(ledger_db, bitcoind_mock, quantity=1000, description=PNG, mime_type="image/png")
    assert created["mime_type"] == "image/png"

    # No description in the message.
    more = issue(ledger_db, bitcoind_mock, quantity=500)
    assert more["status"] == "valid"
    assert more["description"] == PNG
    assert more["mime_type"] == "image/png"

    # The current description, sent back without its MIME type.
    same = issue(ledger_db, bitcoind_mock, description=PNG)
    assert same["status"] == "valid"
    assert same["description"] == PNG
    assert same["mime_type"] == "image/png"
    assert same["asset_events"] == ""

    # LOCK for a description locks the supply.
    locked = issue(ledger_db, bitcoind_mock, description="LOCK")
    assert locked["status"] == "valid"
    assert locked["locked"]
    assert locked["description"] == PNG
    assert locked["mime_type"] == "image/png"

    sweep_ownership(ledger_db, bitcoind_mock)
    swept = last_issuance(ledger_db)
    assert swept["issuer"] == OTHER
    assert swept["description"] == PNG
    assert swept["mime_type"] == "image/png"

    assert not ledger.issuances.is_asset_description_locked(ledger_db, ASSET)


def test_a_reset_that_keeps_the_description_keeps_its_mime_type(ledger_db, bitcoind_mock):
    issue(ledger_db, bitcoind_mock, quantity=1000, description=PNG, mime_type="image/png")

    reset = issue(ledger_db, bitcoind_mock, quantity=500, reset=True)

    assert reset["status"] == "valid"
    assert reset["asset_events"] == "reset"
    assert reset["description"] == PNG
    assert reset["mime_type"] == "image/png"
    assert ledger.supplies.asset_supply(ledger_db, ASSET) == 500


def test_a_new_description_takes_the_mime_type_of_its_message(ledger_db, bitcoind_mock):
    issue(ledger_db, bitcoind_mock, quantity=1000, description=PNG, mime_type="image/png")

    text = issue(ledger_db, bitcoind_mock, description="Another description")
    assert text["status"] == "valid"
    assert text["description"] == "Another description"
    assert text["mime_type"] == "text/plain"
    assert text["asset_events"] == "change_description"

    image = issue(ledger_db, bitcoind_mock, description=PNG, mime_type="image/png")
    assert image["status"] == "valid"
    assert image["description"] == PNG
    assert image["mime_type"] == "image/png"
    assert image["asset_events"] == "change_description"


def test_keeping_the_description_reset_the_mime_type_before_activation(ledger_db, bitcoind_mock):
    issue(ledger_db, bitcoind_mock, quantity=1000, description=PNG, mime_type="image/png")

    more = issue(ledger_db, bitcoind_mock, quantity=500, disabled=LEGACY)
    assert more["status"] == "valid"
    assert more["description"] == PNG
    assert more["mime_type"] == "text/plain"

    issue(ledger_db, bitcoind_mock, description=PNG, mime_type="image/png")
    locked = issue(ledger_db, bitcoind_mock, lock=True, disabled=LEGACY)
    assert locked["locked"]
    assert locked["mime_type"] == "text/plain"

    issue(ledger_db, bitcoind_mock, description=PNG, mime_type="image/png")
    sweep_ownership(ledger_db, bitcoind_mock, disabled=LEGACY)
    swept = last_issuance(ledger_db)
    assert swept["description"] == PNG
    assert swept["mime_type"] == "text/plain"


def fairminter(db, bitcoind_mock, disabled=None, **params):
    step = [
        "fairminter",
        {
            "source": OWNER,
            "asset": ASSET,
            "asset_parent": "",
            "price": 0,
            "quantity_by_price": 1,
            "max_mint_per_tx": 10,
        }
        | params,
        {},
    ]
    mine(db, bitcoind_mock, step, disabled)
    return last_issuance(db)


def test_a_fairminter_keeps_the_lock_and_the_mime_type(ledger_db, bitcoind_mock):
    lock_description(ledger_db, bitcoind_mock, description=PNG, mime_type="image/png")

    opened = fairminter(ledger_db, bitcoind_mock)

    assert opened["status"] == "valid"
    assert opened["asset_events"] == "open_fairminter"
    assert opened["description"] == PNG
    assert opened["mime_type"] == "image/png"
    # The issuance of a fairminter does not carry the flag either.
    assert not opened["description_locked"]
    assert ledger.issuances.is_asset_description_locked(ledger_db, ASSET)


def test_a_fairminter_that_keeps_the_description_keeps_its_mime_type(ledger_db, bitcoind_mock):
    issue(ledger_db, bitcoind_mock, quantity=1000, description=PNG, mime_type="image/png")

    opened = fairminter(ledger_db, bitcoind_mock)

    assert opened["asset_events"] == "open_fairminter"
    assert opened["description"] == PNG
    assert opened["mime_type"] == "image/png"


def test_a_fairminter_reset_the_mime_type_before_activation(ledger_db, bitcoind_mock):
    issue(ledger_db, bitcoind_mock, quantity=1000, description=PNG, mime_type="image/png")

    opened = fairminter(ledger_db, bitcoind_mock, disabled=LEGACY)

    assert opened["description"] == PNG
    assert opened["mime_type"] == "text/plain"


def test_a_fairminter_cannot_change_a_description_whose_lock_was_lifted(ledger_db, bitcoind_mock):
    lock_description(ledger_db, bitcoind_mock)
    sweep_ownership(ledger_db, bitcoind_mock, disabled=LEGACY)

    with pytest.raises(exceptions.ComposeError, match="is locked"):
        fairminter(ledger_db, bitcoind_mock, source=OTHER, description="Another description")
