import datetime
import os
import re
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

from .. import loader
from ..lexer import KEYWORDS
from ..ops import validation
from ..types import (
    Balance,
    Close,
    Commodity,
    Document,
    LedgerError,
    Note,
    Open,
    Pad,
    Price,
    Transaction,
)
from .protocol import (
    CompletionItemKind,
    CompletionItemTag,
    DiagnosticSeverity,
    LspLocation,
    LspPosition,
    LspRange,
    PositionEncoding,
    lsp_col_to_str,
    normalize_path,
    path_to_uri,
    str_col_to_lsp,
)

SEMANTIC_TOKEN_TYPES: tuple[str, ...] = (
    'comment',
    'keyword',
    'number',
    'string',
    'type',
    'enumMember',
    'property',
    'operator',
    'macro',
    'namespace',
)
SEMANTIC_TOKEN_MODIFIERS: tuple[str, ...] = ()

_TOK_COMMENT = 0
_TOK_KEYWORD = 1
_TOK_NUMBER = 2
_TOK_STRING = 3
_TOK_TYPE = 4
_TOK_ENUM_MEMBER = 5
_TOK_PROPERTY = 6
_TOK_OPERATOR = 7
_TOK_MACRO = 8
_TOK_NAMESPACE = 9

_BOOL_OR_NULL = frozenset({'TRUE', 'FALSE', 'NULL'})
_IGNORED_COL0_COMMENT = frozenset(':#;!&%?')
_POSTING_FLAGS = frozenset('*!&#?%')

_TOP_LEVEL_DIRECTIVES: tuple[tuple[str, str], ...] = (
    ('option', 'ledger option'),
    ('include', 'include file'),
    ('plugin', 'enable plugin'),
    ('pushtag', 'push tag onto stack'),
    ('poptag', 'pop tag from stack'),
    ('pushmeta', 'push metadata onto stack'),
    ('popmeta', 'pop metadata from stack'),
)

_DATED_DIRECTIVES: tuple[tuple[str, str], ...] = (
    ('*', 'transaction'),
    ('balance', 'balance assertion'),
    ('!', 'incomplete transaction'),
    ('open', 'open account'),
    ('close', 'close account'),
    ('price', 'commodity price'),
    ('pad', 'pad account'),
    ('note', 'account note'),
    ('document', 'document directive'),
    ('commodity', 'declare commodity'),
    ('event', 'event directive'),
    ('query', 'named query'),
    ('custom', 'custom directive'),
    ('txn', 'transaction'),
)

_CURRENCY_WORD_RE = re.compile(r"^[A-Z][A-Z0-9'._\-]*[A-Z0-9]$")
_PUSHTAG_RE = re.compile(r'^pushtag[ \t]+#([A-Za-z0-9\-_/.]+)')
_INCLUDE_RE = re.compile(r'^include[ \t]+"([^"]+)"')
_DOCUMENT_PATH_RE = re.compile(
    r'^\d{4}[-/]\d{2}[-/]\d{2}[ \t]+document[ \t]+\S+[ \t]+"([^"]+)"',
)
_METADATA_LINE_RE = re.compile(r'^[ \t]+[a-z][a-zA-Z0-9\-_]+:(?:[ \t]|$)')
_DIRECTIVE_DATE_RE = re.compile(r'^(\d{4})[-/](\d{2})[-/](\d{2})[ \t]+\S')
_DATE_LINE_RE = re.compile(r'^(\d{4}[-/]\d{2}[-/]\d{2})[ \t]+(.*)$')
_TXN_HEADER_RE = re.compile(
    r'^\d{4}[-/]\d{2}[-/]\d{2}[ \t]+(?:txn|[*!&#?%A-Z])(?:[ \t]|$)',
)
_POSTING_FLAG_RE = re.compile(r'^[ \t]+(?:[*!&#?%][ \t]+)?')
_POSTING_ACCOUNT_RE = re.compile(
    r'^[ \t]+(?:[*!&#?%][ \t]+)?'
    r'((?:[A-Z]|[^\x00-\x7f])(?:[A-Za-z0-9\-]|[^\x00-\x7f])*'
    r'(?::(?:[A-Z0-9]|[^\x00-\x7f])(?:[A-Za-z0-9\-]|[^\x00-\x7f])*)+)'
    r'(?:[ \t]|$)',
)
_AMOUNT_CURRENCY_RE = re.compile(
    r'(?:(?:^|[ \t({@*/+])[-+]?\d[\d,]*(?:\.\d*)?|\))[ \t]+'
    r'([A-Z/][A-Z0-9\'._\-]*)?$',
)
_BALANCE_ACCOUNT_RE = re.compile(r'^balance[ \t]+(\S*)$')
_BALANCE_LINE_RE = re.compile(r'^balance[ \t]+(\S+)[ \t]+')
_PRICE_LINE_RE = re.compile(r'^price[ \t]+\S+[ \t]+')
_SINGLE_ACCOUNT_DIRECTIVE_RE = re.compile(
    r'^(?:open|close|note|document)[ \t]+(\S*)$',
)
_PAD_FIRST_RE = re.compile(r'^pad[ \t]+(\S*)$')
_PAD_SECOND_RE = re.compile(r'^pad[ \t]+\S+[ \t]+(\S*)$')
_OPEN_CURRENCY_RE = re.compile(
    r'^open[ \t]+\S+[ \t]+(?:[A-Z0-9\'._\-/]+,[ \t]*)*([A-Z/][A-Z0-9\'._\-]*)?$',
)
_PRICE_FIRST_RE = re.compile(r'^price[ \t]+([A-Z/][A-Z0-9\'._\-]*)?$')
_COMMODITY_FIRST_RE = re.compile(r'^commodity[ \t]+([A-Z/][A-Z0-9\'._\-]*)?$')
_TAG_PREFIX_RE = re.compile(r'(?:^|[ \t])#([A-Za-z0-9\-_/.]*)$')
_LINK_PREFIX_RE = re.compile(r'(?:^|[ \t])\^([A-Za-z0-9\-_/.]*)$')
_TAG_OR_LINK_LINE_RE = re.compile(
    r'^(?:\d{4}[-/]\d{2}[-/]\d{2}[ \t]+(?:txn|[*!&#?%])|pushtag|poptag)',
)

