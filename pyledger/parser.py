import collections
import datetime
import os
import re
import textwrap
from decimal import Decimal
from pathlib import Path
from typing import Any, NamedTuple

from . import account as account_mod
from . import options as options_mod
from .display_context import DisplayContext
from .flags import FLAG_OKAY
from .lexer import Token, lex_string
from .number import MISSING, ZERO
from .types import (
    EMPTY_SET,
    Amount,
    AnyPosting,
    Balance,
    Booking,
    Close,
    Commodity,
    CostSpec,
    Custom,
    DeprecatedError,
    Document,
    Event,
    IncompleteAmount,
    LedgerError,
    Meta,
    Note,
    Open,
    Options,
    Pad,
    ParserError,
    ParserSyntaxError,
    Posting,
    Price,
    Query,
    RawDirective,
    RawPosting,
    RawTransaction,
    Transaction,
    ValueType,
    entry_sortkey,
    new_metadata,
)

MERGE_COST = '***'


class KeyValue(NamedTuple):
    key: str
    value: Any


class CompoundAmount(NamedTuple):
    number_per: Decimal | type[MISSING] | None
    number_total: Decimal | type[MISSING] | None
    currency: str | type[MISSING] | None


class TagsLinks(NamedTuple):
    tags: set[str]
    links: set[str]


_IGNORED_COL0 = frozenset('*:#;!&%?')

_FAST_PRICE_RE = re.compile(
    r'^(\d{4}-\d{2}-\d{2})[ \t]+price[ \t]+'
    r"([A-Z][A-Z0-9'._\-]*[A-Z0-9])[ \t]+"
    r'(-?\d+(?:\.\d+)?)[ \t]+'
    r"([A-Z][A-Z0-9'._\-]*[A-Z0-9])[ \t]*(?:;.*)?$",
)
_FAST_OPEN_RE = re.compile(
    r'^(\d{4}-\d{2}-\d{2})[ \t]+open[ \t]+'
    r'([A-Z][A-Za-z0-9\-]*(?::[A-Z0-9][A-Za-z0-9\-]*)+)'
    r"(?:[ \t]+([A-Z][A-Z0-9'._\-]*[A-Z0-9](?:,[A-Z][A-Z0-9'._\-]*[A-Z0-9])*))?"
    r'[ \t]*(?:;.*)?$',
)
_FAST_BALANCE_RE = re.compile(
    r'^(\d{4}-\d{2}-\d{2})[ \t]+balance[ \t]+'
    r'([A-Z][A-Za-z0-9\-]*(?::[A-Z0-9][A-Za-z0-9\-]*)+)[ \t]+'
    r'(-?\d+(?:\.\d+)?)[ \t]+'
    r"([A-Z][A-Z0-9'._\-]*[A-Z0-9])[ \t]*(?:;.*)?$",
)
_FAST_TXN_RE = re.compile(
    r'^(\d{4}-\d{2}-\d{2})[ \t]+(\*|!)[ \t]+'
    r'"([^"\\]*)"(?:[ \t]+"([^"\\]*)")?[ \t]*(?:;.*)?$',
)
_FAST_POSTING_RE = re.compile(
    r'^[ \t]+([A-Z][A-Za-z0-9\-]*(?::[A-Z0-9][A-Za-z0-9\-]*)+)[ \t]+'
    r'(-?\d+(?:\.\d+)?)[ \t]+'
    r"([A-Z][A-Z0-9'._\-]*[A-Z0-9])[ \t]*(?:;.*)?$",
)
_FAST_COST_POSTING_RE = re.compile(
    r'^[ \t]+([A-Z][A-Za-z0-9\-]*(?::[A-Z0-9][A-Za-z0-9\-]*)+)[ \t]+'
    r'(-?\d+(?:\.\d+)?)[ \t]+'
    r"([A-Z][A-Z0-9'._\-]*[A-Z0-9])[ \t]+"
    r'\{[ \t]*(\d+(?:\.\d+)?)[ \t]+'
    r"([A-Z][A-Z0-9'._\-]*[A-Z0-9])"
    r'(?:[ \t]*,[ \t]*(\d{4}-\d{2}-\d{2}))?[ \t]*\}'
    r'(?:[ \t]+@[ \t]+(\d+(?:\.\d+)?)[ \t]+'
    r"([A-Z][A-Z0-9'._\-]*[A-Z0-9]))?[ \t]*(?:;.*)?$",
)
_FAST_META_RE = re.compile(
    r'^[ \t]+([a-z][a-zA-Z0-9\-_]+):'
    r'(?:[ \t]+(?:"([^"\\]*)"|(-?\d+(?:\.\d+)?)))?[ \t]*(?:;.*)?$',
)


class _ParseSyntaxError(Exception):
    def __init__(self, lineno: int, message: str) -> None:
        super().__init__(message)
        self.lineno = lineno
        self.message = message


class _LexerRecoveryError(Exception):
    pass


