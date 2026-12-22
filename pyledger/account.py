import os
import re
import unicodedata
from collections.abc import Callable, Iterator
from typing import NamedTuple

Account = str

SEP = ':'
TYPE = '<AccountDummy>'

_ASCII_ROOT_RE = re.compile(r'^[A-Z][A-Za-z0-9\-]*$')
_ASCII_COMP_RE = re.compile(r'^[A-Z0-9][A-Za-z0-9\-]*$')
ACCOUNT_RE = r'(?:[A-Z][A-Za-z0-9\-]*)(?::[A-Z0-9][A-Za-z0-9\-]*)+'


class AccountTypes(NamedTuple):
    assets: str
    liabilities: str
    equity: str
    income: str
    expenses: str


DEFAULT_ACCOUNT_TYPES = AccountTypes(
    assets='Assets',
    liabilities='Liabilities',
    equity='Equity',
    income='Income',
    expenses='Expenses',
)


def _is_unicode_upper(ch: str) -> bool:
    return unicodedata.category(ch) == 'Lu'


def _is_unicode_letter_or_digit_or_dash(ch: str) -> bool:
    if ch == '-':
        return True
    cat = unicodedata.category(ch)
    return cat[0] == 'L' or cat == 'Nd'


def _is_unicode_comp_start(ch: str) -> bool:
    cat = unicodedata.category(ch)
    return cat in {'Lu', 'Nd'}


def is_valid_root(string: str) -> bool:
    if not isinstance(string, str) or not string:
        return False
    if string.isascii():
        return _ASCII_ROOT_RE.match(string) is not None
    if not _is_unicode_upper(string[0]):
        return False
    return all(_is_unicode_letter_or_digit_or_dash(ch) for ch in string[1:])


def is_valid_component(string: str) -> bool:
    if not string:
        return False
    if string.isascii():
        return _ASCII_COMP_RE.match(string) is not None
    if not _is_unicode_comp_start(string[0]):
        return False
    return all(_is_unicode_letter_or_digit_or_dash(ch) for ch in string[1:])


def is_valid_leaf(string: str) -> bool:
    if not isinstance(string, str) or not string:
        return False
    return all(is_valid_component(part) for part in string.split(SEP))


def is_valid(string: str) -> bool:
    if not isinstance(string, str) or SEP not in string:
        return False
    parts = string.split(SEP)
    return (
        len(parts) >= 2
        and is_valid_root(parts[0])
        and all(is_valid_component(part) for part in parts[1:])
    )


_ASCII_REST_RE = re.compile(
    r'[A-Z0-9][A-Za-z0-9\-]*(?::[A-Z0-9][A-Za-z0-9\-]*)*',
)


def is_valid_account_for_roots(
    string: str,
    valid_roots: frozenset[str],
) -> bool:
    sep_index = string.find(SEP)
    if sep_index <= 0:
        return False
    if string[:sep_index] not in valid_roots:
        return False
    rest = string[sep_index + 1:]
    if not rest:
        return False
    if rest.isascii():
        return _ASCII_REST_RE.fullmatch(rest) is not None
    return all(is_valid_component(part) for part in rest.split(SEP))


def join(*components: str) -> Account:
    return SEP.join(components)


def split(account_name: Account) -> list[str]:
    return account_name.split(SEP)


def parent(account_name: Account) -> Account | None:
    if not account_name:
        return None
    sep_index = account_name.rfind(SEP)
    if sep_index == -1:
        return ''
    return account_name[:sep_index]


def leaf(account_name: Account) -> str | None:
    if not account_name:
        return None
    sep_index = account_name.rfind(SEP)
    if sep_index == -1:
        return account_name
    return account_name[sep_index + 1:]


def root(num_components: int, account_name: Account) -> Account:
    return SEP.join(account_name.split(SEP)[:num_components])


def has_component(account_name: Account, component: str) -> bool:
    return component in account_name.split(SEP)


def parent_matcher(account_name: Account) -> Callable[[Account], bool]:
    prefix = f'{account_name}{SEP}'
    return lambda candidate: candidate == account_name or candidate.startswith(prefix)


def get_account_type(account_name: Account) -> str:
    sep_index = account_name.find(SEP)
    return account_name if sep_index == -1 else account_name[:sep_index]


def is_balance_sheet_account(
    account_name: Account,
    account_types: AccountTypes,
) -> bool:
    account_type = get_account_type(account_name)
    return account_type in {
        account_types.assets,
        account_types.liabilities,
        account_types.equity,
    }


def is_income_statement_account(
    account_name: Account,
    account_types: AccountTypes,
) -> bool:
    account_type = get_account_type(account_name)
    return account_type in {account_types.income, account_types.expenses}


def is_equity_account(
    account_name: Account,
    account_types: AccountTypes,
) -> bool:
    return get_account_type(account_name) == account_types.equity


def walk(root_directory: str) -> Iterator[tuple[str, Account, list[str], list[str]]]:
    for root_dir, dirs, files in os.walk(root_directory):
        dirs.sort()
        files.sort()
        relroot = root_dir[len(root_directory):].lstrip(os.sep)
        account_name = relroot.replace(os.sep, SEP)
        if is_valid(account_name):
            yield root_dir, account_name, dirs, files
