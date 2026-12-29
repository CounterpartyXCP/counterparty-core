"""
Allow simultaneous lock and transfer.
"""

import decimal
import logging
import struct

import cbor2

from counterpartycore.lib import config, exceptions, ledger
from counterpartycore.lib.ledger.currentstate import CurrentState
from counterpartycore.lib.parser import messagetype, protocol
from counterpartycore.lib.utils import assetnames, helpers

logger = logging.getLogger(config.LOGGER_NAME)
D = decimal.Decimal

FORMAT_1 = ">QQ?"
LENGTH_1 = 8 + 8 + 1
FORMAT_2 = ">QQ??If"
LENGTH_2 = 8 + 8 + 1 + 1 + 4 + 4
SUBASSET_FORMAT = ">QQ?B"
SUBASSET_FORMAT_LENGTH = 8 + 8 + 1 + 1
ID = 20
SUBASSET_ID = 21
# NOTE: Pascal strings are used for storing descriptions for backwards‐compatibility.

# Lock Reset issuances. Default composed message
LR_ISSUANCE_ID = 22
LR_SUBASSET_ID = 23

DESCRIPTION_MARK_BYTE = b"\xc0"
DESCRIPTION_NULL_ACTION = "NULL"


def validate(
    db,
    source,
    asset,
    quantity,
    divisible,
    lock,
    reset,
    callable_,
    call_date,
    call_price,
    description,
    subasset_parent,
    subasset_longname,
    block_index,
    mime_type="",
):
    problems = []
    fee = 0

    if asset in (config.BTC, config.XCP):
        problems.append(f"cannot issue {config.BTC} or {config.XCP}")

    if call_date is None:
        call_date = 0
    if call_price is None:
        call_price = 0.0
    description_omitted = description is None
    if description is None:
        description = ""
    if divisible is None:
        divisible = True
    if lock is None:
        lock = False
    if reset is None:
        reset = False

    if isinstance(call_price, int):
        call_price = float(call_price)
    # ^ helps especially with calls from JS‐based clients, where parseFloat(15) returns 15 (not 15.0), which json takes as an int

    if not isinstance(quantity, int):
        problems.append("quantity must be in satoshis")
        return call_date, call_price, problems, fee, description, divisible, None, None
    if call_date and not isinstance(call_date, int):
        problems.append("call_date must be epoch integer")
        return call_date, call_price, problems, fee, description, divisible, None, None
    if call_price and not isinstance(call_price, float):
        problems.append("call_price must be a float")
        return call_date, call_price, problems, fee, description, divisible, None, None

    if quantity < 0:
        problems.append("negative quantity")
    if call_price < 0:
        problems.append("negative call price")
    if call_date < 0:
        problems.append("negative call date")

    # Callable, or not.
    if not callable_:
        if protocol.enabled("default_values_for_callable"):  # Protocol change.
            call_date = 0
            call_price = 0.0
        elif protocol.enabled("enable_rematch"):  # Protocol change.
            if call_date:
                problems.append("call date for non‐callable asset")
            if call_price:
                problems.append("call price for non‐callable asset")

    # Valid re-issuance?
    issuances = ledger.issuances.get_issuances(
        db, asset=asset, status="valid", first=True, current_block_index=block_index
    )
    reissued_asset_longname = None
    content_locked = False
    if issuances:
        reissuance = True
        last_issuance = issuances[-1]
        reissued_asset_longname = last_issuance["asset_longname"]
        issuance_locked = False
        if protocol.enabled("issuance_lock_fix"):
            for issuance in issuances:
                if issuance["locked"]:
                    issuance_locked = True
                    break
        elif last_issuance["locked"]:
            # before the issuance_lock_fix, only the last issuance was checked
            issuance_locked = True

        if last_issuance["fair_minting"]:
            problems.append("cannot issue during fair minting")

        if last_issuance["issuer"] != source:
            problems.append("issued by another address")
        if (bool(last_issuance["divisible"]) != bool(divisible)) and (
            (not protocol.enabled("cip03", block_index)) or (not reset)
        ):
            problems.append("cannot change divisibility")
        if not protocol.enabled("issuance_callable_lock_fix", block_index):
            if (
                not protocol.enabled("issuance_callability_parameters_removal", block_index)
            ) and bool(last_issuance["callable"]) != bool(callable_):
                problems.append("cannot change callability")
            if last_issuance["call_date"] > call_date and (
                call_date != 0
                or (
                    not protocol.enabled("default_values_for_callable")
                    and not protocol.is_test_network()
                )
            ):
                problems.append("cannot advance call date")
            if last_issuance["call_price"] > call_price:
                problems.append("cannot reduce call price")
        if issuance_locked and quantity:
            problems.append("locked asset and non‐zero quantity")
        if issuance_locked and reset:
            problems.append("cannot reset a locked asset")
        if protocol.enabled(
            "lockable_issuance_descriptions", block_index
        ) and ledger.issuances.is_description_locked(issuances, block_index):
            if protocol.enabled("protocol_fixes_11_7_0", block_index):
                # The description is left as it is when the issuance carries
                # none (compose) or the current one: parse() gets the current
                # one from unpack() for a message without a description, and
                # some wallets send it back with every issuance.
                if not description_omitted and description != last_issuance["description"]:
                    problems.append("Cannot update a locked description")
                # parse() keeps the MIME type of a description that does not
                # change, so the one of the message is not checked.
                content_locked = True
            else:
                # `description` is never None here (see above): until
                # `protocol_fixes_11_7_0`, no issuance at all was valid once the
                # description was locked, not even a transfer of ownership.
                problems.append("Cannot update a locked description")
            if reset:
                problems.append("Cannot reset issuance with locked description")
    else:
        reissuance = False
        if description.lower() == "lock":
            problems.append("cannot lock a non‐existent asset")
        # if destination:
        #    problems.append('cannot transfer a non‐existent asset')
        if reset:
            problems.append("cannot reset a non existent asset")
        if protocol.enabled(
            "fairmint_pool", block_index=block_index
        ) and ledger.issuances.get_active_fairminter_by_lp_asset(db, asset):
            problems.append(f"{asset} is earmarked by an active fairminter")

    # validate parent ownership for subasset
    if subasset_longname is not None and not reissuance:
        parent_issuances = ledger.issuances.get_issuances(
            db, asset=subasset_parent, status="valid", first=True, current_block_index=block_index
        )
        if parent_issuances:
            last_parent_issuance = parent_issuances[-1]
            if last_parent_issuance["issuer"] != source:
                problems.append("parent asset owned by another address")
        else:
            problems.append("parent asset not found")

    # validate subasset issuance is not a duplicate
    if subasset_longname is not None and not reissuance:
        assets = ledger.issuances.get_assets_by_longname(db, subasset_longname)
        if len(assets) > 0:
            problems.append("subasset already exists")

        # validate that the actual asset is numeric
        if asset[0] != "A":
            problems.append("a subasset must be a numeric asset")

    # Check for existence of fee funds.
    if quantity or protocol.enabled("pay_only_first_issuance", block_index=block_index):
        if not reissuance or (
            not protocol.enabled("enable_rematch", block_index=block_index)
            and not protocol.is_test_network()
        ):  # Pay fee only upon first issuance. (Protocol change.)
            cursor = db.cursor()
            balance = ledger.balances.get_balance(db, source, config.XCP)
            cursor.close()
            if protocol.enabled("numeric_asset_names", block_index=block_index):
                if subasset_longname is not None and protocol.enabled(
                    "subassets", block_index=block_index
                ):
                    if protocol.enabled("free_subassets", block_index):
                        fee = 0
                    else:
                        # subasset issuance is 0.25
                        fee = int(0.25 * config.UNIT)
                elif len(asset) >= 13:
                    fee = 0
                else:
                    fee = int(0.5 * config.UNIT)
            elif protocol.enabled("issuance_fee_update_3", block_index=block_index):
                fee = int(0.5 * config.UNIT)
            elif protocol.enabled("issuance_fee_update_2", block_index=block_index):
                fee = 5 * config.UNIT
            elif protocol.enabled("issuance_fee_update_1", block_index=block_index):
                fee = 5
            if fee and (balance < fee):
                problems.append("insufficient funds")

    if not protocol.enabled("no_zero_expiration"):  # Protocol change.
        if len(description) > 42:
            problems.append("description too long")

    # For SQLite3
    call_date = min(call_date, config.MAX_INT)
    assert isinstance(quantity, int)
    if reset and protocol.enabled("cip03", block_index):  # reset will overwrite the quantity
        if quantity > config.MAX_INT:
            problems.append("total quantity overflow")
    else:
        total = sum(issuance["quantity"] for issuance in issuances)
        if total + quantity > config.MAX_INT:
            problems.append("total quantity overflow")

    if protocol.enabled("cip03", block_index) and reset and issuances:
        # Checking that all supply are held by the owner of the asset
        balances = ledger.balances.get_asset_balances(db, asset)

        if len(balances) == 0:
            if ledger.supplies.asset_supply(db, asset) > 0:
                problems.append("Cannot reset an asset with no holder")
        elif len(balances) > 1:
            problems.append("Cannot reset an asset with many holders")
        elif len(balances) == 1:
            if balances[0]["address"] != last_issuance["issuer"]:
                problems.append("Cannot reset an asset held by a different address than the owner")

    # if destination and quantity:
    #    problems.append('cannot issue and transfer simultaneously')

    # For SQLite3
    if protocol.enabled("integer_overflow_fix", block_index=block_index) and (
        fee > config.MAX_INT or quantity > config.MAX_INT
    ):
        problems.append("integer overflow")

    if (
        protocol.enabled("taproot_support", block_index=block_index)
        and description is not None
        and not content_locked
    ):
        problems += helpers.check_content(mime_type, description, block_index=block_index)

    return (
        call_date,
        call_price,
        problems,
        fee,
        description,
        divisible,
        lock,
        reset,
        reissuance,
        reissued_asset_longname,
    )


