import datetime
import re
from collections.abc import Iterator
from decimal import Decimal
from typing import Any, NamedTuple

from .types import LedgerError, LexerError, new_metadata

KEYWORDS: dict[str, str] = {
    'txn': 'TXN',
    'balance': 'BALANCE',
    'open': 'OPEN',
    'close': 'CLOSE',
    'commodity': 'COMMODITY',
    'pad': 'PAD',
    'event': 'EVENT',
    'price': 'PRICE',
    'note': 'NOTE',
    'document': 'DOCUMENT',
    'query': 'QUERY',
    'custom': 'CUSTOM',
    'pushtag': 'PUSHTAG',
    'poptag': 'POPTAG',
    'pushmeta': 'PUSHMETA',
    'popmeta': 'POPMETA',
    'option': 'OPTION',
    'plugin': 'PLUGIN',
    'include': 'INCLUDE',
}

_BOOL_VALUES: dict[str, bool] = {
    'TRUE': True,
    'FALSE': False,
}

_IGNORED_LINE_STARTERS = frozenset('*:#;!&%?')

_ESCAPE_MAP: dict[str, str] = {
    'n': '\n',
    't': '\t',
    'r': '\r',
    'f': '\f',
    'b': '\b',
    '\\': '\\',
    '"': '"',
}

_ESCAPE_RE = re.compile(r'\\(.)')


def _unescape_string(raw: str) -> str:
    if '\\' not in raw:
        return raw
    return _ESCAPE_RE.sub(lambda m: _ESCAPE_MAP.get(m.group(1), m.group(1)), raw)


_LEXER_PATTERN = (
    r'[ \t]+'
    r'|;[^\n]*'
    r'|(?P<DATE>\d{4}[-/]\d{2}[-/]\d{2})(?![A-Za-z0-9_\-./:])'
    r'|(?P<KEY>[a-z][a-zA-Z0-9\-_]+):'
    r'|(?P<ACCOUNT>(?:[A-Z]|[^\x00-\x7f])(?:[A-Za-z0-9\-]|[^\x00-\x7f])*(?::(?:[A-Z0-9]|[^\x00-\x7f])(?:[A-Za-z0-9\-]|[^\x00-\x7f])*)+)'
    r'|(?P<TAG>#[A-Za-z0-9\-_/.]+)'
    r'|(?P<LINK>\^[A-Za-z0-9\-_/.]+)'
    r'|(?P<CURRENCY_SLASH>/[0-9\'._\-]*+[A-Z](?:[A-Z0-9\'._\-]*[A-Z0-9])?)(?![A-Za-z0-9\'._\-])'
    r'|(?P<WORD>[A-Za-z][A-Za-z0-9\'._\-]*)(?![A-Za-z0-9\'._\-:\x80-\U0010ffff])'
    r'|(?P<BAD_NUMBER>\d+(?:,\d{3})*\.\d*\.\S*)'
    r'|(?P<NUMBER>\d+(?:,\d+)*(?:\.\d*)?)(?![A-Za-z0-9_])'
    r'|(?P<STRING>"(?:\\.|[^"\\])*")'
    r'|(?P<UNTERM_STRING>"[^\n]*)'
    r'|(?P<ATAT>@@)'
    r'|(?P<AT>@)'
    r'|(?P<LCURLCURL>\{\{)'
    r'|(?P<RCURLCURL>\}\})'
    r'|(?P<LCURL>\{)'
    r'|(?P<RCURL>\})'
    r'|(?P<COMMA>,)'
    r'|(?P<TILDE>~)'
    r'|(?P<HASH>#)'
    r'|(?P<ASTERISK>\*)'
    r'|(?P<SLASH>/)'
    r'|(?P<COLON>:)'
    r'|(?P<PLUS>\+)'
    r'|(?P<MINUS>-)'
    r'|(?P<LPAREN>\()'
    r'|(?P<RPAREN>\))'
    r'|(?P<PIPE>\|)'
    r'|(?P<FLAG>[!&#?%])'
    r'|(?P<INVALID>\S+)'
)