class _Builder:
    def __init__(self, filename: str) -> None:
        self.filename: str = filename
        self.tags: list[str] = []
        self.meta: dict[str, list[Any]] = collections.defaultdict(list)
        self.entries: list[RawDirective] = []
        self.errors: list[LedgerError] = []
        self.options: Options = options_mod.default_options()
        self.options['filename'] = filename
        self.accounts: dict[str, str] = {}
        self.valid_roots: frozenset[str] = self._compute_valid_roots()
        self.dcontext: DisplayContext = self.options['dcontext']
        self.commodities: set[str] = self.options['commodities']
        self.date_cache: dict[str, datetime.date] = {}

    def _compute_valid_roots(self) -> frozenset[str]:
        return frozenset((
            self.options['name_assets'],
            self.options['name_liabilities'],
            self.options['name_equity'],
            self.options['name_income'],
            self.options['name_expenses'],
        ))

    def parse_date_fast(self, date_str: str) -> datetime.date | None:
        cached = self.date_cache.get(date_str)
        if cached is not None:
            return cached
        try:
            d = datetime.date(
                int(date_str[0:4]),
                int(date_str[5:7]),
                int(date_str[8:10]),
            )
        except ValueError:
            return None
        self.date_cache[date_str] = d
        return d

    def check_account(self, lineno: int, acct: str) -> str:
        interned = self.accounts.get(acct)
        if interned is not None:
            return interned
        if not account_mod.is_valid_account_for_roots(acct, self.valid_roots):
            self.errors.append(
                ParserError(
                    new_metadata(self.filename, lineno),
                    f'Invalid account name: {acct}',
                ),
            )
        self.accounts[acct] = acct
        return acct

    def dc_update(
        self,
        number: Decimal | type[MISSING] | None,
        currency: str | type[MISSING] | None,
        raw_number: str | None = None,
    ) -> None:
        if isinstance(currency, str) and currency:
            self.commodities.add(currency)
            if isinstance(number, Decimal):
                if raw_number is not None:
                    self.dcontext.update_raw(raw_number, currency)
                else:
                    self.dcontext.update(number, currency)

    def handle_option(self, lineno: int, key: str, value: Any) -> None:
        if key not in self.options:
            self.errors.append(
                ParserError(
                    new_metadata(self.filename, lineno),
                    f"Invalid option: '{key}'",
                ),
            )
            return
        if key in options_mod.READ_ONLY_OPTIONS:
            self.errors.append(
                ParserError(
                    new_metadata(self.filename, lineno),
                    f"Option '{key}' may not be set",
                ),
            )
            return

        option_descriptor = options_mod.OPTIONS[key]
        if option_descriptor.deprecated:
            self.errors.append(
                DeprecatedError(
                    new_metadata(self.filename, lineno),
                    option_descriptor.deprecated,
                ),
            )
        if option_descriptor.alias:
            key = option_descriptor.alias
            option_descriptor = options_mod.OPTIONS[key]

        if option_descriptor.converter is not None:
            try:
                value = option_descriptor.converter(value)
            except ValueError as exc:
                self.errors.append(
                    ParserError(
                        new_metadata(self.filename, lineno),
                        f"Error for option '{key}': {exc}",
                    ),
                )
                return

        option = self.options[key]
        if isinstance(option, list):
            option.append(value)
        elif isinstance(option, dict):
            if not (isinstance(value, tuple) and len(value) == 2):
                self.errors.append(
                    ParserError(
                        new_metadata(self.filename, lineno),
                        f"Error for option '{key}': {value}",
                    ),
                )
                return
            dict_key, dict_value = value
            option[dict_key] = dict_value
        elif isinstance(option, bool):
            if not isinstance(value, bool):
                value = value.lower() in {'true', 'on'} or value == '1'
            self.options[key] = value
        else:
            self.options[key] = value

        if key.startswith('name_'):
            self.valid_roots = self._compute_valid_roots()
            self.accounts.clear()

    def handle_pushtag(self, tag: str) -> None:
        self.tags.append(tag)

    def handle_poptag(self, lineno: int, tag: str) -> None:
        try:
            self.tags.remove(tag)
        except ValueError:
            self.errors.append(
                ParserError(
                    new_metadata(self.filename, lineno),
                    f"Attempting to pop absent tag: '{tag}'",
                ),
            )

    def handle_pushmeta(self, kv: KeyValue) -> None:
        self.meta[kv.key].append(kv.value)

    def handle_popmeta(self, lineno: int, key: str) -> None:
        if key not in self.meta or not self.meta[key]:
            self.errors.append(
                ParserError(
                    new_metadata(self.filename, lineno),
                    f"Attempting to pop absent metadata key: '{key}'",
                ),
            )
            return
        value_list = self.meta[key]
        value_list.pop(-1)
        if not value_list:
            self.meta.pop(key)

    def finalize_tags_links(
        self, tags: set[str], links: set[str],
    ) -> tuple[frozenset[str], frozenset[str]]:
        if self.tags:
            tags = set(tags)
            tags.update(self.tags)
        return (
            frozenset(tags) if tags else EMPTY_SET,
            frozenset(links) if links else EMPTY_SET,
        )

    def build_cost_spec(
        self,
        lineno: int,
        cost_comp_list: list[Any],
        is_total: bool,
    ) -> CostSpec:
        if not cost_comp_list:
            return CostSpec(MISSING, None, MISSING, None, None, False)

        compound_cost: CompoundAmount | None = None
        cost_date: datetime.date | None = None
        label: str | None = None
        merge: bool | None = None

        for comp in cost_comp_list:
            if isinstance(comp, CompoundAmount):
                if compound_cost is None:
                    compound_cost = comp
                else:
                    self.errors.append(
                        ParserError(
                            new_metadata(self.filename, lineno),
                            f"Duplicate cost: '{comp}'.",
                        ),
                    )
            elif isinstance(comp, datetime.date):
                if cost_date is None:
                    cost_date = comp
                else:
                    self.errors.append(
                        ParserError(
                            new_metadata(self.filename, lineno),
                            f"Duplicate date: '{comp}'.",
                        ),
                    )
            elif comp is MERGE_COST:
                if merge is None:
                    merge = True
                    self.errors.append(
                        ParserError(
                            new_metadata(self.filename, lineno),
                            'Cost merging is not supported yet',
                        ),
                    )
                else:
                    self.errors.append(
                        ParserError(
                            new_metadata(self.filename, lineno),
                            'Duplicate merge-cost spec',
                        ),
                    )
            elif label is None:
                label = comp
            else:
                self.errors.append(
                    ParserError(
                        new_metadata(self.filename, lineno),
                        f"Duplicate label: '{comp}'.",
                    ),
                )

        if compound_cost is None:
            number_per: Decimal | type[MISSING] | None = MISSING
            number_total: Decimal | type[MISSING] | None = None
            currency: str | type[MISSING] | None = MISSING
        else:
            number_per, number_total, currency = compound_cost
            if is_total:
                if number_total is not None:
                    self.errors.append(
                        ParserError(
                            new_metadata(self.filename, lineno),
                            'Per-unit cost may not be specified using total cost '
                            f"syntax: '{compound_cost}'; ignoring per-unit cost",
                        ),
                    )
                    number_per = ZERO
                else:
                    number_total = number_per
                    number_per = ZERO

        return CostSpec(
            number_per,
            number_total,
            currency,
            cost_date,
            label,
            bool(merge),
        )

    def build_posting(
        self,
        lineno: int,
        acct: str,
        units: Amount | IncompleteAmount | None,
        cost: CostSpec | None,
        price: Amount | IncompleteAmount | None,
        is_total_price: bool,
        flag: str | None,
    ) -> AnyPosting:
        meta = new_metadata(self.filename, lineno)

        if (
            price is not None
            and isinstance(price.number, Decimal)
            and price.number < ZERO
        ):
            self.errors.append(
                ParserError(
                    meta,
                    f'Negative prices are not allowed: {price} '
                    '(see http://furius.ca/beancount/doc/bug-negative-prices '
                    'for workaround)',
                ),
            )
            if isinstance(price, Amount):
                price = Amount(abs(price.number), price.currency)
            else:
                price = IncompleteAmount(abs(price.number), price.currency)

        if is_total_price and price is not None:
            if units is None or not isinstance(units.number, Decimal):
                self.errors.append(
                    ParserError(
                        meta,
                        f'Total price on a posting without units: {price}.',
                    ),
                )
                price = None
            elif isinstance(price.number, Decimal):
                price_number = (
                    ZERO
                    if units.number == ZERO
                    else price.number / abs(units.number)
                )
                if isinstance(price, Amount):
                    price = Amount(price_number, price.currency)
                else:
                    price = IncompleteAmount(price_number, price.currency)

        if (
            cost is not None
            and price is not None
            and isinstance(cost.currency, str)
            and isinstance(price.currency, str)
            and cost.currency != price.currency
        ):
            self.errors.append(
                ParserError(
                    meta,
                    f'Cost and price currencies must match: '
                    f'{cost.currency} != {price.currency}',
                ),
            )

        if (
            isinstance(units, Amount)
            and cost is None
            and (price is None or isinstance(price, Amount))
        ):
            return Posting(acct, units, None, price, flag, meta)
        return RawPosting(acct, units, cost, price, flag, meta)

    def build_transaction(
        self,
        lineno: int,
        txn_date: datetime.date,
        flag: str,
        txn_strings: list[str],
        tags_links: TagsLinks,
        items: list[AnyPosting | KeyValue | TagsLinks],
    ) -> Transaction | RawTransaction | None:
        meta = new_metadata(self.filename, lineno)
        explicit_meta: Meta = {}
        postings: list[AnyPosting] = []
        tags = set(tags_links.tags)
        links = set(tags_links.links)

        last_posting: AnyPosting | None = None
        for item in items:
            if isinstance(item, (Posting, RawPosting)):
                postings.append(item)
                last_posting = item
            elif isinstance(item, TagsLinks):
                if postings:
                    self.errors.append(
                        ParserError(
                            meta,
                            f'Tags or links not allowed after first Posting: {item}',
                        ),
                    )
                else:
                    tags.update(item.tags)
                    links.update(item.links)
            elif last_posting is None:
                if item.key in explicit_meta:
                    self.errors.append(
                        ParserError(
                            meta,
                            f'Duplicate metadata field on entry: {item}',
                        ),
                    )
                else:
                    explicit_meta[item.key] = item.value
            else:
                if last_posting.meta is None:
                    last_posting = last_posting._replace(meta={})
                    postings[-1] = last_posting
                if last_posting.meta is None:
                    raise RuntimeError('Expected posting metadata dictionary')
                if item.key in last_posting.meta:
                    self.errors.append(
                        ParserError(
                            meta,
                            f'Duplicate posting metadata field: {item}',
                        ),
                    )
                else:
                    last_posting.meta[item.key] = item.value

        final_tags, final_links = self.finalize_tags_links(tags, links)

        if self.meta:
            for key, value_list in self.meta.items():
                meta[key] = value_list[-1]
        if explicit_meta:
            meta.update(explicit_meta)

        num_strings = len(txn_strings)
        if num_strings == 0:
            payee: str | None = None
            narration: str = ''
        elif num_strings == 1:
            payee, narration = None, txn_strings[0]
        elif num_strings == 2:
            payee, narration = txn_strings[0], txn_strings[1]
        else:
            self.errors.append(
                ParserError(
                    meta,
                    f'Too many strings on transaction description: {txn_strings}',
                ),
            )
            return None

        if all(isinstance(p, Posting) for p in postings):
            typed_postings: list[Posting] = [
                p for p in postings if isinstance(p, Posting)
            ]
            return Transaction(
                meta, txn_date, flag, payee, narration,
                final_tags, final_links, typed_postings,
            )
        return RawTransaction(
            meta, txn_date, flag, payee, narration,
            final_tags, final_links, postings,
        )

    def finalize(self) -> tuple[list[RawDirective], list[LedgerError], Options]:
        for tag in self.tags:
            self.errors.append(
                ParserError(
                    new_metadata(self.filename, 0),
                    f"Unbalanced pushed tag: '{tag}'",
                ),
            )
        for key, value_list in self.meta.items():
            joined = ', '.join(str(v) for v in value_list)
            self.errors.append(
                ParserError(
                    new_metadata(self.filename, 0),
                    f"Unbalanced metadata key '{key}'; leftover metadata '{joined}'",
                ),
            )

        self.dcontext.set_commas(self.options['render_commas'])
        display_prec = sorted(self.options['display_precision'].items())
        for currency, example_number in display_prec:
            exponent = example_number.as_tuple().exponent
            if isinstance(exponent, int):
                self.dcontext.set_fixed_precision(currency, -exponent)

        self.options['dcontext'] = self.dcontext
        return (
            sorted(self.entries, key=entry_sortkey),
            self.errors,
            self.options,
        )