def _compose_issuance_data(
    asset_format_length,
    curr_format,
    asset_id,
    quantity,
    divisible,
    lock,
    reset,
    encoded_description,
    callable_,
    call_date,
    call_price,
):
    data = b""
    if asset_format_length <= 19:  # callbacks parameters were removed
        data = struct.pack(
            curr_format,
            asset_id,
            quantity,
            1 if divisible else 0,
            1 if lock else 0,
            1 if reset else 0,
            encoded_description,
        )
    elif asset_format_length <= 26:
        data = struct.pack(
            curr_format,
            asset_id,
            quantity,
            1 if divisible else 0,
            1 if callable_ else 0,
            call_date or 0,
            call_price or 0.0,
            encoded_description,
        )
    elif asset_format_length <= 27:  # param reset was inserted
        data = struct.pack(
            curr_format,
            asset_id,
            quantity,
            1 if divisible else 0,
            1 if reset else 0,
            1 if callable_ else 0,
            call_date or 0,
            call_price or 0.0,
            encoded_description,
        )
    elif asset_format_length <= 28:  # param lock was inserted
        data = struct.pack(
            curr_format,
            asset_id,
            quantity,
            1 if divisible else 0,
            1 if lock else 0,
            1 if reset else 0,
            1 if callable_ else 0,
            call_date or 0,
            call_price or 0.0,
            encoded_description,
        )
    return data