_SEMANTIC_LINE_RE = re.compile(
    r'(?P<COMMENT>;[^\n]*)'
    r'|(?P<DATE>\d{4}[-/]\d{2}[-/]\d{2})(?![A-Za-z0-9_\-./:])'
    r'|(?P<STRING>"(?:\\.|[^"\\])*")'
    r'|(?P<UNTERM_STRING>"(?:\\.|[^"\\])*)'
    r'|(?P<KEY>[a-z][a-zA-Z0-9\-_]+):'
    r'|(?P<ACCOUNT>(?:[A-Z]|[^\x00-\x7f])(?:[A-Za-z0-9\-]|[^\x00-\x7f])*(?::(?:[A-Z0-9]|[^\x00-\x7f])(?:[A-Za-z0-9\-]|[^\x00-\x7f])*)+)'
    r'|(?P<TAG>#[A-Za-z0-9\-_/.]+)'
    r'|(?P<LINK>\^[A-Za-z0-9\-_/.]+)'
    r'|(?P<CURRENCY_SLASH>/[0-9\'._\-]*+[A-Z](?:[A-Z0-9\'._\-]*[A-Z0-9])?)(?![A-Za-z0-9\'._\-])'
    r'|(?P<WORD>[A-Za-z][A-Za-z0-9\'._\-]*)(?![A-Za-z0-9\'._\-:\x80-\U0010ffff])'
    r'|(?P<NUMBER>\d+(?:,\d+)*(?:\.\d*)?)(?![A-Za-z0-9_])'
    r'|(?P<OP>@@|@|\{\{|\}\}|\{|\}|~|[+\-*!&#?%])',
)


class AccountInfo(NamedTuple):
    account: str
    open_date: datetime.date | None
    close_date: datetime.date | None
    currencies: tuple[str, ...]
    booking: str | None
    filename: str | None
    lineno: int


class CommodityInfo(NamedTuple):
    currency: str
    date: datetime.date | None
    filename: str | None
    lineno: int
    meta: tuple[tuple[str, str], ...]


class DefinitionTarget(NamedTuple):
    filename: str
    lineno: int
    token: str


class LedgerSnapshot(NamedTuple):
    root_file: str
    included_files: frozenset[str]
    accounts: dict[str, AccountInfo]
    commodities: dict[str, CommodityInfo]
    currencies: frozenset[str]
    tags: frozenset[str]
    links: frozenset[str]
    pushtags: dict[str, tuple[DefinitionTarget, ...]]
    diagnostics_by_file: dict[str, tuple[dict[str, Any], ...]]
    errors: tuple[LedgerError, ...]
    operating_currencies: tuple[str, ...] = ()
    name_assets: str = 'Assets'
    name_liabilities: str = 'Liabilities'
    name_equity: str = 'Equity'


def _is_synthetic_filename(filename: object) -> bool:
    return (
        not isinstance(filename, str)
        or not filename
        or (filename.startswith('<') and filename.endswith('>'))
    )


def _lookup_text(
    filename: str,
    file_overrides: Mapping[str, str] | None,
) -> str | None:
    if file_overrides is not None:
        text = file_overrides.get(filename)
        if text is not None:
            return text
        real = os.path.realpath(filename)
        if real != filename:
            text = file_overrides.get(real)
            if text is not None:
                return text
    try:
        return Path(filename).read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError):
        return None


def _get_lines(
    filename: str,
    file_overrides: Mapping[str, str] | None,
    cache: dict[str, list[str]],
) -> list[str]:
    cached = cache.get(filename)
    if cached is not None:
        return cached
    text = _lookup_text(filename, file_overrides)
    lines = text.splitlines() if text is not None else []
    cache[filename] = lines
    return lines


def _error_to_diagnostic(
    error: LedgerError,
    root_file: str,
    file_overrides: Mapping[str, str] | None,
    lines_cache: dict[str, list[str]],
    encoding: PositionEncoding,
) -> tuple[str, dict[str, Any]]:
    src = error.source or {}
    raw_file = src.get('filename')
    if _is_synthetic_filename(raw_file):
        target_file = root_file
        lineno = 0
    else:
        target_file = os.path.normpath(str(raw_file))
        raw_lineno = src.get('lineno', 0)
        lineno = raw_lineno if isinstance(raw_lineno, int) else 0

    lines = _get_lines(target_file, file_overrides, lines_cache)
    if lines:
        line_idx = max(0, min(lineno - 1, len(lines) - 1)) if lineno > 0 else 0
        line_text = lines[line_idx]
        trimmed = line_text.rstrip()
        if trimmed:
            first_non_ws = len(trimmed) - len(trimmed.lstrip())
            start_char = str_col_to_lsp(line_text, first_non_ws, encoding)
            end_char = str_col_to_lsp(line_text, len(trimmed), encoding)
        else:
            start_char = 0
            end_char = 0
    else:
        line_idx = max(0, lineno - 1) if lineno > 0 else 0
        start_char = 0
        end_char = 0

    diagnostic: dict[str, Any] = {
        'range': LspRange(
            LspPosition(line_idx, start_char),
            LspPosition(line_idx, end_char),
        ).to_dict(),
        'severity': int(DiagnosticSeverity.ERROR),
        'source': 'pyledger',
        'message': error.message,
    }
    return target_file, diagnostic