_CURRENCY_KINDS = frozenset({'CURRENCY', 'CAPITAL'})
_TXN_FLAG_KINDS = frozenset({'ASTERISK', 'FLAG', 'CAPITAL', 'TXN', 'HASH'})
_POSTING_FLAG_KINDS = frozenset({'ASTERISK', 'FLAG', 'CAPITAL', 'HASH'})


_STMT_START_KINDS = frozenset({
    'DATE', 'OPTION', 'PLUGIN', 'INCLUDE', 'PUSHTAG', 'POPTAG', 'PUSHMETA', 'POPMETA',
})


class _TokenParser:
    def __init__(self, tokens: list[Token], builder: _Builder) -> None:
        self.tokens = tokens
        self.pos = 0
        self.length = len(tokens)
        self.builder = builder

    def peek(self, offset: int = 0) -> Token | None:
        idx = self.pos + offset
        return self.tokens[idx] if idx < self.length else None

    def advance(self) -> Token:
        tok = self.tokens[self.pos]
        self.pos += 1
        return tok

    def skip_to_eol(self) -> None:
        while self.pos < self.length and self.tokens[self.pos].kind != 'EOL':
            self.pos += 1
        if self.pos < self.length and self.tokens[self.pos].kind == 'EOL':
            self.pos += 1

    def expect(self, kind: str) -> Token:
        tok = self.peek()
        if tok is None:
            raise _ParseSyntaxError(1, 'syntax error, unexpected $end')
        if tok.kind == 'error':
            self.skip_to_eol()
            raise _LexerRecoveryError
        if tok.kind != kind:
            raise _ParseSyntaxError(tok.lineno, f'syntax error, unexpected {tok.kind}')
        return self.advance()

    def expect_eol(self) -> None:
        tok = self.peek()
        if tok is None:
            return
        if tok.kind == 'EOL':
            self.pos += 1
            return
        if tok.kind == 'error':
            self.skip_to_eol()
            raise _LexerRecoveryError
        raise _ParseSyntaxError(tok.lineno, f'syntax error, unexpected {tok.kind}')

    def _skip_indented_lines(self) -> None:
        while True:
            nxt = self.peek()
            if nxt is None or nxt.kind != 'INDENT':
                break
            self.skip_to_eol()

    def parse_all(self) -> None:
        while self.pos < self.length:
            tok = self.peek()
            if tok is None:
                break
            if tok.kind == 'EOL':
                self.pos += 1
                continue
            if tok.kind == 'error':
                self.skip_to_eol()
                self._skip_indented_lines()
                continue
            if tok.kind == 'INDENT':
                self.builder.errors.append(
                    ParserSyntaxError(
                        new_metadata(self.builder.filename, tok.lineno),
                        'syntax error, unexpected INDENT',
                    ),
                )
                nxt = self.peek(1)
                if nxt is not None and nxt.kind in _STMT_START_KINDS:
                    self.advance()
                else:
                    self.skip_to_eol()
                continue
            try:
                self._parse_statement()
            except _LexerRecoveryError:
                self._skip_indented_lines()
            except _ParseSyntaxError as err:
                self.builder.errors.append(
                    ParserSyntaxError(
                        new_metadata(self.builder.filename, err.lineno),
                        err.message,
                    ),
                )
                nxt = self.peek()
                if nxt is not None and nxt.kind in _STMT_START_KINDS:
                    continue
                self.skip_to_eol()
                self._skip_indented_lines()

    def _parse_statement(self) -> None:
        tok = self.peek()
        if tok is None:
            raise RuntimeError('Unexpected end of token stream')
        kind = tok.kind
        if kind == 'DATE':
            self._parse_directive()
        elif kind == 'OPTION':
            self._parse_option()
        elif kind == 'PLUGIN':
            self._parse_plugin()
        elif kind == 'INCLUDE':
            self._parse_include()
        elif kind == 'PUSHTAG':
            self.advance()
            tag_tok = self.expect('TAG')
            self.expect_eol()
            self.builder.handle_pushtag(tag_tok.value)
        elif kind == 'POPTAG':
            self.advance()
            tag_tok = self.expect('TAG')
            self.expect_eol()
            self.builder.handle_poptag(tag_tok.lineno, tag_tok.value)
        elif kind == 'PUSHMETA':
            self.advance()
            kv = self._parse_key_value()
            self.expect_eol()
            self.builder.handle_pushmeta(kv)
        elif kind == 'POPMETA':
            self.advance()
            key_tok = self.expect('KEY')
            self.expect('COLON')
            self.expect_eol()
            self.builder.handle_popmeta(key_tok.lineno, key_tok.value)
        else:
            raise _ParseSyntaxError(tok.lineno, f'syntax error, unexpected {kind}')

    def _parse_option(self) -> None:
        opt_tok = self.advance()
        key_tok = self.expect('STRING')
        val_tok = self.expect('STRING')
        self.expect_eol()
        self.builder.handle_option(opt_tok.lineno, key_tok.value, val_tok.value)

    def _parse_plugin(self) -> None:
        self.advance()
        name_tok = self.expect('STRING')
        config: str | None = None
        nxt = self.peek()
        if nxt is not None and nxt.kind == 'STRING':
            config = self.advance().value
        self.expect_eol()
        self.builder.options['plugin'].append((name_tok.value, config))

    def _parse_include(self) -> None:
        self.advance()
        path_tok = self.expect('STRING')
        self.expect_eol()
        self.builder.options['include'].append(path_tok.value)

    def _parse_directive(self) -> None:
        date_tok = self.advance()
        entry_date: datetime.date = date_tok.value
        lineno = date_tok.lineno
        tok = self.peek()
        if tok is None:
            raise _ParseSyntaxError(lineno, 'syntax error, unexpected $end')
        kind = tok.kind
        if kind in _TXN_FLAG_KINDS:
            entry = self._parse_transaction(lineno, entry_date)
        elif kind == 'BALANCE':
            entry = self._parse_balance(lineno, entry_date)
        elif kind == 'OPEN':
            entry = self._parse_open(lineno, entry_date)
        elif kind == 'CLOSE':
            entry = self._parse_close(lineno, entry_date)
        elif kind == 'COMMODITY':
            entry = self._parse_commodity(lineno, entry_date)
        elif kind == 'PAD':
            entry = self._parse_pad(lineno, entry_date)
        elif kind == 'EVENT':
            entry = self._parse_event(lineno, entry_date)
        elif kind == 'QUERY':
            entry = self._parse_query(lineno, entry_date)
        elif kind == 'PRICE':
            entry = self._parse_price(lineno, entry_date)
        elif kind == 'NOTE':
            entry = self._parse_note(lineno, entry_date)
        elif kind == 'DOCUMENT':
            entry = self._parse_document(lineno, entry_date)
        elif kind == 'CUSTOM':
            entry = self._parse_custom(lineno, entry_date)
        else:
            raise _ParseSyntaxError(tok.lineno, f'syntax error, unexpected {kind}')
        if entry is not None:
            self.builder.entries.append(entry)

    def _parse_kv_block(self, entry_lineno: int) -> Meta:
        meta = new_metadata(self.builder.filename, entry_lineno)
        seen: set[str] = set()
        while True:
            tok = self.peek()
            if tok is None or tok.kind != 'INDENT':
                break
            nxt = self.peek(1)
            if nxt is not None and nxt.kind == 'EOL':
                self.pos += 2
                continue
            if nxt is not None and nxt.kind == 'KEY':
                self.advance()
                kv = self._parse_key_value()
                self.expect_eol()
                if kv.key in seen:
                    self.builder.errors.append(
                        ParserError(
                            meta,
                            f'Duplicate metadata field on entry: {kv}',
                        ),
                    )
                else:
                    seen.add(kv.key)
                    meta[kv.key] = kv.value
                continue
            self.advance()
            if nxt is not None:
                if nxt.kind in _STMT_START_KINDS:
                    raise _ParseSyntaxError(
                        nxt.lineno, f'syntax error, unexpected {nxt.kind}',
                    )
                if nxt.kind != 'error':
                    self.builder.errors.append(
                        ParserSyntaxError(
                            new_metadata(self.builder.filename, nxt.lineno),
                            f'syntax error, unexpected {nxt.kind}',
                        ),
                    )
                self.skip_to_eol()
                continue
            break
        return meta

    def _parse_key_value(self) -> KeyValue:
        key_tok = self.expect('KEY')
        self.expect('COLON')
        val = self._parse_kv_value()
        return KeyValue(key_tok.value, val)

    def _parse_kv_value(self) -> Any:
        tok = self.peek()
        if tok is None or tok.kind == 'EOL':
            return None
        kind = tok.kind
        if kind == 'error':
            self.skip_to_eol()
            raise _LexerRecoveryError
        if kind == 'STRING':
            return self.advance().value
        if kind == 'ACCOUNT':
            acct_tok = self.advance()
            return self.builder.check_account(acct_tok.lineno, acct_tok.value)
        if kind == 'DATE':
            return self.advance().value
        if kind in _CURRENCY_KINDS:
            return self.advance().value
        if kind == 'TAG':
            return self.advance().value
        if kind == 'BOOL':
            return self.advance().value
        if kind == 'NONE':
            self.advance()
            return None
        if kind in {'NUMBER', 'PLUS', 'MINUS', 'LPAREN'}:
            num, raw = self._parse_number_expr()
            nxt = self.peek()
            if nxt is not None and nxt.kind in _CURRENCY_KINDS:
                cur = self.advance().value
                self.builder.dc_update(num, cur, raw)
                return Amount(num, cur)
            return num
        raise _ParseSyntaxError(tok.lineno, f'syntax error, unexpected {kind}')

    def _parse_number_expr(self) -> tuple[Decimal, str | None]:
        val, raw = self._parse_term()
        while True:
            tok = self.peek()
            if tok is not None and tok.kind == 'PLUS':
                self.advance()
                rhs, _ = self._parse_term()
                val += rhs
                raw = None
            elif tok is not None and tok.kind == 'MINUS':
                self.advance()
                rhs, _ = self._parse_term()
                val -= rhs
                raw = None
            else:
                break
        return val, raw

    def _parse_term(self) -> tuple[Decimal, str | None]:
        val, raw = self._parse_unary()
        while True:
            tok = self.peek()
            if tok is not None and tok.kind == 'ASTERISK':
                self.advance()
                rhs, _ = self._parse_unary()
                val *= rhs
                raw = None
            elif tok is not None and tok.kind == 'SLASH':
                self.advance()
                rhs, _ = self._parse_unary()
                val /= rhs
                raw = None
            else:
                break
        return val, raw

    def _parse_unary(self) -> tuple[Decimal, str | None]:
        tok = self.peek()
        if tok is None:
            raise _ParseSyntaxError(1, 'syntax error, unexpected $end')
        if tok.kind == 'error':
            self.skip_to_eol()
            raise _LexerRecoveryError
        if tok.kind == 'MINUS':
            self.advance()
            val, raw = self._parse_unary()
            neg_raw = f'-{raw}' if raw is not None and not raw.startswith('-') else None
            return -val, neg_raw
        if tok.kind == 'PLUS':
            self.advance()
            val, raw = self._parse_unary()
            return val, raw
        if tok.kind == 'LPAREN':
            self.advance()
            val, _ = self._parse_number_expr()
            self.expect('RPAREN')
            return val, None
        if tok.kind == 'NUMBER':
            self.advance()
            return tok.value, tok.text
        raise _ParseSyntaxError(tok.lineno, f'syntax error, unexpected {tok.kind}')

    def _parse_currency(self) -> str:
        tok = self.peek()
        if tok is None:
            raise _ParseSyntaxError(1, 'syntax error, unexpected $end')
        if tok.kind == 'error':
            self.skip_to_eol()
            raise _LexerRecoveryError
        if tok.kind in _CURRENCY_KINDS:
            return self.advance().value
        raise _ParseSyntaxError(tok.lineno, f'syntax error, unexpected {tok.kind}')

    def _parse_amount(self) -> Amount:
        num, raw = self._parse_number_expr()
        cur = self._parse_currency()
        self.builder.dc_update(num, cur, raw)
        return Amount(num, cur)

    def _parse_tags_links(self) -> TagsLinks:
        tags: set[str] = set()
        links: set[str] = set()
        while True:
            tok = self.peek()
            if tok is None:
                break
            if tok.kind == 'TAG':
                tags.add(self.advance().value)
            elif tok.kind == 'LINK':
                links.add(self.advance().value)
            else:
                break
        return TagsLinks(tags, links)

    def _parse_open(self, lineno: int, entry_date: datetime.date) -> Open:
        self.advance()
        acct_tok = self.expect('ACCOUNT')
        acct = self.builder.check_account(acct_tok.lineno, acct_tok.value)
        currencies: list[str] | None = None
        tok = self.peek()
        if tok is not None and tok.kind in _CURRENCY_KINDS:
            currencies = [self.advance().value]
            while True:
                nxt = self.peek()
                if nxt is not None and nxt.kind == 'COMMA':
                    self.advance()
                    currencies.append(self._parse_currency())
                else:
                    break
        booking_str: str | None = None
        tok = self.peek()
        if tok is not None and tok.kind == 'STRING':
            booking_str = self.advance().value
        self.expect_eol()
        meta = self._parse_kv_block(lineno)

        booking_err = False
        booking: Booking | None = None
        if booking_str:
            try:
                booking = Booking[booking_str]
            except KeyError:
                booking = self.builder.options['booking_method']
                booking_err = True
        entry = Open(meta, entry_date, acct, currencies, booking)
        if booking_err:
            self.builder.errors.append(
                ParserError(meta, f'Invalid booking method: {booking_str}', entry),
            )
        return entry

    def _parse_close(self, lineno: int, entry_date: datetime.date) -> Close:
        self.advance()
        acct_tok = self.expect('ACCOUNT')
        acct = self.builder.check_account(acct_tok.lineno, acct_tok.value)
        self.expect_eol()
        meta = self._parse_kv_block(lineno)
        return Close(meta, entry_date, acct)

    def _parse_commodity(self, lineno: int, entry_date: datetime.date) -> Commodity:
        self.advance()
        cur = self._parse_currency()
        self.builder.commodities.add(cur)
        self.expect_eol()
        meta = self._parse_kv_block(lineno)
        return Commodity(meta, entry_date, cur)

    def _parse_pad(self, lineno: int, entry_date: datetime.date) -> Pad:
        self.advance()
        acct_tok = self.expect('ACCOUNT')
        acct = self.builder.check_account(acct_tok.lineno, acct_tok.value)
        src_tok = self.expect('ACCOUNT')
        src = self.builder.check_account(src_tok.lineno, src_tok.value)
        self.expect_eol()
        meta = self._parse_kv_block(lineno)
        return Pad(meta, entry_date, acct, src)

    def _parse_balance(self, lineno: int, entry_date: datetime.date) -> Balance:
        self.advance()
        acct_tok = self.expect('ACCOUNT')
        acct = self.builder.check_account(acct_tok.lineno, acct_tok.value)
        num, raw = self._parse_number_expr()
        tolerance: Decimal | None = None
        tok = self.peek()
        if tok is not None and tok.kind == 'TILDE':
            self.advance()
            tolerance, _ = self._parse_number_expr()
        cur = self._parse_currency()
        self.builder.dc_update(num, cur, raw)
        self.expect_eol()
        meta = self._parse_kv_block(lineno)
        return Balance(meta, entry_date, acct, Amount(num, cur), tolerance, None)

    def _parse_event(self, lineno: int, entry_date: datetime.date) -> Event:
        self.advance()
        type_tok = self.expect('STRING')
        desc_tok = self.expect('STRING')
        self.expect_eol()
        meta = self._parse_kv_block(lineno)
        return Event(meta, entry_date, type_tok.value, desc_tok.value)

    def _parse_query(self, lineno: int, entry_date: datetime.date) -> Query:
        self.advance()
        name_tok = self.expect('STRING')
        query_tok = self.expect('STRING')
        self.expect_eol()
        meta = self._parse_kv_block(lineno)
        return Query(meta, entry_date, name_tok.value, query_tok.value)

    def _parse_price(self, lineno: int, entry_date: datetime.date) -> Price:
        self.advance()
        cur = self._parse_currency()
        self.builder.commodities.add(cur)
        amt = self._parse_amount()
        self.expect_eol()
        meta = self._parse_kv_block(lineno)
        return Price(meta, entry_date, cur, amt)

    def _parse_note(self, lineno: int, entry_date: datetime.date) -> Note:
        self.advance()
        acct_tok = self.expect('ACCOUNT')
        acct = self.builder.check_account(acct_tok.lineno, acct_tok.value)
        comment_tok = self.expect('STRING')
        tl = self._parse_tags_links()
        self.expect_eol()
        meta = self._parse_kv_block(lineno)
        tags, links = self.builder.finalize_tags_links(tl.tags, tl.links)
        return Note(meta, entry_date, acct, comment_tok.value, tags, links)

    def _parse_document(self, lineno: int, entry_date: datetime.date) -> Document:
        self.advance()
        acct_tok = self.expect('ACCOUNT')
        acct = self.builder.check_account(acct_tok.lineno, acct_tok.value)
        doc_tok = self.expect('STRING')
        tl = self._parse_tags_links()
        self.expect_eol()
        meta = self._parse_kv_block(lineno)
        doc_path: str = doc_tok.value
        doc_p = Path(doc_path)
        if not doc_p.is_absolute():
            base = Path(self.builder.filename).parent
            full = base / doc_p
            if not full.is_absolute():
                full = Path.cwd() / full
            doc_path = os.path.normpath(str(full))
        tags, links = self.builder.finalize_tags_links(tl.tags, tl.links)
        return Document(meta, entry_date, acct, doc_path, tags, links)

    def _parse_custom(self, lineno: int, entry_date: datetime.date) -> Custom:
        self.advance()
        type_tok = self.expect('STRING')
        values: list[ValueType] = []
        while True:
            tok = self.peek()
            if tok is None or tok.kind == 'EOL':
                break
            if tok.kind == 'STRING':
                values.append(ValueType(self.advance().value, str))
            elif tok.kind == 'DATE':
                values.append(ValueType(self.advance().value, datetime.date))
            elif tok.kind == 'BOOL':
                values.append(ValueType(self.advance().value, bool))
            elif tok.kind == 'ACCOUNT':
                acct_tok = self.advance()
                acct = self.builder.check_account(acct_tok.lineno, acct_tok.value)
                values.append(ValueType(acct, account_mod.TYPE))
            elif tok.kind in {'NUMBER', 'PLUS', 'MINUS', 'LPAREN'}:
                num, raw = self._parse_number_expr()
                nxt = self.peek()
                if nxt is not None and nxt.kind in _CURRENCY_KINDS:
                    cur = self.advance().value
                    self.builder.dc_update(num, cur, raw)
                    values.append(ValueType(Amount(num, cur), Amount))
                else:
                    values.append(ValueType(num, Decimal))
            else:
                raise _ParseSyntaxError(
                    tok.lineno, f'syntax error, unexpected {tok.kind}',
                )
        self.expect_eol()
        meta = self._parse_kv_block(lineno)
        return Custom(meta, entry_date, type_tok.value, values)

    def _parse_transaction(
        self, lineno: int, entry_date: datetime.date,
    ) -> Transaction | RawTransaction | None:
        flag_tok = self.advance()
        flag = FLAG_OKAY if flag_tok.kind == 'TXN' else flag_tok.text

        txn_strings: list[str] = []
        while True:
            tok = self.peek()
            if tok is None:
                break
            if tok.kind == 'STRING':
                txn_strings.append(self.advance().value)
            elif tok.kind == 'PIPE':
                pipe_tok = self.advance()
                if not self.builder.options['allow_pipe_separator']:
                    self.builder.errors.append(
                        ParserSyntaxError(
                            new_metadata(self.builder.filename, pipe_tok.lineno),
                            'Pipe symbol is deprecated.',
                        ),
                    )
            else:
                break

        tl = self._parse_tags_links()
        self.expect_eol()

        items: list[AnyPosting | KeyValue | TagsLinks] = []
        had_error = False
        while True:
            tok = self.peek()
            if tok is None or tok.kind != 'INDENT':
                break
            nxt = self.peek(1)
            if nxt is not None and nxt.kind == 'EOL':
                self.pos += 2
                continue
            self.advance()
            try:
                item = self._parse_txn_indented_item()
                if item is not None:
                    items.append(item)
            except _LexerRecoveryError:
                had_error = True
            except _ParseSyntaxError as err:
                had_error = True
                self.builder.errors.append(
                    ParserSyntaxError(
                        new_metadata(self.builder.filename, err.lineno),
                        err.message,
                    ),
                )
                self.skip_to_eol()

        if had_error:
            return None
        return self.builder.build_transaction(
            lineno, entry_date, flag, txn_strings, tl, items,
        )

    def _parse_txn_indented_item(self) -> AnyPosting | KeyValue | TagsLinks | None:
        tok = self.peek()
        if tok is None or tok.kind == 'EOL':
            if tok is not None:
                self.pos += 1
            return None
        if tok.kind == 'error':
            self.skip_to_eol()
            raise _LexerRecoveryError
        if tok.kind == 'KEY':
            kv = self._parse_key_value()
            self.expect_eol()
            return kv
        if tok.kind in {'TAG', 'LINK'}:
            tl = self._parse_tags_links()
            self.expect_eol()
            return tl
        return self._parse_posting()

    def _parse_posting(self) -> AnyPosting:
        tok = self.peek()
        if tok is None:
            raise RuntimeError('Unexpected end of token stream')
        lineno = tok.lineno
        flag: str | None = None
        if tok.kind in _POSTING_FLAG_KINDS:
            flag = self.advance().text
        acct_tok = self.expect('ACCOUNT')
        acct = self.builder.check_account(acct_tok.lineno, acct_tok.value)

        units: Amount | IncompleteAmount | None = None
        nxt = self.peek()
        if nxt is not None and nxt.kind in {'NUMBER', 'PLUS', 'MINUS', 'LPAREN'}:
            num, raw = self._parse_number_expr()
            after_num = self.peek()
            if after_num is not None and after_num.kind in _CURRENCY_KINDS:
                cur = self.advance().value
                self.builder.dc_update(num, cur, raw)
                units = Amount(num, cur)
            else:
                units = IncompleteAmount(num, MISSING)
        elif nxt is not None and nxt.kind in _CURRENCY_KINDS:
            cur = self.advance().value
            self.builder.commodities.add(cur)
            units = IncompleteAmount(MISSING, cur)

        cost: CostSpec | None = None
        nxt = self.peek()
        if nxt is not None and nxt.kind in {'LCURL', 'LCURLCURL'}:
            cost = self._parse_cost_spec()

        price: Amount | IncompleteAmount | None = None
        is_total_price = False
        nxt = self.peek()
        if nxt is not None and nxt.kind in {'AT', 'ATAT'}:
            is_total_price = nxt.kind == 'ATAT'
            self.advance()
            price = self._parse_price_annotation()

        if units is None and (cost is not None or price is not None):
            units = IncompleteAmount(MISSING, MISSING)

        self.expect_eol()
        return self.builder.build_posting(
            lineno, acct, units, cost, price, is_total_price, flag,
        )

    def _parse_price_annotation(self) -> Amount | IncompleteAmount:
        tok = self.peek()
        if tok is None or tok.kind == 'EOL':
            return IncompleteAmount(MISSING, MISSING)
        if tok.kind in {'NUMBER', 'PLUS', 'MINUS', 'LPAREN'}:
            num, raw = self._parse_number_expr()
            nxt = self.peek()
            if nxt is not None and nxt.kind in _CURRENCY_KINDS:
                cur = self.advance().value
                self.builder.dc_update(num, cur, raw)
                return Amount(num, cur)
            return IncompleteAmount(num, MISSING)
        if tok.kind in _CURRENCY_KINDS:
            cur = self.advance().value
            self.builder.commodities.add(cur)
            return IncompleteAmount(MISSING, cur)
        raise _ParseSyntaxError(tok.lineno, f'syntax error, unexpected {tok.kind}')

    def _parse_cost_spec(self) -> CostSpec:
        open_tok = self.advance()
        is_total = open_tok.kind == 'LCURLCURL'
        close_kind = 'RCURLCURL' if is_total else 'RCURL'
        lineno = open_tok.lineno
        comps: list[Any] = []

        nxt = self.peek()
        if nxt is not None and nxt.kind != close_kind:
            if nxt.kind == 'COMMA':
                self.advance()
            while True:
                comps.append(self._parse_cost_comp())
                sep = self.peek()
                if sep is not None and sep.kind == 'COMMA':
                    self.advance()
                    continue
                break
        self.expect(close_kind)
        return self.builder.build_cost_spec(lineno, comps, is_total)

    def _parse_cost_comp(self) -> Any:
        tok = self.peek()
        if tok is None:
            raise _ParseSyntaxError(1, 'syntax error, unexpected $end')
        if tok.kind == 'DATE':
            return self.advance().value
        if tok.kind == 'STRING':
            return self.advance().value
        if tok.kind == 'ASTERISK':
            self.advance()
            return MERGE_COST
        if tok.kind == 'HASH':
            self.advance()
            return self._parse_compound_after_hash(MISSING, None)
        if tok.kind in {'NUMBER', 'PLUS', 'MINUS', 'LPAREN'}:
            num_per, raw_per = self._parse_number_expr()
            nxt = self.peek()
            if nxt is not None and nxt.kind == 'HASH':
                self.advance()
                return self._parse_compound_after_hash(num_per, raw_per)
            if nxt is not None and nxt.kind in _CURRENCY_KINDS:
                cur = self.advance().value
                self.builder.dc_update(num_per, cur, raw_per)
                return CompoundAmount(num_per, None, cur)
            return CompoundAmount(num_per, None, MISSING)
        if tok.kind in _CURRENCY_KINDS:
            cur = self.advance().value
            self.builder.commodities.add(cur)
            return CompoundAmount(MISSING, None, cur)
        raise _ParseSyntaxError(tok.lineno, f'syntax error, unexpected {tok.kind}')

    def _parse_compound_after_hash(
        self,
        num_per: Decimal | type[MISSING],
        raw_per: str | None,
    ) -> CompoundAmount:
        nxt = self.peek()
        num_total: Decimal | type[MISSING] = MISSING
        raw_total: str | None = None
        if nxt is not None and nxt.kind in {'NUMBER', 'PLUS', 'MINUS', 'LPAREN'}:
            num_total, raw_total = self._parse_number_expr()
        cur_tok = self.peek()
        cur: str | type[MISSING] = MISSING
        if cur_tok is not None and cur_tok.kind in _CURRENCY_KINDS:
            cur = self.advance().value
            self.builder.dc_update(num_per, cur, raw_per)
            self.builder.dc_update(num_total, cur, raw_total)
        return CompoundAmount(num_per, num_total, cur)


