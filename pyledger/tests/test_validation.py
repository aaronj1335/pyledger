from ..loader import load_string
from ..ops.validation import HARDCORE_VALIDATIONS
from ..types import ValidationError


def _val_messages(src: str) -> list[str]:
    _entries, errors, _opts = load_string(
        src, dedent=True, extra_validations=HARDCORE_VALIDATIONS,
    )
    return [e.message for e in errors if isinstance(e, ValidationError)]


def test_validate_open_close_lifecycle_and_allow_after_close() -> None:
    msgs = _val_messages('''\
        2024-01-01 open Assets:A
        2024-01-02 open Assets:A
        2024-01-03 close Assets:A
        2024-01-04 close Assets:A
        2024-01-05 close Assets:NeverOpened
    ''')
    assert any('Duplicate open directive for Assets:A' in m for m in msgs)
    assert any('Duplicate close directive for Assets:A' in m for m in msgs)
    assert any('Unopened account Assets:NeverOpened is being closed' in m
               for m in msgs)

    after_close_ok = _val_messages('''\
        2024-01-01 open Assets:A
        2024-01-02 close Assets:A
        2024-01-03 note Assets:A "still ok after close"
        2024-01-03 balance Assets:A 0 USD
    ''')
    assert not after_close_ok

    after_close_txn = _val_messages('''\
        2024-01-01 open Assets:A
        2024-01-01 open Assets:B
        2024-01-02 close Assets:A
        2024-01-03 * "too late"
          Assets:A  10 USD
          Assets:B -10 USD
    ''')
    assert any("Invalid reference to inactive account 'Assets:A'" in m
               for m in after_close_txn)


def test_validate_unknown_account_and_currency_constraints() -> None:
    msgs = _val_messages('''\
        2024-01-01 open Assets:Cash USD
        2024-01-02 * "bad"
          Assets:Cash   10 EUR
          Assets:Ghost -10 EUR
    ''')
    assert any("Invalid currency EUR for account 'Assets:Cash'" in m for m in msgs)
    assert any("Invalid reference to unknown account 'Assets:Ghost'" in m
               for m in msgs)


def test_validate_duplicate_balances_and_commodities() -> None:
    ok_msgs = _val_messages('''\
        2024-01-01 open Assets:Cash
        2024-01-02 balance Assets:Cash 0 USD
        2024-01-02 balance Assets:Cash 0 USD
    ''')
    assert not ok_msgs

    bad_msgs = _val_messages('''\
        2024-01-01 open Assets:Cash
        2024-01-01 commodity USD
        2024-01-02 commodity USD
        2024-01-03 balance Assets:Cash 0 USD
        2024-01-03 balance Assets:Cash 1 USD
    ''')
    assert any('Duplicate balance assertion with different amounts' in m
               for m in bad_msgs)
    assert any('Duplicate commodity directives' in m for m in bad_msgs)


def test_validate_transaction_balance_check() -> None:
    msgs = _val_messages('''\
        2024-01-01 open Assets:A
        2024-01-01 open Assets:B
        2024-01-02 * "unbalanced"
          Assets:A   10.00 USD
          Assets:B   -9.00 USD
    ''')
    assert any('Transaction does not balance' in m for m in msgs)