def _compose_issuance_data_subasset(
    subasset_format_length,
    curr_format,
    asset_id,
    quantity,
    divisible,
    lock,
    reset,
    compacted_subasset_length,
    compacted_subasset_longname,
    encoded_description,
):
    data = b""
    if subasset_format_length <= 18:
        data += struct.pack(
            curr_format,
            asset_id,
            quantity,
            1 if divisible else 0,
            compacted_subasset_length,
            compacted_subasset_longname,
            encoded_description,
        )
    elif subasset_format_length <= 19:  # param reset was inserted
        data += struct.pack(
            curr_format,
            asset_id,
            quantity,
            1 if divisible else 0,
            1 if reset else 0,
            compacted_subasset_length,
            compacted_subasset_longname,
            encoded_description,
        )
    elif subasset_format_length <= 20:  # param lock was inserted
        data += struct.pack(
            curr_format,
            asset_id,
            quantity,
            1 if divisible else 0,
            1 if lock else 0,
            1 if reset else 0,
            compacted_subasset_length,
            compacted_subasset_longname,
            encoded_description,
        )
    return data


def compose(
    db,
    source: str,
    asset: str,
    quantity: int,
    transfer_destination: str = None,
    divisible: bool = None,
    lock: bool = None,
    reset: bool = None,
    description: str = None,
    mime_type: str = "",
    skip_validation: bool = False,
):
    # Callability is deprecated, so for re‐issuances set relevant parameters
    # to old values; for first issuances, make uncallable.
    issuances = ledger.issuances.get_issuances(
        db,
        asset=asset,
        status="valid",
        first=True,
        current_block_index=CurrentState().current_block_index(),
    )
    if issuances:
        last_issuance = issuances[-1]
        callable_ = last_issuance["callable"]
        call_date = last_issuance["call_date"]
        call_price = last_issuance["call_price"]
    else:
        callable_ = False
        call_date = 0
        call_price = 0.0

    # check subasset
    subasset_parent = None
    subasset_longname = None
    if protocol.enabled("subassets"):  # Protocol change.
        subasset_parent, subasset_longname = assetnames.parse_subasset_from_asset_name(
            asset, protocol.enabled("allow_subassets_on_numerics")
        )
        if subasset_longname is not None:
            # try to find an existing subasset
            assets = ledger.issuances.get_assets_by_longname(db, subasset_longname)
            if len(assets) > 0:
                # this is a reissuance
                asset = assets[0]["asset_name"]
            else:
                # this is a new issuance
                #   generate a random numeric asset id which will map to this subasset
                asset = assetnames.generate_random_asset(subasset_longname)

    asset_id = ledger.issuances.generate_asset_id(asset)
    asset_name = ledger.issuances.generate_asset_name(
        asset_id
    )  # This will remove leading zeros in the numeric assets

    (  # pylint: disable=unbalanced-tuple-unpacking
        call_date,
        call_price,
        problems,
        _fee,
        validated_description,
        divisible,
        lock,
        reset,
        reissuance,
        _reissued_asset_longname,
    ) = validate(
        db,
        source,
        asset_name,
        quantity,
        divisible,
        lock,
        reset,
        callable_,
        call_date,
        call_price,
        description,
        subasset_parent,
        subasset_longname,
        CurrentState().current_block_index(),
        mime_type,
    )
    if problems and not skip_validation:
        raise exceptions.ComposeError(problems)

    if subasset_longname is None or reissuance:
        # Type 20 standard issuance FORMAT_2 >QQ??If
        #   used for standard issuances and all reissuances
        if protocol.enabled("issuance_backwards_compatibility"):
            data = messagetype.pack(LR_ISSUANCE_ID)
        else:
            data = messagetype.pack(ID)

        if protocol.enabled("taproot_support"):
            data_array = [
                asset_id,
                quantity,
                divisible,
                lock,
                reset,
                mime_type,
            ]
            if description is not None:
                data_array.append(helpers.content_to_bytes(description, mime_type or "text/plain"))
            else:
                data_array.append(None)
            data += cbor2.dumps(data_array)

        else:
            asset_format = protocol.get_value_by_block_index("issuance_asset_serialization_format")
            asset_format_length = protocol.get_value_by_block_index(
                "issuance_asset_serialization_length"
            )

            if description is None and protocol.enabled("issuance_description_special_null"):
                # a special message is created to be catched by the parse function
                curr_format = (
                    asset_format + f"{len(DESCRIPTION_MARK_BYTE) + len(DESCRIPTION_NULL_ACTION)}s"
                )
                encoded_description = DESCRIPTION_MARK_BYTE + DESCRIPTION_NULL_ACTION.encode(
                    "utf-8"
                )
            else:
                if (len(validated_description) <= 42) and not protocol.enabled(
                    "pascal_string_removed"
                ):
                    curr_format = FORMAT_2 + f"{len(validated_description) + 1}p"
                else:
                    curr_format = asset_format + f"{len(validated_description)}s"

                encoded_description = validated_description.encode("utf-8")

            data += _compose_issuance_data(
                asset_format_length,
                curr_format,
                asset_id,
                quantity,
                divisible,
                lock,
                reset,
                encoded_description,
                callable_,
                call_date,
                call_price,
            )
    else:
        # Type 21 subasset issuance SUBASSET_FORMAT >QQ?B
        #   Used only for initial subasset issuance
        # compacts a subasset name to save space
        compacted_subasset_longname = assetnames.compact_subasset_longname(subasset_longname)
        compacted_subasset_length = len(compacted_subasset_longname)
        if protocol.enabled("issuance_backwards_compatibility"):
            data = messagetype.pack(LR_SUBASSET_ID)
        else:
            data = messagetype.pack(SUBASSET_ID)

        if protocol.enabled("taproot_support"):
            data_array = [
                asset_id,
                quantity,
                1 if divisible else 0,
                1 if lock else 0,
                1 if reset else 0,
                compacted_subasset_length,
                compacted_subasset_longname,
                mime_type,
            ]
            if validated_description is not None:
                data_array.append(
                    helpers.content_to_bytes(validated_description, mime_type or "text/plain")
                )
            else:
                data_array.append(None)
            data += cbor2.dumps(data_array)

        else:
            subasset_format = protocol.get_value_by_block_index(
                "issuance_subasset_serialization_format", CurrentState().current_block_index()
            )
            subasset_format_length = protocol.get_value_by_block_index(
                "issuance_subasset_serialization_length", CurrentState().current_block_index()
            )

            if description is None and protocol.enabled("issuance_description_special_null"):  # noqa: E711
                # a special message is created to be catched by the parse function
                curr_format = (
                    subasset_format
                    + f"{compacted_subasset_length}s"
                    + f"{len(DESCRIPTION_MARK_BYTE) + len(DESCRIPTION_NULL_ACTION)}s"
                )
                encoded_description = DESCRIPTION_MARK_BYTE + DESCRIPTION_NULL_ACTION.encode(
                    "utf-8"
                )
            else:
                curr_format = (
                    subasset_format
                    + f"{compacted_subasset_length}s"
                    + f"{len(validated_description)}s"
                )
                encoded_description = validated_description.encode("utf-8")

            data += _compose_issuance_data_subasset(
                subasset_format_length,
                curr_format,
                asset_id,
                quantity,
                divisible,
                lock,
                reset,
                compacted_subasset_length,
                compacted_subasset_longname,
                encoded_description,
            )

    if transfer_destination:
        destination_outputs = [(transfer_destination, None)]
    else:
        destination_outputs = []
    return (source, destination_outputs, data)