_lexer_re: re.Pattern[str] | None = None

_CURRENCY_WORD_RE = re.compile(r"^[A-Z][A-Z0-9'._\-]*[A-Z0-9]$")


def _get_lexer_re() -> re.Pattern[str]:
    global _lexer_re
    if _lexer_re is None:
        _lexer_re = re.compile(_LEXER_PATTERN)
    return _lexer_re


class Token(NamedTuple):
    kind: str
    lineno: int
    text: str
    value: Any


def lex_string(
    text: str,
    filename: str = '<string>',
    errors: list[LedgerError] | None = None,
    long_string_maxlines: int = 64,
    start_lineno: int = 1,
) -> Iterator[Token]:
    if errors is None:
        errors = []

    token_match = _get_lexer_re().match
    date_cache: dict[str, datetime.date] = {}
    pos = 0
    length = len(text)
    lineno = start_lineno

    while pos < length:
        line_end = text.find('\n', pos)
        if line_end == -1:
            line_end = length
            has_newline = False
        else:
            has_newline = True

        if line_end > pos and text[line_end - 1] == '\r':
            content_end = line_end - 1
        else:
            content_end = line_end

        if pos == content_end:
            yield Token('EOL', lineno, '\n', None)
            pos = line_end + 1 if has_newline else length
            lineno += 1
            continue

        first_ch = text[pos]
        if first_ch in _IGNORED_LINE_STARTERS:
            yield Token('EOL', lineno, '\n', None)
            pos = line_end + 1 if has_newline else length
            lineno += 1
            continue

        if first_ch in {' ', '\t'}:
            ws_end = pos + 1
            while ws_end < content_end and text[ws_end] in {' ', '\t'}:
                ws_end += 1
            if ws_end == content_end:
                yield Token('EOL', lineno, '\n', None)
                pos = line_end + 1 if has_newline else length
                lineno += 1
                continue
            yield Token('INDENT', lineno, text[pos:ws_end], None)
            if text[ws_end] == ';':
                yield Token('EOL', lineno, '\n', None)
                pos = line_end + 1 if has_newline else length
                lineno += 1
                continue
            pos = ws_end

        while pos < content_end:
            match = token_match(text, pos, content_end)
            if match is None:
                bad_end = pos + 1
                while bad_end < content_end and text[bad_end] not in {' ', '\t'}:
                    bad_end += 1
                bad_text = text[pos:bad_end]
                errors.append(
                    LexerError(
                        new_metadata(filename, lineno),
                        f'Invalid token: {bad_text!r}',
                    ),
                )
                yield Token('error', lineno, bad_text, None)
                pos = bad_end
                continue

            kind = match.lastgroup
            if kind is None:
                pos = match.end()
                continue

            tok_text = match.group()
            pos = match.end()

            if kind == 'WORD':
                kw = KEYWORDS.get(tok_text)
                if kw is not None:
                    yield Token(kw, lineno, tok_text, None)
                elif tok_text in _BOOL_VALUES:
                    yield Token('BOOL', lineno, tok_text, _BOOL_VALUES[tok_text])
                elif tok_text == 'NULL':
                    yield Token('NONE', lineno, tok_text, None)
                elif len(tok_text) == 1 and 'A' <= tok_text <= 'Z':
                    if pos < length and text[pos] in {' ', '\t', '\r', '\n'}:
                        yield Token('CAPITAL', lineno, tok_text, tok_text)
                    else:
                        bad_end = pos
                        while bad_end < content_end and text[bad_end] not in {
                            ' ', '\t',
                        }:
                            bad_end += 1
                        bad_text = text[match.start():bad_end]
                        errors.append(
                            LexerError(
                                new_metadata(filename, lineno),
                                f'Invalid token: {bad_text!r}',
                            ),
                        )
                        yield Token('error', lineno, bad_text, None)
                        pos = bad_end
                elif _CURRENCY_WORD_RE.match(tok_text) is not None:
                    yield Token('CURRENCY', lineno, tok_text, tok_text)
                else:
                    errors.append(
                        LexerError(
                            new_metadata(filename, lineno),
                            f'Invalid token: {tok_text!r}',
                        ),
                    )
                    yield Token('error', lineno, tok_text, None)
            elif kind == 'DATE':
                cached = date_cache.get(tok_text)
                if cached is not None:
                    yield Token('DATE', lineno, tok_text, cached)
                else:
                    try:
                        parsed_date = datetime.date(
                            int(tok_text[0:4]),
                            int(tok_text[5:7]),
                            int(tok_text[8:10]),
                        )
                        date_cache[tok_text] = parsed_date
                        yield Token('DATE', lineno, tok_text, parsed_date)
                    except ValueError as exc:
                        errors.append(
                            LexerError(
                                new_metadata(filename, lineno),
                                f'ValueError: {exc}',
                            ),
                        )
                        yield Token('error', lineno, tok_text, None)
            elif kind == 'NUMBER':
                clean = tok_text.replace(',', '') if ',' in tok_text else tok_text
                yield Token('NUMBER', lineno, tok_text, Decimal(clean))
            elif kind == 'ACCOUNT':
                yield Token('ACCOUNT', lineno, tok_text, tok_text)
            elif kind == 'CURRENCY_SLASH':
                yield Token('CURRENCY', lineno, tok_text, tok_text)
            elif kind == 'KEY':
                key_name = match.group('KEY')
                yield Token('KEY', lineno, key_name, key_name)
                yield Token('COLON', lineno, ':', None)
            elif kind == 'TAG':
                yield Token('TAG', lineno, tok_text, tok_text[1:])
            elif kind == 'LINK':
                yield Token('LINK', lineno, tok_text, tok_text[1:])
            elif kind == 'STRING':
                yield Token(
                    'STRING', lineno, tok_text, _unescape_string(tok_text[1:-1]),
                )
            elif kind == 'UNTERM_STRING':
                start_lineno = lineno
                str_start = match.start() + 1
                scan = str_start
                closed = False
                while scan < length:
                    ch = text[scan]
                    if ch == '\\':
                        scan += 2
                        continue
                    if ch == '"':
                        closed = True
                        break
                    if ch == '\n':
                        lineno += 1
                    scan += 1
                if closed:
                    raw_body = text[str_start:scan]
                    full_text = text[match.start():scan + 1]
                    num_lines = lineno - start_lineno
                    if (
                        isinstance(long_string_maxlines, int)
                        and num_lines > long_string_maxlines
                    ):
                        errors.append(
                            LexerError(
                                new_metadata(filename, start_lineno),
                                f'String too long ({num_lines} lines)',
                            ),
                        )
                    yield Token(
                        'STRING', start_lineno, full_text, _unescape_string(raw_body),
                    )
                    pos = scan + 1
                    line_end = text.find('\n', pos)
                    if line_end == -1:
                        line_end = length
                        has_newline = False
                    else:
                        has_newline = True
                    content_end = (
                        line_end - 1
                        if line_end > pos and text[line_end - 1] == '\r'
                        else line_end
                    )
                else:
                    lineno = start_lineno
                    errors.append(
                        LexerError(
                            new_metadata(filename, start_lineno),
                            f'Invalid token: {tok_text!r}',
                        ),
                    )
                    yield Token('error', start_lineno, tok_text, None)
                    pos = content_end
            elif kind in {'BAD_NUMBER', 'INVALID'}:
                errors.append(
                    LexerError(
                        new_metadata(filename, lineno),
                        f'Invalid token: {tok_text!r}',
                    ),
                )
                yield Token('error', lineno, tok_text, None)
            else:
                yield Token(kind, lineno, tok_text, tok_text)

        if pos >= content_end:
            yield Token('EOL', lineno, '\n', None)
            pos = line_end + 1 if has_newline else length
            lineno += 1
