import textwrap

from beancount.scripts.format import align_beancount as bc_align_beancount

from ..formatter import align_beancount
from ..loader import load_string
from ..printer import format_entry, format_error


def test_printer_round_trip_all_directives() -> None:
    src = textwrap.dedent('''\
        2024-01-01 open Assets:Checking USD "STRICT"
        2024-01-01 open Expenses:Food USD
        2024-01-01 commodity USD
        2024-01-02 * "Cafe" "Coffee" #morning ^inv-1
          source: "import"
          Assets:Checking   -4.50 USD
          Expenses:Food      4.50 USD
        2024-01-03 balance Assets:Checking -4.50 USD
        2024-01-04 note Assets:Checking "Reviewed" #chk
        2024-01-05 event "location" "NYC"
        2024-01-06 query "q" "SELECT *"
        2024-01-07 price HOOL 150.25 USD
        2024-01-08 custom "note" "hello" TRUE 10 USD
        2024-12-31 close Expenses:Food
    ''')
    entries, errors, opts = load_string(src)
    assert not errors
    rendered = '\n'.join(format_entry(e, opts['dcontext']) for e in entries)
    entries2, errors2, _opts2 = load_string(rendered)
    assert not errors2
    assert len(entries2) == len(entries)
    for e1, e2 in zip(entries, entries2, strict=True):
        assert type(e1) is type(e2)
        assert e1.date == e2.date


def test_format_error_output() -> None:
    _entries, errors, _opts = load_string(
        '''\
        2024-01-01 open Assets:A
        2024-01-01 open Assets:B
        2024-01-02 * "bad"
          Assets:A 10 USD
          Assets:B -5 USD
        ''',
        dedent=True,
    )
    assert len(errors) == 1
    formatted = format_error(errors[0])
    assert 'Transaction does not balance' in formatted
    assert '2024-01-02 * "bad"' in formatted


def test_align_beancount_matches_upstream_exactly() -> None:
    sample = textwrap.dedent('''\
        2024-01-01 open Assets:Checking USD
        2024-01-01 open Expenses:Food USD

        2024-01-02 * "Grocery" "Weekly shop"
          Assets:Checking -123.45 USD
          Expenses:Food 123.45 USD

        2024-01-03 balance Assets:Checking -123.45 USD
        2024-01-04 price HOOL 150.25 USD
    ''')
    assert align_beancount(sample) == bc_align_beancount(sample)
    assert align_beancount(sample, prefix_width=40, num_width=12) == (
        bc_align_beancount(sample, prefix_width=40, num_width=12)
    )
    assert align_beancount(sample, currency_column=60) == (
        bc_align_beancount(sample, currency_column=60)
    )