def _advance_quote_state(line: str, in_str: bool) -> bool:
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if in_str:
            if ch == '\\':
                i += 2
                continue
            if ch == '"':
                in_str = False
        elif ch == ';':
            break
        elif ch == '"':
            in_str = True
        i += 1
    return in_str


def _next_is_indented(lines: list[str], next_idx: int, total: int) -> bool:
    if next_idx >= total:
        return False
    nxt = lines[next_idx]
    return bool(nxt) and nxt[0] in {' ', '\t'} and bool(nxt.strip())


def parse_string(
    string: str,
    filename: str | None = None,
    dedent: bool = False,
) -> tuple[list[RawDirective], list[LedgerError], Options]:
    if dedent:
        string = textwrap.dedent(string)
    fname = filename if filename is not None else '<string>'
    builder = _Builder(fname)
    lines = string.splitlines()
    ends_with_nl = string.endswith(('\n', '\r'))
    total = len(lines)
    idx = 0

    while idx < total:
        line = lines[idx]
        if not line:
            idx += 1
            continue
        ch0 = line[0]
        if ch0 in _IGNORED_COL0:
            idx += 1
            continue
        if ch0 in {' ', '\t'} and not line.strip():
            idx += 1
            continue

        lineno = idx + 1

        if ch0.isdigit():
            m = _FAST_PRICE_RE.match(line)
            if m is not None and not _next_is_indented(lines, idx + 1, total):
                d = builder.parse_date_fast(m.group(1))
                if d is not None:
                    cur = m.group(2)
                    num_str = m.group(3)
                    quote_cur = m.group(4)
                    builder.commodities.add(cur)
                    builder.commodities.add(quote_cur)
                    builder.dcontext.update_raw(num_str, quote_cur)
                    builder.entries.append(
                        Price(
                            new_metadata(fname, lineno),
                            d,
                            cur,
                            Amount(Decimal(num_str), quote_cur),
                        ),
                    )
                    idx += 1
                    continue

            m = _FAST_TXN_RE.match(line)
            if m is not None:
                d = builder.parse_date_fast(m.group(1))
                if d is not None:
                    flag = m.group(2)
                    s1 = m.group(3)
                    s2 = m.group(4)
                    payee: str | None = s1 if s2 is not None else None
                    narration: str = s2 if s2 is not None else s1
                    end_idx, txn = _try_fast_transaction(
                        lines, idx, total, lineno, d, flag, payee, narration, builder,
                    )
                    if txn is not None:
                        builder.entries.append(txn)
                        idx = end_idx
                        continue

            m = _FAST_OPEN_RE.match(line)
            if m is not None and not _next_is_indented(lines, idx + 1, total):
                d = builder.parse_date_fast(m.group(1))
                if d is not None:
                    acct = builder.check_account(lineno, m.group(2))
                    curs_str = m.group(3)
                    curs = curs_str.split(',') if curs_str else None
                    builder.entries.append(
                        Open(new_metadata(fname, lineno), d, acct, curs, None),
                    )
                    idx += 1
                    continue

            m = _FAST_BALANCE_RE.match(line)
            if m is not None and not _next_is_indented(lines, idx + 1, total):
                d = builder.parse_date_fast(m.group(1))
                if d is not None:
                    acct = builder.check_account(lineno, m.group(2))
                    num_str = m.group(3)
                    cur = m.group(4)
                    builder.commodities.add(cur)
                    builder.dcontext.update_raw(num_str, cur)
                    builder.entries.append(
                        Balance(
                            new_metadata(fname, lineno),
                            d,
                            acct,
                            Amount(Decimal(num_str), cur),
                            None,
                            None,
                        ),
                    )
                    idx += 1
                    continue

        block_start = idx
        in_multiline = _advance_quote_state(line, False)
        idx += 1
        while in_multiline and idx < total:
            in_multiline = _advance_quote_state(lines[idx], True)
            idx += 1
        while idx < total:
            nxt = lines[idx]
            if not nxt or nxt[0] not in {' ', '\t'} or not nxt.strip():
                break
            in_multiline = _advance_quote_state(nxt, False)
            idx += 1
            while in_multiline and idx < total:
                in_multiline = _advance_quote_state(lines[idx], True)
                idx += 1

        suffix = '\n' if idx < total or ends_with_nl else ''
        chunk = '\n'.join(lines[block_start:idx]) + suffix
        long_max = builder.options['long_string_maxlines']
        max_lines = long_max if isinstance(long_max, int) else 64
        tokens = list(
            lex_string(
                chunk,
                filename=fname,
                errors=builder.errors,
                long_string_maxlines=max_lines,
                start_lineno=block_start + 1,
            ),
        )
        _TokenParser(tokens, builder).parse_all()

    return builder.finalize()