def unpack(db, message, message_type_id, block_index, return_dict=False):
    asset_format = protocol.get_value_by_block_index(
        "issuance_asset_serialization_format", block_index
    )
    asset_format_length = protocol.get_value_by_block_index(
        "issuance_asset_serialization_length", block_index
    )
    subasset_format = protocol.get_value_by_block_index(
        "issuance_subasset_serialization_format", block_index
    )
    subasset_format_length = protocol.get_value_by_block_index(
        "issuance_subasset_serialization_length", block_index
    )

    # Unpack message.
    try:
        subasset_longname = None
        asset_id = None
        quantity = None
        divisible = None
        lock = None
        reset = None
        callable_ = None
        call_date = None
        mime_type = "text/plain"

        unpacked = False

        if protocol.enabled("taproot_support", block_index=block_index):
            try:
                if message_type_id in [ID, LR_ISSUANCE_ID]:
                    (
                        asset_id,
                        quantity,
                        divisible,
                        lock,
                        reset,
                        mime_type,
                        description,
                    ) = cbor2.loads(message)
                elif message_type_id in [SUBASSET_ID, LR_SUBASSET_ID]:
                    (
                        asset_id,
                        quantity,
                        divisible,
                        lock,
                        reset,
                        compacted_subasset_length,
                        compacted_subasset_longname,
                        mime_type,
                        description,
                    ) = cbor2.loads(message)
                    subasset_longname = assetnames.expand_subasset_longname(
                        compacted_subasset_longname, block_index=block_index
                    )
                else:
                    raise exceptions.UnpackError("Invalid message type ID")

                mime_type = mime_type or "text/plain"
                if description is not None:
                    description = helpers.bytes_to_content(
                        description, mime_type, block_index=block_index
                    )
                callable_, call_date, call_price = False, 0, 0.0

                unpacked = True
            except Exception:  # pylint: disable=broad-exception-caught
                unpacked = False  # Fallback to legacy unpacking

            # CBOR canonical-form guard: distinct compacted byte strings can
            # expand to the same longname (leading zero pad, or the phantom '!'
            # digit when an intermediate integer is divisible by 68). Without
            # canonicalization an attacker mints subassets under a rendering
            # they didn't honestly compose. Run AFTER the inner try so the
            # raise is NOT swallowed by the broad-except fallback to legacy
            # parsing -- propagate to the outer (exceptions.UnpackError, ...)
            # handler at the function scope, which marks the record invalid.
            if (
                unpacked
                and message_type_id in [SUBASSET_ID, LR_SUBASSET_ID]
                and protocol.enabled("canonical_subasset_compact", block_index=block_index)
                and assetnames.compact_subasset_longname(subasset_longname)
                != compacted_subasset_longname
            ):
                raise exceptions.UnpackError("non-canonical compacted subasset longname")

        if not unpacked:
            if message_type_id in [LR_SUBASSET_ID, SUBASSET_ID]:
                if not protocol.enabled("subassets", block_index=block_index):
                    logger.warning("subassets are not enabled at block %s", block_index)
                    raise exceptions.UnpackError

                # parse a subasset original issuance message
                lock = None
                reset = None
                compacted_subasset_length = 0

                if subasset_format_length <= 18:
                    asset_id, quantity, divisible, compacted_subasset_length = struct.unpack(
                        subasset_format, message[0:subasset_format_length]
                    )
                elif subasset_format_length <= 19:  # param reset was inserted
                    asset_id, quantity, divisible, reset, compacted_subasset_length = struct.unpack(
                        subasset_format, message[0:subasset_format_length]
                    )
                elif subasset_format_length <= 20:  # param lock was inserted
                    asset_id, quantity, divisible, lock, reset, compacted_subasset_length = (
                        struct.unpack(subasset_format, message[0:subasset_format_length])
                    )

                description_length = (
                    len(message) - subasset_format_length - compacted_subasset_length
                )
                if description_length < 0:
                    logger.warning("invalid subasset length: %s", compacted_subasset_length)
                    raise exceptions.UnpackError
                messages_format = f">{compacted_subasset_length}s{description_length}s"
                compacted_subasset_longname, description = struct.unpack(
                    messages_format, message[subasset_format_length:]
                )

                try:
                    description = description.decode("utf-8")
                except UnicodeDecodeError:
                    description_data = description
                    description = ""
                    if description_data[0:1] == DESCRIPTION_MARK_BYTE:
                        try:
                            if description_data[1:].decode("utf-8") == DESCRIPTION_NULL_ACTION:
                                description = None
                        except UnicodeDecodeError:
                            description = ""
                subasset_longname = assetnames.expand_subasset_longname(
                    compacted_subasset_longname, block_index=block_index
                )
                callable_, call_date, call_price = False, 0, 0.0

            elif (
                protocol.enabled("issuance_format_update", block_index=block_index)
                and len(message) >= asset_format_length
            ):  # Protocol change.
                if (len(message) - asset_format_length <= 42) and not protocol.enabled(
                    "pascal_string_removed"
                ):
                    curr_format = asset_format + f"{len(message) - asset_format_length}p"
                else:
                    curr_format = asset_format + f"{len(message) - asset_format_length}s"

                lock = None
                reset = None
                if asset_format_length <= 19:  # callbacks parameters were removed
                    asset_id, quantity, divisible, lock, reset, description = struct.unpack(
                        curr_format, message
                    )
                    callable_, call_date, call_price = False, 0, 0.0
                elif asset_format_length <= 26:  # the reset param didn't even exist
                    asset_id, quantity, divisible, callable_, call_date, call_price, description = (
                        struct.unpack(curr_format, message)
                    )
                elif asset_format_length <= 27:  # param reset was inserted
                    (
                        asset_id,
                        quantity,
                        divisible,
                        reset,
                        callable_,
                        call_date,
                        call_price,
                        description,
                    ) = struct.unpack(curr_format, message)
                elif asset_format_length <= 28:  # param lock was inserted
                    (
                        asset_id,
                        quantity,
                        divisible,
                        lock,
                        reset,
                        callable_,
                        call_date,
                        call_price,
                        description,
                    ) = struct.unpack(curr_format, message)

                call_price = round(call_price, 6)
                try:
                    description = description.decode("utf-8")
                except UnicodeDecodeError:
                    description_data = description
                    description = ""
                    if description_data[0:1] == DESCRIPTION_MARK_BYTE:
                        try:
                            if description_data[1:].decode("utf-8") == DESCRIPTION_NULL_ACTION:
                                description = None
                        except UnicodeDecodeError:
                            description = ""
            else:
                if len(message) != LENGTH_1:
                    raise exceptions.UnpackError
                asset_id, quantity, divisible = struct.unpack(FORMAT_1, message)
                lock, reset, callable_, call_date, call_price, description = (
                    False,
                    False,
                    False,
                    0,
                    0.0,
                    "",
                )
        try:
            asset = ledger.issuances.generate_asset_name(asset_id)

            ##This is for backwards compatibility with assets names longer than 12 characters
            if asset.startswith("A"):
                named_asset = ledger.issuances.get_asset_name(db, asset_id)

                if named_asset != 0:
                    asset = named_asset

            if description is None:  # noqa: E711
                try:
                    description = ledger.issuances.get_asset_description(db, asset)
                except exceptions.AssetError:
                    description = ""

            status = "valid"
        except exceptions.AssetIDError:
            asset = None
            status = "invalid: bad asset name"
    except exceptions.UnpackError as e:
        logger.warning("unpack error: %s", e)
        (
            asset_id,
            asset,
            subasset_longname,
            quantity,
            divisible,
            lock,
            reset,
            callable_,
            call_date,
            call_price,
            description,
            mime_type,
        ) = (
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
        )
        status = "invalid: could not unpack"
    except (
        exceptions.AssetNameError,
        struct.error,
        TypeError,
        ValueError,
        OverflowError,
    ) as e:
        if not protocol.enabled("issuance_safe_unpack", block_index=block_index):
            raise
        logger.warning("unpack error: %s", e)
        (
            asset_id,
            asset,
            subasset_longname,
            quantity,
            divisible,
            lock,
            reset,
            callable_,
            call_date,
            call_price,
            description,
            mime_type,
        ) = (
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
        )
        status = "invalid: could not unpack"

    if return_dict:
        return {
            "asset_id": asset_id,
            "asset": asset,
            "subasset_longname": subasset_longname,
            "quantity": quantity,
            "divisible": bool(divisible),
            "lock": bool(lock),
            "reset": bool(reset),
            "callable": bool(callable_),
            "call_date": call_date,
            "call_price": call_price,
            "description": description,
            "mime_type": mime_type,
            "status": status,
        }
    return (
        asset_id,
        asset,
        subasset_longname,
        quantity,
        bool(divisible),
        bool(lock),
        bool(reset),
        bool(callable_),
        call_date,
        call_price,
        description,
        mime_type,
        status,
    )