def analyze_ledger(
    root_file: str,
    file_overrides: Mapping[str, str] | None = None,
    encoding: PositionEncoding = 'utf-8',
) -> LedgerSnapshot:
    norm_root = normalize_path(root_file)
    entries, errors, options_map = loader.load_file(
        norm_root,
        extra_validations=validation.HARDCORE_VALIDATIONS,
        file_overrides=file_overrides,
    )

    included_files = frozenset(
        os.path.normpath(p) for p in options_map.get('include', ())
    ) | {norm_root}

    lines_cache: dict[str, list[str]] = {}
    grouped_diags: dict[str, list[dict[str, Any]]] = {
        path: [] for path in included_files
    }
    for error in errors:
        target_file, diag = _error_to_diagnostic(
            error, norm_root, file_overrides, lines_cache, encoding,
        )
        grouped_diags.setdefault(target_file, []).append(diag)

    open_entries: dict[str, Open] = {}
    close_dates: dict[str, datetime.date] = {}
    commodities: dict[str, CommodityInfo] = {}
    currencies: set[str] = set(options_map.get('operating_currency', ()))
    tags: set[str] = set()
    links: set[str] = set()
    seen_accounts: set[str] = set()

    for entry in entries:
        if isinstance(entry, Open):
            if entry.account not in open_entries:
                open_entries[entry.account] = entry
            if entry.currencies:
                currencies.update(entry.currencies)
            seen_accounts.add(entry.account)
        elif isinstance(entry, Close):
            close_dates[entry.account] = entry.date
            seen_accounts.add(entry.account)
        elif isinstance(entry, Commodity):
            currencies.add(entry.currency)
            if entry.currency not in commodities:
                raw_file = entry.meta.get('filename')
                fname = (
                    None
                    if _is_synthetic_filename(raw_file)
                    else os.path.normpath(str(raw_file))
                )
                lineno = int(entry.meta.get('lineno', 0)) if fname else 0
                extra_meta = tuple(
                    (k, str(v))
                    for k, v in entry.meta.items()
                    if k not in {'filename', 'lineno'}
                )
                commodities[entry.currency] = CommodityInfo(
                    currency=entry.currency,
                    date=entry.date,
                    filename=fname,
                    lineno=lineno,
                    meta=extra_meta,
                )
        elif isinstance(entry, Transaction):
            tags.update(entry.tags)
            links.update(entry.links)
            for posting in entry.postings:
                seen_accounts.add(posting.account)
                if posting.units is not None:
                    currencies.add(posting.units.currency)
                if posting.cost is not None:
                    currencies.add(posting.cost.currency)
                if posting.price is not None:
                    currencies.add(posting.price.currency)
        elif isinstance(entry, Balance):
            seen_accounts.add(entry.account)
            currencies.add(entry.amount.currency)
        elif isinstance(entry, Price):
            currencies.add(entry.currency)
            currencies.add(entry.amount.currency)
        elif isinstance(entry, Pad):
            seen_accounts.add(entry.account)
            seen_accounts.add(entry.source_account)
        elif isinstance(entry, (Note, Document)):
            seen_accounts.add(entry.account)
            if entry.tags:
                tags.update(entry.tags)
            if entry.links:
                links.update(entry.links)

    accounts: dict[str, AccountInfo] = {}
    if open_entries:
        for acct, open_entry in open_entries.items():
            raw_file = open_entry.meta.get('filename')
            fname = (
                None
                if _is_synthetic_filename(raw_file)
                else os.path.normpath(str(raw_file))
            )
            lineno = int(open_entry.meta.get('lineno', 0)) if fname else 0
            accounts[acct] = AccountInfo(
                account=acct,
                open_date=open_entry.date,
                close_date=close_dates.get(acct),
                currencies=tuple(open_entry.currencies or ()),
                booking=(
                    open_entry.booking.value
                    if open_entry.booking is not None
                    else None
                ),
                filename=fname,
                lineno=lineno,
            )
    else:
        for acct in sorted(seen_accounts):
            accounts[acct] = AccountInfo(
                account=acct,
                open_date=None,
                close_date=close_dates.get(acct),
                currencies=(),
                booking=None,
                filename=None,
                lineno=0,
            )

    pushtags_lists: dict[str, list[DefinitionTarget]] = {}
    for path in sorted(included_files):
        for idx, line in enumerate(_get_lines(path, file_overrides, lines_cache)):
            match = _PUSHTAG_RE.match(line)
            if match is not None:
                tag_name = match.group(1)
                tags.add(tag_name)
                pushtags_lists.setdefault(tag_name, []).append(
                    DefinitionTarget(path, idx + 1, f'#{tag_name}'),
                )

    return LedgerSnapshot(
        root_file=norm_root,
        included_files=included_files,
        accounts=accounts,
        commodities=commodities,
        currencies=frozenset(currencies),
        tags=frozenset(tags),
        links=frozenset(links),
        pushtags={k: tuple(v) for k, v in pushtags_lists.items()},
        diagnostics_by_file={k: tuple(v) for k, v in grouped_diags.items()},
        errors=tuple(errors),
        operating_currencies=tuple(
            str(c) for c in options_map.get('operating_currency', ())
        ),
        name_assets=str(options_map.get('name_assets', 'Assets')),
        name_liabilities=str(options_map.get('name_liabilities', 'Liabilities')),
        name_equity=str(options_map.get('name_equity', 'Equity')),
    )


def _in_comment_or_string(prefix_line: str) -> bool:
    in_string = False
    escaped = False
    for ch in prefix_line:
        if escaped:
            escaped = False
            continue
        if in_string:
            if ch == '\\':
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch == ';':
            return True
    return in_string


def _in_comment(prefix_line: str) -> bool:
    in_string = False
    escaped = False
    for ch in prefix_line:
        if escaped:
            escaped = False
            continue
        if in_string:
            if ch == '\\':
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch == ';':
            return True
    return False


def _is_account_char(ch: str) -> bool:
    return (
        ch.isalnum()
        or ch in {':', '-'}
        or (ord(ch) >= 0x80 and not ch.isspace())
    )


def _is_currency_char(ch: str) -> bool:
    return ch.isalnum() or ch in {"'", '.', '_', '-', '/'}


def _is_tag_char(ch: str) -> bool:
    return ch.isalnum() or ch in {'-', '_', '/', '.'}


