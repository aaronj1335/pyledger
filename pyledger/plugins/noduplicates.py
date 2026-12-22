import hashlib
from collections.abc import Sequence
from typing import Any, NamedTuple

from ..types import Directive, LedgerError, Meta, Options, Price

__plugins__ = ('validate_no_duplicates',)

_IGNORED_FIELD_NAMES: frozenset[str] = frozenset({'meta', 'diff_amount'})


class CompareError(NamedTuple):
    source: Meta
    message: str
    entry: Directive | None


def _stable_hash_namedtuple(
    obj: Any,
    ignore: frozenset[str],
) -> str:
    hashobj = hashlib.md5(usedforsecurity=False)
    for attr_name, attr_value in zip(obj._fields, obj, strict=True):
        if attr_name in ignore:
            continue
        if isinstance(attr_value, (list, set, frozenset)):
            subhashes: list[str] = []
            for element in attr_value:
                if hasattr(element, '_fields'):
                    subhashes.append(_stable_hash_namedtuple(element, ignore))
                else:
                    md5 = hashlib.md5(usedforsecurity=False)
                    md5.update(str(element).encode())
                    subhashes.append(md5.hexdigest())
            for subhash in sorted(subhashes):
                hashobj.update(subhash.encode())
        else:
            hashobj.update(str(attr_value).encode())
    return hashobj.hexdigest()


def validate_no_duplicates(
    entries: Sequence[Directive],
    _options_map: Options,
) -> tuple[list[Directive], list[LedgerError]]:
    entry_hash_dict: dict[str, Directive] = {}
    errors: list[LedgerError] = []
    for entry in entries:
        digest = _stable_hash_namedtuple(entry, _IGNORED_FIELD_NAMES)
        if digest in entry_hash_dict and not isinstance(entry, Price):
            other_entry = entry_hash_dict[digest]
            errors.append(
                CompareError(
                    entry.meta,
                    f'Duplicate entry: {entry} == {other_entry}',
                    entry,
                ),
            )
        entry_hash_dict[digest] = entry
    return list(entries), errors
