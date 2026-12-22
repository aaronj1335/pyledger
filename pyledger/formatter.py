import collections
import io
import re
from collections.abc import Iterable

from .account import ACCOUNT_RE
from .types import CURRENCY_RE

NUMBER_RE = r'[-+]?\s*[\d,]+(?:\.\d*)?'
PARENTHESIZED_BINARY_OP_RE = rf'\({NUMBER_RE}\s*[-+*/]\s*{NUMBER_RE}\)'

_ALIGN_LINE_RE = re.compile(
    rf'(^\d[^";]*?|\s+{ACCOUNT_RE})\s+'
    rf'({PARENTHESIZED_BINARY_OP_RE}|{NUMBER_RE})\s+'
    rf'((?:{CURRENCY_RE})\b.*)',
)
_POSTING_INDENT_RE = re.compile(rf'([ \t]+)({ACCOUNT_RE}.*)')
_WHITESPACE_RUN_RE = re.compile(r'[ \t\n]+')


def _compute_most_frequent[T](iterable: Iterable[T]) -> T | None:
    frequencies = collections.Counter(iterable)
    if not frequencies:
        return None
    counts = sorted((count, element) for element, count in frequencies.items())
    return counts[-1][1]


def _normalize_indent_whitespace(
    match_pairs: list[tuple[str, str | None, str | None]],
) -> list[tuple[str, str | None, str | None]]:
    match_posting = _POSTING_INDENT_RE.match
    width = _compute_most_frequent(
        len(match.group(1))
        for match in (match_posting(prefix) for prefix, _, _ in match_pairs)
        if match is not None
    )
    indent = ' ' * (width or 0)

    adjusted: list[tuple[str, str | None, str | None]] = []
    for prefix, number, rest in match_pairs:
        match = match_posting(prefix)
        if match is not None:
            adjusted.append((f'{indent}{match.group(2)}', number, rest))
        else:
            adjusted.append((prefix, number, rest))
    return adjusted


def align_beancount(
    contents: str,
    prefix_width: int | None = None,
    num_width: int | None = None,
    currency_column: int | None = None,
) -> str:
    match_pairs: list[tuple[str, str | None, str | None]] = []
    align_match = _ALIGN_LINE_RE.match
    for line in contents.splitlines():
        match = align_match(line)
        if match is not None:
            prefix, number, rest = match.groups()
            match_pairs.append((prefix, number, rest))
        else:
            match_pairs.append((line, None, None))

    norm_match_pairs = _normalize_indent_whitespace(match_pairs)

    if currency_column:
        output = io.StringIO()
        for prefix, number, rest in norm_match_pairs:
            if number is None:
                output.write(prefix)
            else:
                num_of_spaces = currency_column - len(prefix) - len(number) - 4
                spaces = ' ' * num_of_spaces
                output.write(f'{prefix}{spaces}  {number} {rest}')
            output.write('\n')
        return output.getvalue()

    filtered_pairs = [
        (prefix, number) for prefix, number, _ in match_pairs if number is not None
    ]
    if filtered_pairs:
        max_prefix_width = max(len(prefix) for prefix, _ in filtered_pairs)
        max_num_width = max(len(number) for _, number in filtered_pairs)
    else:
        max_prefix_width = 0
        max_num_width = 0

    if prefix_width:
        max_prefix_width = prefix_width
    if num_width:
        max_num_width = num_width

    line_format = f'{{:<{max_prefix_width}}}  {{:>{max_num_width}}} {{}}'

    output = io.StringIO()
    for prefix, number, rest in norm_match_pairs:
        if number is None:
            output.write(prefix)
        else:
            output.write(line_format.format(prefix.rstrip(), number, rest))
        output.write('\n')
    formatted_contents = output.getvalue()

    old_stripped = _WHITESPACE_RUN_RE.sub(' ', contents.rstrip())
    new_stripped = _WHITESPACE_RUN_RE.sub(' ', formatted_contents.rstrip())
    if old_stripped != new_stripped:
        raise AssertionError((old_stripped, new_stripped))

    return formatted_contents
