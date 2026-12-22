import datetime
from decimal import Decimal

from ..lexer import lex_string
from ..types import LedgerError, LexerError


def _toks(text: str) -> tuple[list[tuple[str, object]], list[LedgerError]]:
    errors: list[LedgerError] = []
    tokens = list(lex_string(text, errors=errors))
    return [(t.kind, t.value) for t in tokens], errors


def test_lex_dates_dash_and_slash() -> None:
    toks, errors = _toks('2024-01-15 2024/12/31\n')
    assert not errors
    assert toks == [
        ('DATE', datetime.date(2024, 1, 15)),
        ('DATE', datetime.date(2024, 12, 31)),
        ('EOL', None),
    ]


def test_lex_invalid_date_reports_error() -> None:
    _toks_out, errors = _toks('2024-02-30 * "bad"\n')
    assert len(errors) == 1
    assert isinstance(errors[0], LexerError)


def test_lex_numbers_and_commas() -> None:
    toks, errors = _toks('100 1,234.56 0.001 1,000,000\n')
    assert not errors
    assert toks == [
        ('NUMBER', Decimal(100)),
        ('NUMBER', Decimal('1234.56')),
        ('NUMBER', Decimal('0.001')),
        ('NUMBER', Decimal(1000000)),
        ('EOL', None),
    ]


def test_lex_currencies_and_capital() -> None:
    toks, errors = _toks('USD EUR.B /6A V BTC_2\n')
    assert not errors
    assert toks == [
        ('CURRENCY', 'USD'),
        ('CURRENCY', 'EUR.B'),
        ('CURRENCY', '/6A'),
        ('CAPITAL', 'V'),
        ('CURRENCY', 'BTC_2'),
        ('EOL', None),
    ]


def test_lex_unicode_accounts() -> None:
    toks, errors = _toks('Assets:Banque:Épargne Expenses:日本語:食費\n')
    assert not errors
    assert toks == [
        ('ACCOUNT', 'Assets:Banque:Épargne'),
        ('ACCOUNT', 'Expenses:日本語:食費'),
        ('EOL', None),
    ]


def test_lex_keys_require_two_chars() -> None:
    toks, errors = _toks('  ab: "ok"\n  k: "bad"\n')
    assert any(kind == 'KEY' and val == 'ab' for kind, val in toks)
    assert len(errors) == 1


def test_lex_strings_escapes_and_multiline() -> None:
    src = '2024-01-01 * "line1\\nline2\\"quote\\\\slash"\n'
    toks, errors = _toks(src)
    assert not errors
    assert ('STRING', 'line1\nline2"quote\\slash') in toks

    multi = '2024-01-01 * "first\nsecond"\n'
    toks_m, errors_m = _toks(multi)
    assert not errors_m
    assert ('STRING', 'first\nsecond') in toks_m


def test_lex_ignored_col0_lines() -> None:
    src = '* org heading\n# hash\n; comment\n! bang\n& amp\n% pct\n? q\n: colon\n'
    toks, errors = _toks(src)
    assert not errors
    assert all(kind == 'EOL' for kind, _ in toks)


def test_lex_indented_comment_vs_blank_line() -> None:
    src = '2024-01-01 * "txn"\n  ; comment\n  Assets:Cash 1 USD\n\n  Assets:Cash\n'
    toks, errors = _toks(src)
    assert not errors
    kinds = [k for k, _ in toks]
    assert kinds == [
        'DATE', 'ASTERISK', 'STRING', 'EOL',
        'INDENT', 'EOL',
        'INDENT', 'ACCOUNT', 'NUMBER', 'CURRENCY', 'EOL',
        'EOL',
        'INDENT', 'ACCOUNT', 'EOL',
    ]


def test_lex_tags_links_and_flags() -> None:
    toks, errors = _toks(' #trip-2024 ^inv.1 * ! P S T C U R M\n')
    assert not errors
    assert toks[1] == ('TAG', 'trip-2024')
    assert toks[2] == ('LINK', 'inv.1')
    assert toks[3] == ('ASTERISK', '*')
    assert toks[4] == ('FLAG', '!')
    assert toks[5] == ('CAPITAL', 'P')