def _try_fast_transaction(
    lines: list[str],
    header_idx: int,
    total: int,
    header_lineno: int,
    txn_date: datetime.date,
    flag: str,
    payee: str | None,
    narration: str,
    builder: _Builder,
) -> tuple[int, Transaction | RawTransaction | None]:
    fname = builder.filename
    idx = header_idx + 1
    postings: list[AnyPosting] = []
    explicit_meta: Meta = {}
    has_raw = False
    last_posting: AnyPosting | None = None
    dc_updates: list[tuple[str, str]] = []
    accounts = builder.accounts
    valid_roots = builder.valid_roots
    new_accounts: list[str] = []

    while idx < total:
        line = lines[idx]
        if not line:
            break
        ch0 = line[0]
        if ch0 not in {' ', '\t'}:
            break
        stripped = line.lstrip(' \t')
        if not stripped:
            break
        if stripped[0] == ';':
            idx += 1
            continue

        line_no = idx + 1
        m = _FAST_POSTING_RE.match(line)
        if m is not None:
            acct_raw = m.group(1)
            acct = accounts.get(acct_raw)
            if acct is None:
                if acct_raw[:acct_raw.find(':')] not in valid_roots:
                    return header_idx, None
                acct = acct_raw
                new_accounts.append(acct)
            num_str = m.group(2)
            cur = m.group(3)
            dc_updates.append((num_str, cur))
            p: AnyPosting = Posting(
                acct,
                Amount(Decimal(num_str), cur),
                None,
                None,
                None,
                {'filename': fname, 'lineno': line_no},
            )
            postings.append(p)
            last_posting = p
            idx += 1
            continue

        m = _FAST_COST_POSTING_RE.match(line)
        if m is not None:
            acct_raw = m.group(1)
            acct = accounts.get(acct_raw)
            if acct is None:
                if acct_raw[:acct_raw.find(':')] not in valid_roots:
                    return header_idx, None
                acct = acct_raw
                new_accounts.append(acct)
            num_str = m.group(2)
            cur = m.group(3)
            cost_num_str = m.group(4)
            cost_cur = m.group(5)
            cost_date_str = m.group(6)
            price_num_str = m.group(7)
            price_cur = m.group(8)
            cost_date: datetime.date | None = None
            if cost_date_str is not None:
                cost_date = builder.parse_date_fast(cost_date_str)
                if cost_date is None:
                    return header_idx, None
            if price_cur is not None and price_cur != cost_cur:
                return header_idx, None
            dc_updates.extend(((num_str, cur), (cost_num_str, cost_cur)))
            price_amt: Amount | None = None
            if price_num_str is not None and price_cur is not None:
                dc_updates.append((price_num_str, price_cur))
                price_amt = Amount(Decimal(price_num_str), price_cur)
            has_raw = True
            p = RawPosting(
                acct,
                Amount(Decimal(num_str), cur),
                CostSpec(
                    Decimal(cost_num_str), None, cost_cur, cost_date, None, False,
                ),
                price_amt,
                None,
                {'filename': fname, 'lineno': line_no},
            )
            postings.append(p)
            last_posting = p
            idx += 1
            continue

        m = _FAST_META_RE.match(line)
        if m is not None:
            key = m.group(1)
            str_val = m.group(2)
            num_val = m.group(3)
            val: Any = (
                str_val
                if str_val is not None
                else (Decimal(num_val) if num_val is not None else None)
            )
            if last_posting is None:
                if key in explicit_meta:
                    return header_idx, None
                explicit_meta[key] = val
            else:
                if last_posting.meta is None or key in last_posting.meta:
                    return header_idx, None
                last_posting.meta[key] = val
            idx += 1
            continue

        return header_idx, None

    if new_accounts:
        for acct in new_accounts:
            accounts[acct] = acct
    dc_update_raw = builder.dcontext.update_raw
    commodities = builder.commodities
    for num_str, cur in dc_updates:
        commodities.add(cur)
        dc_update_raw(num_str, cur)

    meta: Meta = {'filename': fname, 'lineno': header_lineno}
    if builder.meta:
        for k, vlist in builder.meta.items():
            meta[k] = vlist[-1]
    if explicit_meta:
        meta.update(explicit_meta)
    tags = frozenset(builder.tags) if builder.tags else EMPTY_SET

    if not has_raw:
        typed_postings: list[Posting] = [
            p for p in postings if isinstance(p, Posting)
        ]
        return idx, Transaction(
            meta, txn_date, flag, payee, narration, tags, EMPTY_SET, typed_postings,
        )
    return idx, RawTransaction(
        meta, txn_date, flag, payee, narration, tags, EMPTY_SET, postings,
    )


def parse_file(
    filename: str | Path,
    encoding: str | None = None,
) -> tuple[list[RawDirective], list[LedgerError], Options]:
    path_str = str(filename)
    text = Path(path_str).read_text(encoding=encoding or 'utf-8')
    return parse_string(text, filename=path_str)