def _match_rank(prefix: str, candidate: str) -> int | None:
    if not prefix:
        return 0
    if candidate.startswith(prefix):
        return 0
    p_low = prefix.lower()
    c_low = candidate.lower()
    if c_low.startswith(p_low):
        return 1
    if any(seg.startswith(p_low) for seg in c_low.split(':')):
        return 2
    if p_low in c_low:
        return 3
    pos = 0
    for ch in p_low:
        found = c_low.find(ch, pos)
        if found == -1:
            return None
        pos = found + 1
    return 4


def _account_detail(info: AccountInfo) -> str:
    parts: list[str] = []
    if info.currencies:
        parts.append(', '.join(info.currencies))
    if info.close_date is not None:
        parts.append(f'closed {info.close_date.isoformat()}')
    elif info.open_date is not None and not parts:
        parts.append(f'open {info.open_date.isoformat()}')
    return ' | '.join(parts)


def _split_lines(text: str) -> list[str]:
    if not text:
        return ['']
    lines = text.splitlines()
    if text.endswith(('\n', '\r')):
        lines.append('')
    return lines


def _is_start_token_char(ch: str) -> bool:
    return ch.isalnum() or ch in {'-', '/'}


def _is_directive_token_char(ch: str) -> bool:
    return ch.isalnum() or ch in _POSTING_FLAGS