def _kept_mime_type(db, asset, description, mime_type, block_index):
    """The MIME type of an issuance: the current one of the asset when the
    issuance does not change the description, whatever its message declares."""
    issuances = ledger.issuances.get_issuances(
        db, asset=asset, status="valid", first=True, current_block_index=block_index
    )
    if issuances and description == issuances[-1]["description"]:
        return issuances[-1]["mime_type"] or "text/plain"
    return mime_type


def _get_last_description(db, asset, default, block_index):
    issuances = ledger.issuances.get_issuances(
        db, asset=asset, status="valid", first=True, current_block_index=block_index
    )
    if len(issuances) > 0:
        return issuances[-1]["description"]  # Use last description

    return default


def parse(db, tx, message, message_type_id):
    (
        asset_id,
        asset,
        subasset_longname,
        quantity,
        divisible,
        lock,
        reset,
        callable_,
        call_date,
        call_price,
        description,
        mime_type,
        status,
    ) = unpack(db, message, message_type_id, tx["block_index"])
    # parse and validate the subasset from the message
    subasset_parent = None
    reissued_asset_longname = None
    if status == "valid" and subasset_longname is not None:  # Protocol change.
        try:
            # ensure the subasset_longname is valid
            assetnames.validate_subasset_longname(subasset_longname)
            subasset_parent, subasset_longname = assetnames.parse_subasset_from_asset_name(
                subasset_longname, protocol.enabled("allow_subassets_on_numerics")
            )
        except exceptions.AssetNameError:
            asset = None
            status = "invalid: bad subasset name"

    reissuance = None
    fee = 0
    if status == "valid":
        try:
            (  # pylint: disable=unbalanced-tuple-unpacking
                call_date,
                call_price,
                problems,
                fee,
                description,
                divisible,
                lock,
                reset,
                reissuance,
                reissued_asset_longname,
            ) = validate(
                db,
                tx["source"],
                asset,
                quantity,
                divisible,
                lock,
                reset,
                callable_,
                call_date,
                call_price,
                description,
                subasset_parent,
                subasset_longname,
                block_index=tx["block_index"],
                mime_type=mime_type,
            )

            if problems:
                status = "invalid: " + "; ".join(problems)
            if (
                not protocol.enabled("integer_overflow_fix", block_index=tx["block_index"])
                and "total quantity overflow" in problems
            ):
                quantity = 0
        except (TypeError, ValueError, OverflowError, AssertionError) as e:
            if not protocol.enabled("issuance_safe_validate", block_index=tx["block_index"]):
                raise
            # CBOR-encoded messages (from hand-rolled txs) can carry values of
            # unexpected types or arities that cause validate() or downstream
            # comparisons to raise. Mark the tx invalid rather than halting.
            logger.warning("issuance validate error on tx %s: %s", tx["tx_hash"], e)
            status = "invalid: validation error"
            problems = [str(e)]

    # Reset?
    if (status == "valid") and reset and protocol.enabled("cip03", tx["block_index"]):
        balances_result = ledger.balances.get_asset_balances(db, asset)

        if len(balances_result) <= 1:
            if len(balances_result) == 0:
                issuances_result = ledger.issuances.get_issuances(
                    db, asset=asset, last=True, current_block_index=tx["block_index"]
                )

                owner_balance = 0
                owner_address = issuances_result[0]["issuer"]
            else:
                owner_balance = balances_result[0]["quantity"]
                owner_address = balances_result[0]["address"]

            if owner_address == tx["source"]:
                if protocol.enabled("protocol_fixes_11_7_0", tx["block_index"]):
                    mime_type = _kept_mime_type(
                        db, asset, description, mime_type, tx["block_index"]
                    )
                if owner_balance > 0:
                    ledger.events.debit(
                        db,
                        tx["source"],
                        asset,
                        owner_balance,
                        tx["tx_index"],
                        "reset destroy",
                        tx["tx_hash"],
                    )

                    bindings = {
                        "tx_index": tx["tx_index"],
                        "tx_hash": tx["tx_hash"],
                        "block_index": tx["block_index"],
                        "source": tx["source"],
                        "asset": asset,
                        "quantity": owner_balance,
                        "tag": "reset",
                        "status": "valid",
                    }
                    ledger.events.insert_record(db, "destructions", bindings, "ASSET_DESTRUCTION")

                bindings = {
                    "tx_index": tx["tx_index"],
                    "tx_hash": tx["tx_hash"],
                    "block_index": tx["block_index"],
                    "asset": asset,
                    "quantity": quantity,
                    "divisible": divisible,
                    "source": tx["source"],
                    "issuer": tx["source"],
                    "transfer": False,
                    "callable": callable_,
                    "call_date": call_date,
                    "call_price": call_price,
                    "description": description,
                    "mime_type": mime_type,
                    "fee_paid": 0,
                    "locked": lock,
                    "status": status,
                    "reset": True,
                    "asset_longname": reissued_asset_longname,
                    "asset_events": "reset",
                }

                ledger.events.insert_record(db, "issuances", bindings, "RESET_ISSUANCE")

                logger.info("Reset issuance of %(asset)s [%(tx_hash)s] (%(status)s)", bindings)

                # Credit.
                if quantity:
                    ledger.events.credit(
                        db,
                        tx["source"],
                        asset,
                        quantity,
                        tx["tx_index"],
                        action="reset issuance",
                        event=tx["tx_hash"],
                    )

    else:
        asset_events = []

        if tx["destination"]:
            issuer = tx["destination"]
            transfer = True
            asset_events.append("transfer")
        else:
            issuer = tx["source"]
            transfer = False

        # Debit fee.
        if status == "valid":
            ledger.events.debit(
                db,
                tx["source"],
                config.XCP,
                fee,
                tx["tx_index"],
                action="issuance fee",
                event=tx["tx_hash"],
            )

        # Lock?
        if not isinstance(lock, bool):
            lock = False

        description_locked = False
        if status == "valid" and description:
            last_description = _get_last_description(db, asset, description, tx["block_index"])
            if description.lower() == "lock":
                lock = True
                description = last_description
            elif description.lower() == "lock_description" and protocol.enabled(
                "lockable_issuance_descriptions", tx["block_index"]
            ):
                description_locked = True
                description = last_description
                asset_events.append("lock_description")
            elif description != last_description:
                asset_events.append("change_description")

        if (
            status == "valid"
            and reissuance
            and protocol.enabled("protocol_fixes_11_7_0", tx["block_index"])
        ):
            # Before, a message without a description, or with LOCK or
            # LOCK_DESCRIPTION for one, kept the description and reset its
            # MIME type to text/plain.
            mime_type = _kept_mime_type(db, asset, description, mime_type, tx["block_index"])

        if status == "valid" and not reissuance:
            # Add to table of assets.
            bindings = {
                "asset_id": str(asset_id),
                "asset_name": str(asset),
                "block_index": tx["block_index"],
                "asset_longname": subasset_longname,
            }
            ledger.events.insert_record(db, "assets", bindings, "ASSET_CREATION")
            asset_events.append("creation")

        if status == "valid" and reissuance:
            # when reissuing, add the asset_longname to the issuances table for API lookups
            asset_longname = reissued_asset_longname
        else:
            asset_longname = subasset_longname

        if lock:
            asset_events.append("lock_quantity")

        if reissuance and quantity > 0:
            asset_events.append("reissuance")

        # Clamp numeric fields to SQLite's signed-64-bit INTEGER range so that
        # inserting an invalid-status record with attacker-supplied huge values
        # (e.g., from CBOR) does not raise OverflowError.
        def _clamp(v):
            if isinstance(v, int) and (v > config.MAX_INT or v < -(config.MAX_INT)):
                return None
            return v

        safe_quantity = _clamp(quantity)
        safe_call_date = _clamp(call_date)
        safe_call_price = _clamp(call_price) if isinstance(call_price, int) else call_price
        safe_fee = _clamp(fee)

        # Add parsed transaction to message-type–specific table.
        bindings = {
            "tx_index": tx["tx_index"],
            "tx_hash": tx["tx_hash"],
            "block_index": tx["block_index"],
            "asset": asset,
            "quantity": safe_quantity,
            "divisible": divisible,
            "source": tx["source"],
            "issuer": issuer,
            "transfer": transfer,
            "callable": callable_,
            "call_date": safe_call_date,
            "call_price": safe_call_price,
            "description": description,
            "mime_type": mime_type,
            "fee_paid": safe_fee,
            "locked": lock,
            "description_locked": description_locked,
            "reset": reset,
            "status": status,
            "asset_longname": asset_longname,
            "asset_events": " ".join(asset_events),
            "msg_index": ledger.other.get_issuance_msg_index(db, tx["tx_hash"]),
        }
        # ensure last issuance is locked when fair minting is active
        if "cannot issue during fair minting" in status:
            bindings["fair_minting"] = True
        if "integer overflow" not in status:
            # Final binding-safety clamp: a CBOR-encoded hand-rolled tx can put
            # a huge int (OverflowError) or a list/dict/Decimal (TypeError: bad
            # binding argument type) in any field, and validate() only *reports*
            # the value as a problem -- it leaves it in the invalid-record
            # bindings. `_clamp` above covers the numeric fields it knows about;
            # this covers the whole record.
            helpers.null_unbindable_values(bindings)
            # Intern the asset name so the compact ``issuances.asset`` FK resolves
            # even for INVALID issuances. Valid creations register the asset via
            # the ASSET_CREATION event above, and reissuances reuse the existing
            # row, but an invalid issuance (e.g. "insufficient funds") created no
            # ``assets`` row -- its FK would store NULL. Legacy kept the raw name,
            # so ``COUNT(DISTINCT asset)`` (get_issuances_count -> the sweep
            # antispam fee) must still count invalid-only assets; a NULL is
            # skipped by COUNT(DISTINCT) and forks the ledger (block 850500).
            # DB-only + idempotent (INSERT OR IGNORE): emits no journal/event, so
            # the consensus message stream is unchanged; longname stays NULL so
            # get_assets_by_longname keeps matching legacy.
            if asset is not None and asset_id is not None:
                ledger.events.ensure_asset(db, asset_id, asset, tx["block_index"], None)
            ledger.events.insert_record(db, "issuances", bindings, "ASSET_ISSUANCE")

        logger.info(
            "Issuance of %(quantity)s %(asset)s by %(source)s [%(tx_hash)s] (%(status)s)", bindings
        )

        # Credit.
        if status == "valid" and quantity:
            ledger.events.credit(
                db,
                tx["source"],
                asset,
                quantity,
                tx["tx_index"],
                action="issuance",
                event=tx["tx_hash"],
            )

    ledger.blocks.set_transaction_status(
        db,
        tx["tx_index"],
        status == "valid",
    )