def _unique_ordered(values: Sequence[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    result: list[str] = []
    for val in values:
        if val not in seen:
            seen.add(val)
            result.append(val)
    return tuple(result)


def _parse_directive_date(line: str) -> datetime.date | None:
    match = _DIRECTIVE_DATE_RE.match(line)
    if match is None:
        return None
    try:
        return datetime.date(
            int(match.group(1)),
            int(match.group(2)),
            int(match.group(3)),
        )
    except ValueError:
        return None


def _next_directive_date(
    lines: Sequence[str],
    line_idx: int,
) -> datetime.date | None:
    for line in lines[line_idx + 1:]:
        parsed = _parse_directive_date(line)
        if parsed is not None:
            return parsed
    return None


def _prev_directive_date(
    lines: Sequence[str],
    line_idx: int,
) -> datetime.date | None:
    for idx in range(line_idx - 1, -1, -1):
        parsed = _parse_directive_date(lines[idx])
        if parsed is not None:
            return parsed
    return None


def _date_candidates(
    lines: Sequence[str],
    line_idx: int,
    today: datetime.date | None,
) -> tuple[tuple[str, str], ...]:
    one_day = datetime.timedelta(days=1)
    current_today = today if today is not None else datetime.date.today()
    raw: list[tuple[str, str]] = []

    next_date = _next_directive_date(lines, line_idx)
    if next_date is not None:
        if next_date < datetime.date.max:
            raw.append(((next_date + one_day).isoformat(), 'day after next directive'))
        if next_date > datetime.date.min:
            raw.append(((next_date - one_day).isoformat(), 'day before next directive'))
        raw.extend((
            (next_date.isoformat(), 'same date as next directive'),
            (current_today.isoformat(), 'today'),
        ))
    else:
        raw.append((current_today.isoformat(), 'today'))
        prev_date = _prev_directive_date(lines, line_idx)
        if prev_date is not None:
            if prev_date < datetime.date.max:
                after_prev = (prev_date + one_day).isoformat()
                raw.append((after_prev, 'day after previous directive'))
            raw.append((prev_date.isoformat(), 'same date as previous directive'))
            if prev_date > datetime.date.min:
                before_prev = (prev_date - one_day).isoformat()
                raw.append((before_prev, 'day before previous directive'))

    seen: set[str] = set()
    result: list[tuple[str, str]] = []
    for date_str, detail in raw:
        if date_str not in seen:
            seen.add(date_str)
            result.append((date_str, detail))
    return tuple(result)


def _first_txn_postings_below(
    lines: Sequence[str],
    line_idx: int,
) -> tuple[str, ...]:
    n = len(lines)
    for idx in range(line_idx + 1, n):
        if _TXN_HEADER_RE.match(lines[idx]) is None:
            continue
        found: list[str] = []
        seen: set[str] = set()
        for body_idx in range(idx + 1, n):
            body_line = lines[body_idx]
            if not body_line or body_line[0] not in {' ', '\t'}:
                break
            if _METADATA_LINE_RE.match(body_line) is not None:
                continue
            posting_match = _POSTING_ACCOUNT_RE.match(body_line)
            if posting_match is not None:
                acct = posting_match.group(1)
                if acct not in seen:
                    seen.add(acct)
                    found.append(acct)
        return tuple(found)
    return ()


def _balance_account_priority_fn(
    lines: Sequence[str],
    line_idx: int,
    snapshot: LedgerSnapshot,
) -> Callable[[str], tuple[int, int]]:
    assets_prefix = f'{snapshot.name_assets}:'
    liabilities_prefix = f'{snapshot.name_liabilities}:'
    postings = _first_txn_postings_below(lines, line_idx)
    txn_assets = {
        acct: idx
        for idx, acct in enumerate(
            a for a in postings if a.startswith(assets_prefix)
        )
    }
    txn_liabilities = {
        acct: idx
        for idx, acct in enumerate(
            a for a in postings if a.startswith(liabilities_prefix)
        )
    }

    def priority(acct: str) -> tuple[int, int]:
        if acct in txn_assets:
            return (0, txn_assets[acct])
        if acct in txn_liabilities:
            return (1, txn_liabilities[acct])
        if acct.startswith(assets_prefix):
            return (2, 0)
        if acct.startswith(liabilities_prefix):
            return (3, 0)
        return (4, 0)

    return priority


def _pad_target_priority_fn(
    snapshot: LedgerSnapshot,
) -> Callable[[str], tuple[int, int]]:
    assets_prefix = f'{snapshot.name_assets}:'
    liabilities_prefix = f'{snapshot.name_liabilities}:'

    def priority(acct: str) -> tuple[int, int]:
        if acct.startswith(assets_prefix):
            return (0, 0)
        if acct.startswith(liabilities_prefix):
            return (1, 0)
        return (2, 0)

    return priority


def _pad_source_priority_fn(
    snapshot: LedgerSnapshot,
) -> Callable[[str], tuple[int, int]]:
    equity_prefix = f'{snapshot.name_equity}:'

    def priority(acct: str) -> tuple[int, int]:
        return (0, 0) if acct.startswith(equity_prefix) else (1, 0)

    return priority


def _posting_preferred_currencies(
    rest: str,
    accounts: Mapping[str, AccountInfo],
    snapshot: LedgerSnapshot,
) -> tuple[str, ...]:
    if '{' in rest or '@' in rest:
        return snapshot.operating_currencies
    parts = rest.split(None, 1)
    if not parts:
        return snapshot.operating_currencies
    info = accounts.get(parts[0])
    acct_currencies = info.currencies if info is not None else ()
    return _unique_ordered((*acct_currencies, *snapshot.operating_currencies))


def _complete_accounts(
    prefix: str,
    line_text: str,
    line_idx: int,
    replace_start: int,
    replace_end: int,
    accounts: Mapping[str, AccountInfo],
    encoding: PositionEncoding,
    priority_fn: Callable[[str], tuple[int, int]] | None = None,
) -> list[dict[str, Any]]:
    edit_range = LspRange(
        LspPosition(line_idx, str_col_to_lsp(line_text, replace_start, encoding)),
        LspPosition(line_idx, str_col_to_lsp(line_text, replace_end, encoding)),
    ).to_dict()

    ranked: list[tuple[int, int, int, int, str, AccountInfo]] = []
    for acct, info in accounts.items():
        rank = _match_rank(prefix, acct)
        if rank is None:
            continue
        is_closed = 1 if info.close_date is not None else 0
        prio_tier, prio_idx = (
            priority_fn(acct) if priority_fn is not None else (0, 0)
        )
        ranked.append((is_closed, rank, prio_tier, prio_idx, acct, info))

    ranked.sort(key=lambda row: (row[0], row[1], row[2], row[3], row[4]))

    items: list[dict[str, Any]] = []
    for is_closed, rank, prio_tier, prio_idx, acct, info in ranked:
        item: dict[str, Any] = {
            'label': acct,
            'kind': int(CompletionItemKind.CLASS),
            'sortText': f'{is_closed}_{rank}_{prio_tier}_{prio_idx:04d}_{acct}',
            'filterText': acct,
            'textEdit': {'range': edit_range, 'newText': acct},
        }
        detail = _account_detail(info)
        if detail:
            item['detail'] = detail
        if is_closed:
            item['tags'] = [int(CompletionItemTag.DEPRECATED)]
        items.append(item)
    return items


def _complete_simple(
    prefix: str,
    candidates: frozenset[str],
    line_text: str,
    line_idx: int,
    replace_start: int,
    replace_end: int,
    kind: CompletionItemKind,
    encoding: PositionEncoding,
    text_prefix: str = '',
    preferred: Sequence[str] = (),
) -> list[dict[str, Any]]:
    edit_range = LspRange(
        LspPosition(line_idx, str_col_to_lsp(line_text, replace_start, encoding)),
        LspPosition(line_idx, str_col_to_lsp(line_text, replace_end, encoding)),
    ).to_dict()

    pref_index = {cand: idx for idx, cand in enumerate(preferred)}
    ranked: list[tuple[int, int, int, str]] = []
    for cand in candidates:
        rank = _match_rank(prefix, cand)
        if rank is not None:
            tier = 0 if cand in pref_index else 1
            ranked.append((rank, tier, pref_index.get(cand, 0), cand))
    ranked.sort()

    items: list[dict[str, Any]] = []
    for rank, tier, sub_idx, cand in ranked:
        full_text = f'{text_prefix}{cand}'
        items.append({
            'label': full_text,
            'kind': int(kind),
            'sortText': f'{rank}_{tier}_{sub_idx:04d}_{cand}',
            'filterText': full_text,
            'textEdit': {'range': edit_range, 'newText': full_text},
        })
    return items


def _complete_ordered_entries(
    prefix: str,
    entries: Sequence[tuple[int, str, str, CompletionItemKind]],
    line_text: str,
    line_idx: int,
    replace_start: int,
    replace_end: int,
    encoding: PositionEncoding,
) -> list[dict[str, Any]]:
    edit_range = LspRange(
        LspPosition(line_idx, str_col_to_lsp(line_text, replace_start, encoding)),
        LspPosition(line_idx, str_col_to_lsp(line_text, replace_end, encoding)),
    ).to_dict()

    ranked: list[tuple[int, int, int, str, str, CompletionItemKind]] = []
    for idx, (group, label, detail, kind) in enumerate(entries):
        rank = _match_rank(prefix, label)
        if rank is not None:
            ranked.append((rank, group, idx, label, detail, kind))
    ranked.sort(key=lambda row: (row[0], row[1], row[2], row[3]))

    items: list[dict[str, Any]] = []
    for rank, group, idx, label, detail, kind in ranked:
        item: dict[str, Any] = {
            'label': label,
            'kind': int(kind),
            'sortText': f'{rank}_{group}_{idx:02d}_{label}',
            'filterText': label,
            'textEdit': {'range': edit_range, 'newText': label},
        }
        if detail:
            item['detail'] = detail
        items.append(item)
    return items


def _scan_end(line: str, col: int, predicate: Any) -> int:
    end = col
    length = len(line)
    while end < length and predicate(line[end]):
        end += 1
    return end


def complete_at(
    text: str,
    position: LspPosition,
    snapshot: LedgerSnapshot,
    encoding: PositionEncoding = 'utf-8',
    fallback_accounts: Mapping[str, AccountInfo] | None = None,
    today: datetime.date | None = None,
) -> list[dict[str, Any]]:
    lines = _split_lines(text)
    if position.line < 0 or position.line >= len(lines):
        return []
    line_text = lines[position.line]
    if line_text.startswith('*') or line_text[:1] in _IGNORED_COL0_COMMENT:
        return []

    col = lsp_col_to_str(line_text, position.character, encoding)
    prefix_line = line_text[:col]
    if _in_comment_or_string(prefix_line):
        return []

    accounts = snapshot.accounts or (fallback_accounts or {})

    if line_text[:1] in {' ', '\t'}:
        if _METADATA_LINE_RE.match(prefix_line) is not None:
            return []
        flag_match = _POSTING_FLAG_RE.match(prefix_line)
        body_start = flag_match.end() if flag_match is not None else 0
        rest = prefix_line[body_start:]
        if ' ' not in rest and '\t' not in rest:
            replace_end = _scan_end(line_text, col, _is_account_char)
            return _complete_accounts(
                rest, line_text, position.line, body_start, replace_end,
                accounts, encoding,
            )
        curr_match = _AMOUNT_CURRENCY_RE.search(prefix_line)
        if curr_match is not None:
            curr_prefix = curr_match.group(1) or ''
            curr_start = col - len(curr_prefix)
            curr_end = _scan_end(line_text, col, _is_currency_char)
            preferred = _posting_preferred_currencies(rest, accounts, snapshot)
            return _complete_simple(
                curr_prefix,
                snapshot.currencies | frozenset(preferred),
                line_text,
                position.line,
                curr_start,
                curr_end,
                CompletionItemKind.UNIT,
                encoding,
                preferred=preferred,
            )
        return []

    if ' ' not in prefix_line and '\t' not in prefix_line:
        replace_end = _scan_end(line_text, col, _is_start_token_char)
        start_entries = [
            *(
                (0, date_str, detail, CompletionItemKind.VALUE)
                for date_str, detail in _date_candidates(lines, position.line, today)
            ),
            *(
                (1, kw, detail, CompletionItemKind.KEYWORD)
                for kw, detail in _TOP_LEVEL_DIRECTIVES
            ),
        ]
        return _complete_ordered_entries(
            prefix_line,
            start_entries,
            line_text,
            position.line,
            0,
            replace_end,
            encoding,
        )

    if _TAG_OR_LINK_LINE_RE.match(prefix_line) is not None:
        tag_match = _TAG_PREFIX_RE.search(prefix_line)
        if tag_match is not None:
            tag_prefix = tag_match.group(1)
            tag_start = col - len(tag_prefix) - 1
            tag_end = _scan_end(line_text, col, _is_tag_char)
            return _complete_simple(
                tag_prefix,
                snapshot.tags,
                line_text,
                position.line,
                tag_start,
                tag_end,
                CompletionItemKind.ENUM_MEMBER,
                encoding,
                text_prefix='#',
            )
        link_match = _LINK_PREFIX_RE.search(prefix_line)
        if link_match is not None:
            link_prefix = link_match.group(1)
            link_start = col - len(link_prefix) - 1
            link_end = _scan_end(line_text, col, _is_tag_char)
            return _complete_simple(
                link_prefix,
                snapshot.links,
                line_text,
                position.line,
                link_start,
                link_end,
                CompletionItemKind.REFERENCE,
                encoding,
                text_prefix='^',
            )

    date_match = _DATE_LINE_RE.match(prefix_line)
    if date_match is None:
        return []
    after_date = date_match.group(2)

    if ' ' not in after_date and '\t' not in after_date:
        replace_start = col - len(after_date)
        replace_end = _scan_end(line_text, col, _is_directive_token_char)
        directive_entries = [
            (0, kw, detail, CompletionItemKind.KEYWORD)
            for kw, detail in _DATED_DIRECTIVES
        ]
        return _complete_ordered_entries(
            after_date,
            directive_entries,
            line_text,
            position.line,
            replace_start,
            replace_end,
            encoding,
        )

    bal_acct_match = _BALANCE_ACCOUNT_RE.match(after_date)
    if bal_acct_match is not None:
        acct_prefix = bal_acct_match.group(1)
        acct_start = col - len(acct_prefix)
        acct_end = _scan_end(line_text, col, _is_account_char)
        return _complete_accounts(
            acct_prefix,
            line_text,
            position.line,
            acct_start,
            acct_end,
            accounts,
            encoding,
            priority_fn=_balance_account_priority_fn(lines, position.line, snapshot),
        )

    for acct_re, prio_fn in (
        (_SINGLE_ACCOUNT_DIRECTIVE_RE, None),
        (_PAD_FIRST_RE, _pad_target_priority_fn(snapshot)),
        (_PAD_SECOND_RE, _pad_source_priority_fn(snapshot)),
    ):
        acct_match = acct_re.match(after_date)
        if acct_match is not None:
            acct_prefix = acct_match.group(1)
            acct_start = col - len(acct_prefix)
            acct_end = _scan_end(line_text, col, _is_account_char)
            return _complete_accounts(
                acct_prefix,
                line_text,
                position.line,
                acct_start,
                acct_end,
                accounts,
                encoding,
                priority_fn=prio_fn,
            )

    for curr_re, preferred_currencies in (
        (_OPEN_CURRENCY_RE, snapshot.operating_currencies),
        (_PRICE_FIRST_RE, ()),
        (_COMMODITY_FIRST_RE, ()),
    ):
        curr_match = curr_re.search(after_date)
        if curr_match is not None:
            curr_prefix = curr_match.group(1) or ''
            curr_start = col - len(curr_prefix)
            curr_end = _scan_end(line_text, col, _is_currency_char)
            return _complete_simple(
                curr_prefix,
                snapshot.currencies | frozenset(preferred_currencies),
                line_text,
                position.line,
                curr_start,
                curr_end,
                CompletionItemKind.UNIT,
                encoding,
                preferred=preferred_currencies,
            )

    bal_line_match = _BALANCE_LINE_RE.match(after_date)
    if bal_line_match is not None or _PRICE_LINE_RE.match(after_date) is not None:
        curr_match = _AMOUNT_CURRENCY_RE.search(after_date)
        if curr_match is not None:
            curr_prefix = curr_match.group(1) or ''
            curr_start = col - len(curr_prefix)
            curr_end = _scan_end(line_text, col, _is_currency_char)
            if bal_line_match is not None:
                info = accounts.get(bal_line_match.group(1))
                acct_currencies = info.currencies if info is not None else ()
                preferred = _unique_ordered(
                    (*acct_currencies, *snapshot.operating_currencies),
                )
            else:
                preferred = snapshot.operating_currencies
            return _complete_simple(
                curr_prefix,
                snapshot.currencies | frozenset(preferred),
                line_text,
                position.line,
                curr_start,
                curr_end,
                CompletionItemKind.UNIT,
                encoding,
                preferred=preferred,
            )

    return []


def _token_at_col(line: str, col: int, predicate: Any) -> tuple[int, int, str] | None:
    length = len(line)
    if length == 0:
        return None
    idx = col
    if idx >= length or not predicate(line[idx]):
        if idx > 0 and predicate(line[idx - 1]):
            idx -= 1
        else:
            return None
    start = idx
    while start > 0 and predicate(line[start - 1]):
        start -= 1
    end = idx + 1
    while end < length and predicate(line[end]):
        end += 1
    return start, end, line[start:end]


def _resolve_include_paths(
    base_dir: Path,
    pattern: str,
    file_overrides: Mapping[str, str] | None,
) -> list[str]:
    pat_path = Path(pattern)
    full = pat_path if pat_path.is_absolute() else base_dir / pat_path
    parts = full.parts
    split_idx = len(parts)
    for idx, part in enumerate(parts):
        if any(ch in part for ch in '*?['):
            split_idx = idx
            break
    if split_idx == len(parts):
        norm_full = os.path.normpath(str(full))
        has_override = (
            file_overrides is not None
            and (
                norm_full in file_overrides
                or os.path.realpath(norm_full) in file_overrides
            )
        )
        return [norm_full] if full.exists() or has_override else []
    root = Path(*parts[:split_idx]) if split_idx > 0 else Path()
    rel_pattern = str(Path(*parts[split_idx:]))
    return sorted(os.path.normpath(str(p)) for p in root.glob(rel_pattern))


def _location_for_token(
    filename: str,
    lineno: int,
    token: str,
    encoding: PositionEncoding,
    file_overrides: Mapping[str, str] | None,
) -> LspLocation:
    line_idx = max(0, lineno - 1)
    text = _lookup_text(filename, file_overrides)
    start_char = 0
    end_char = 0
    if text is not None:
        lines = text.splitlines()
        if 0 <= line_idx < len(lines):
            line_text = lines[line_idx]
            match = re.search(
                rf'(?<![A-Za-z0-9_:\-]){re.escape(token)}(?![A-Za-z0-9_:\-])',
                line_text,
            )
            if match is not None:
                start_char = str_col_to_lsp(line_text, match.start(), encoding)
                end_char = str_col_to_lsp(line_text, match.end(), encoding)
            else:
                found = line_text.find(token)
                if found != -1:
                    start_char = str_col_to_lsp(line_text, found, encoding)
                    end_char = str_col_to_lsp(
                        line_text, found + len(token), encoding,
                    )
                else:
                    end_char = str_col_to_lsp(line_text, len(line_text), encoding)
    return LspLocation(
        uri=path_to_uri(filename),
        range=LspRange(
            LspPosition(line_idx, start_char),
            LspPosition(line_idx, end_char),
        ),
    )


def definition_at(
    text: str,
    position: LspPosition,
    current_file: str | None,
    snapshot: LedgerSnapshot,
    encoding: PositionEncoding = 'utf-8',
    file_overrides: Mapping[str, str] | None = None,
) -> list[LspLocation]:
    lines = text.splitlines()
    if position.line < 0 or position.line >= len(lines):
        return []
    line_text = lines[position.line]
    if line_text.startswith('*') or line_text[:1] in _IGNORED_COL0_COMMENT:
        return []

    col = lsp_col_to_str(line_text, position.character, encoding)
    if _in_comment(line_text[:col]):
        return []

    if current_file is not None:
        base_dir = Path(current_file).parent
        inc_match = _INCLUDE_RE.match(line_text)
        if (
            inc_match is not None
            and inc_match.start(1) - 1 <= col <= inc_match.end(1) + 1
        ):
            matched = _resolve_include_paths(
                base_dir, inc_match.group(1), file_overrides,
            )
            zero_range = LspRange(LspPosition(0, 0), LspPosition(0, 0))
            return [LspLocation(path_to_uri(p), zero_range) for p in matched]

        doc_match = _DOCUMENT_PATH_RE.match(line_text)
        if (
            doc_match is not None
            and doc_match.start(1) - 1 <= col <= doc_match.end(1) + 1
        ):
            doc_path = Path(doc_match.group(1))
            resolved = doc_path if doc_path.is_absolute() else base_dir / doc_path
            if resolved.exists():
                zero_range = LspRange(LspPosition(0, 0), LspPosition(0, 0))
                return [LspLocation(path_to_uri(resolved), zero_range)]

    if _in_comment_or_string(line_text[:col]):
        return []

    acct_tok = _token_at_col(line_text, col, _is_account_char)
    if acct_tok is not None and ':' in acct_tok[2]:
        info = snapshot.accounts.get(acct_tok[2])
        if info is not None and info.filename is not None and info.lineno > 0:
            return [
                _location_for_token(
                    info.filename, info.lineno, info.account,
                    encoding, file_overrides,
                ),
            ]
        return []

    tag_tok = _token_at_col(line_text, col, lambda c: c == '#' or _is_tag_char(c))
    if tag_tok is not None and tag_tok[2].startswith('#') and len(tag_tok[2]) > 1:
        targets = snapshot.pushtags.get(tag_tok[2][1:])
        if targets:
            return [
                _location_for_token(
                    t.filename, t.lineno, t.token, encoding, file_overrides,
                )
                for t in targets
            ]
        return []

    curr_tok = _token_at_col(line_text, col, _is_currency_char)
    if curr_tok is not None:
        comm = snapshot.commodities.get(curr_tok[2])
        if comm is not None and comm.filename is not None and comm.lineno > 0:
            return [
                _location_for_token(
                    comm.filename, comm.lineno, comm.currency,
                    encoding, file_overrides,
                ),
            ]

    return []


def hover_at(
    text: str,
    position: LspPosition,
    snapshot: LedgerSnapshot,
    encoding: PositionEncoding = 'utf-8',
) -> dict[str, Any] | None:
    lines = text.splitlines()
    if position.line < 0 or position.line >= len(lines):
        return None
    line_text = lines[position.line]
    if line_text.startswith('*') or line_text[:1] in _IGNORED_COL0_COMMENT:
        return None
    col = lsp_col_to_str(line_text, position.character, encoding)
    if _in_comment_or_string(line_text[:col]):
        return None

    acct_tok = _token_at_col(line_text, col, _is_account_char)
    if acct_tok is not None and ':' in acct_tok[2]:
        info = snapshot.accounts.get(acct_tok[2])
        if info is not None:
            md_lines = [f'**{info.account}**']
            if info.open_date is not None:
                md_lines.append(f'Opened: `{info.open_date.isoformat()}`')
            if info.close_date is not None:
                md_lines.append(f'Closed: `{info.close_date.isoformat()}`')
            if info.currencies:
                md_lines.append(f'Currencies: `{", ".join(info.currencies)}`')
            if info.booking is not None:
                md_lines.append(f'Booking: `{info.booking}`')
            tok_range = LspRange(
                LspPosition(
                    position.line, str_col_to_lsp(line_text, acct_tok[0], encoding),
                ),
                LspPosition(
                    position.line, str_col_to_lsp(line_text, acct_tok[1], encoding),
                ),
            )
            return {
                'contents': {'kind': 'markdown', 'value': '\n\n'.join(md_lines)},
                'range': tok_range.to_dict(),
            }
        return None

    curr_tok = _token_at_col(line_text, col, _is_currency_char)
    if curr_tok is not None:
        comm = snapshot.commodities.get(curr_tok[2])
        if comm is not None:
            md_lines = [f'**{comm.currency}**']
            if comm.date is not None:
                md_lines.append(f'Declared: `{comm.date.isoformat()}`')
            for key, val in comm.meta:
                md_lines.append(f'{key}: `{val}`')
            tok_range = LspRange(
                LspPosition(
                    position.line, str_col_to_lsp(line_text, curr_tok[0], encoding),
                ),
                LspPosition(
                    position.line, str_col_to_lsp(line_text, curr_tok[1], encoding),
                ),
            )
            return {
                'contents': {'kind': 'markdown', 'value': '\n\n'.join(md_lines)},
                'range': tok_range.to_dict(),
            }

    return None


def _find_closing_quote(line: str) -> int:
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == '\\':
            escaped = True
        elif ch == '"':
            return idx
    return -1


def semantic_tokens_full(
    text: str,
    encoding: PositionEncoding = 'utf-8',
) -> list[int]:
    data: list[int] = []
    prev_line = 0
    prev_start = 0
    in_multiline_string = False

    def emit(
        line_idx: int,
        line_text: str,
        start: int,
        end: int,
        tok_type: int,
    ) -> None:
        nonlocal prev_line, prev_start
        lsp_start = str_col_to_lsp(line_text, start, encoding)
        lsp_end = str_col_to_lsp(line_text, end, encoding)
        length = lsp_end - lsp_start
        if length <= 0:
            return
        delta_line = line_idx - prev_line
        delta_start = lsp_start - prev_start if delta_line == 0 else lsp_start
        data.extend((delta_line, delta_start, length, tok_type, 0))
        prev_line = line_idx
        prev_start = lsp_start

    for line_idx, line in enumerate(text.splitlines()):
        pos = 0
        if in_multiline_string:
            close_idx = _find_closing_quote(line)
            if close_idx == -1:
                if line:
                    emit(line_idx, line, 0, len(line), _TOK_STRING)
                continue
            emit(line_idx, line, 0, close_idx + 1, _TOK_STRING)
            in_multiline_string = False
            pos = close_idx + 1

        if pos == 0:
            if not line:
                continue
            if line[0] == '*':
                trimmed_len = len(line.rstrip())
                if trimmed_len > 0:
                    emit(line_idx, line, 0, trimmed_len, _TOK_NAMESPACE)
                continue
            if line[0] in _IGNORED_COL0_COMMENT:
                emit(line_idx, line, 0, len(line), _TOK_COMMENT)
                continue

        for match in _SEMANTIC_LINE_RE.finditer(line, pos):
            kind = match.lastgroup
            if kind is None:
                continue
            start, end = match.span()
            if kind == 'COMMENT':
                emit(line_idx, line, start, end, _TOK_COMMENT)
                break
            if kind == 'DATE' or kind == 'NUMBER':
                emit(line_idx, line, start, end, _TOK_NUMBER)
            elif kind == 'STRING':
                emit(line_idx, line, start, end, _TOK_STRING)
            elif kind == 'UNTERM_STRING':
                emit(line_idx, line, start, end, _TOK_STRING)
                in_multiline_string = True
                break
            elif kind == 'KEY':
                emit(line_idx, line, start, end - 1, _TOK_PROPERTY)
            elif kind == 'ACCOUNT':
                emit(line_idx, line, start, end, _TOK_TYPE)
            elif kind in {'TAG', 'LINK'}:
                emit(line_idx, line, start, end, _TOK_MACRO)
            elif kind == 'CURRENCY_SLASH':
                emit(line_idx, line, start, end, _TOK_ENUM_MEMBER)
            elif kind == 'WORD':
                word = match.group()
                if word in KEYWORDS or word in _BOOL_OR_NULL:
                    emit(line_idx, line, start, end, _TOK_KEYWORD)
                elif _CURRENCY_WORD_RE.match(word) is not None:
                    emit(line_idx, line, start, end, _TOK_ENUM_MEMBER)
            elif kind == 'OP':
                emit(line_idx, line, start, end, _TOK_OPERATOR)

    return data
