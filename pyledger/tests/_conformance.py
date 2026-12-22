import io
import json
import re
import subprocess  # ruff: ignore[suspicious-subprocess-import]
import sys
import tempfile
import textwrap
from pathlib import Path
from typing import Any, NamedTuple

from beancount import loader as bc_loader
from beancount.ops import validation as bc_validation
from beancount.parser import printer as bc_printer

from .. import loader as pl_loader
from ..check import run_check
from ..ops import validation as pl_validation
from ..types import (
    Balance,
    Close,
    Commodity,
    Custom,
    Document,
    Event,
    Note,
    Open,
    Pad,
    Price,
    Query,
    Transaction,
)

_ANSI_ESCAPE_RE = re.compile(r'\x1b\[[0-9;]*[A-Za-z]')
_EXPECTING_RE = re.compile(r', expecting .*$')
_ONECOMMODITY_RE = re.compile(
    r"^(More than one (?:cost )?currency in account '[^']+': )(.+)$",
)
_VALID_OPTIONS_RE = re.compile(r'^(.*; valid options: )(.+)$')


class NormalizedError(NamedTuple):
    error_type: str
    filename: str | None
    lineno: int | None
    message: str


def normalize_amount(amt: Any) -> tuple[Any, ...] | None:
    if amt is None:
        return None
    exp = amt.number.as_tuple().exponent if hasattr(amt.number, 'as_tuple') else None
    return (amt.number, exp, amt.currency)


def normalize_cost(cost: Any) -> tuple[Any, ...] | None:
    if cost is None:
        return None
    exp = cost.number.as_tuple().exponent if hasattr(cost.number, 'as_tuple') else None
    return (cost.number, exp, cost.currency, cost.date, cost.label)


def normalize_entry(entry: Any) -> tuple[Any, ...]:
    cls_name = type(entry).__name__
    if isinstance(entry, Transaction) or cls_name == 'Transaction':
        postings = tuple(
            (
                p.account,
                normalize_amount(p.units),
                normalize_cost(p.cost),
                normalize_amount(p.price),
                p.flag,
            )
            for p in entry.postings
        )
        return (
            'Transaction',
            entry.date,
            entry.flag,
            entry.payee,
            entry.narration,
            frozenset(entry.tags),
            frozenset(entry.links),
            postings,
        )
    if isinstance(entry, Open) or cls_name == 'Open':
        return (
            'Open',
            entry.date,
            entry.account,
            tuple(entry.currencies) if entry.currencies else None,
            entry.booking.name if entry.booking else None,
        )
    if isinstance(entry, Close) or cls_name == 'Close':
        return ('Close', entry.date, entry.account)
    if isinstance(entry, Balance) or cls_name == 'Balance':
        return (
            'Balance',
            entry.date,
            entry.account,
            normalize_amount(entry.amount),
            entry.tolerance,
            normalize_amount(entry.diff_amount),
        )
    if isinstance(entry, Pad) or cls_name == 'Pad':
        return ('Pad', entry.date, entry.account, entry.source_account)
    if isinstance(entry, Commodity) or cls_name == 'Commodity':
        return ('Commodity', entry.date, entry.currency)
    if isinstance(entry, Price) or cls_name == 'Price':
        return ('Price', entry.date, entry.currency, normalize_amount(entry.amount))
    if isinstance(entry, Note) or cls_name == 'Note':
        return (
            'Note',
            entry.date,
            entry.account,
            entry.comment,
            frozenset(entry.tags or ()),
            frozenset(entry.links or ()),
        )
    if isinstance(entry, Event) or cls_name == 'Event':
        return ('Event', entry.date, entry.type, entry.description)
    if isinstance(entry, Query) or cls_name == 'Query':
        return ('Query', entry.date, entry.name, entry.query_string)
    if isinstance(entry, Document) or cls_name == 'Document':
        return ('Document', entry.date, entry.account, entry.filename)
    if isinstance(entry, Custom) or cls_name == 'Custom':
        return (
            'Custom',
            entry.date,
            entry.type,
            tuple(
                normalize_amount(v.value)
                if type(v.value).__name__ == 'Amount'
                else v.value
                for v in entry.values
            ),
        )
    return (cls_name, entry.date)


def _normalize_message(
    message: str,
    *,
    strip_syntax_expecting: bool = False,
    strip_import_tb: bool = False,
    normalize_set_currencies: bool = False,
) -> str:
    msg = message
    if strip_syntax_expecting:
        msg = _EXPECTING_RE.sub('', msg)
    if strip_import_tb and msg.startswith('Error importing '):
        lines = [line.strip() for line in msg.splitlines() if line.strip()]
        header = lines[0].split(':', 2)[:2]
        tail = lines[-1] if len(lines) > 1 else ''
        msg = f'{":".join(header)}|{tail}'
    if normalize_set_currencies:
        match = _ONECOMMODITY_RE.match(msg)
        if match is not None:
            curs = ','.join(sorted(match.group(2).split(',')))
            msg = f'{match.group(1)}{curs}'
        opt_match = _VALID_OPTIONS_RE.match(msg)
        if opt_match is not None:
            opts = ', '.join(sorted(opt_match.group(2).split(', ')))
            msg = f'{opt_match.group(1)}{opts}'
    return msg


def normalize_error(
    error: Any,
    *,
    strip_syntax_expecting: bool = False,
    strip_import_tb: bool = False,
    normalize_set_currencies: bool = False,
) -> NormalizedError:
    meta = error.source or {}
    return NormalizedError(
        error_type=type(error).__name__,
        filename=meta.get('filename'),
        lineno=meta.get('lineno'),
        message=_normalize_message(
            error.message,
            strip_syntax_expecting=strip_syntax_expecting,
            strip_import_tb=strip_import_tb,
            normalize_set_currencies=normalize_set_currencies,
        ),
    )


def _strip_import_traceback_blocks(stderr: str) -> str:
    blocks = stderr.split('\n\n')
    out: list[str] = []
    for block in blocks:
        if (
            'Error importing "' in block
            and 'Traceback (most recent call last):' in block
        ):
            lines = [line.strip() for line in block.splitlines() if line.strip()]
            first = lines[0].split('Traceback', 1)[0].strip()
            last = lines[-1] if len(lines) > 1 else ''
            out.append(f'{first} {last}')
        else:
            out.append(block)
    return '\n\n'.join(out)


def _bc_error_to_json(error: Any) -> dict[str, object]:
    meta = error.source or {}
    return {
        'message': error.message,
        'filename': meta.get('filename'),
        'lineno': meta.get('lineno'),
    }


def _load_beancount_file(
    path: Path,
    *,
    auto: bool = False,
) -> tuple[list[Any], list[Any], dict[str, Any]]:
    if not auto:
        return bc_loader.load_file(
            str(path),
            extra_validations=bc_validation.HARDCORE_VALIDATIONS,
        )
    old_plugins = bc_loader.PLUGINS_AUTO[:]
    try:
        bc_loader.PLUGINS_AUTO.extend(bc_loader.DEFAULT_PLUGINS_AUTO)
        return bc_loader.load_file(
            str(path),
            extra_validations=bc_validation.HARDCORE_VALIDATIONS,
        )
    finally:
        bc_loader.PLUGINS_AUTO[:] = old_plugins


def assert_bean_check_file_conformance(
    ledger_path: Path,
    *,
    auto: bool = False,
    expect_valid: bool | None = None,
    unordered_errors: bool = False,
    unordered_entries: bool = False,
    strip_syntax_expecting: bool = False,
    strip_import_tb: bool = False,
    normalize_set_currencies: bool = False,
    check_exact_stderr: bool = True,
) -> tuple[list[Any], list[Any]]:
    extra_plugins = pl_loader.DEFAULT_PLUGINS_AUTO if auto else None
    pl_entries, pl_errors, _ = pl_loader.load_file(
        ledger_path,
        extra_validations=pl_validation.HARDCORE_VALIDATIONS,
        extra_plugins=extra_plugins,
    )
    bc_entries, bc_errors, _ = _load_beancount_file(ledger_path, auto=auto)

    pl_norm_entries = [normalize_entry(e) for e in pl_entries]
    bc_norm_entries = [normalize_entry(e) for e in bc_entries]
    if unordered_entries:
        assert sorted(pl_norm_entries, key=repr) == sorted(bc_norm_entries, key=repr)
    else:
        assert pl_norm_entries == bc_norm_entries

    pl_norm_errors = [
        normalize_error(
            e,
            strip_syntax_expecting=strip_syntax_expecting,
            strip_import_tb=strip_import_tb,
            normalize_set_currencies=normalize_set_currencies,
        )
        for e in pl_errors
    ]
    bc_norm_errors = [
        normalize_error(
            e,
            strip_syntax_expecting=strip_syntax_expecting,
            strip_import_tb=strip_import_tb,
            normalize_set_currencies=normalize_set_currencies,
        )
        for e in bc_errors
    ]
    if unordered_errors:
        assert sorted(pl_norm_errors) == sorted(bc_norm_errors)
    else:
        assert pl_norm_errors == bc_norm_errors

    pl_stdout = io.StringIO()
    pl_stderr = io.StringIO()
    pl_rc = run_check(ledger_path, auto=auto, stdout=pl_stdout, stderr=pl_stderr)
    bc_rc = 1 if bc_errors else 0
    assert pl_rc == bc_rc
    if expect_valid is not None:
        assert (pl_rc == 0) == expect_valid
    assert not pl_stdout.getvalue()
    assert not _ANSI_ESCAPE_RE.search(pl_stderr.getvalue())

    bc_stderr_io = io.StringIO()
    if bc_errors:
        bc_printer.print_errors(bc_errors, file=bc_stderr_io)
    bc_stderr = bc_stderr_io.getvalue()

    if (
        check_exact_stderr
        and not unordered_errors
        and not strip_syntax_expecting
        and not normalize_set_currencies
    ):
        pl_err_str = pl_stderr.getvalue()
        bc_err_str = bc_stderr
        if 'MISSING' in bc_err_str or 'MISSING' in pl_err_str:
            pl_err_str = re.sub(
                r' +',
                ' ',
                pl_err_str.replace('pyledger.number.MISSING', 'MISSING'),
            )
            bc_err_str = re.sub(
                r' +',
                ' ',
                bc_err_str.replace('beancount.core.number.MISSING', 'MISSING'),
            )
        if strip_import_tb:
            assert _strip_import_traceback_blocks(
                pl_err_str,
            ) == _strip_import_traceback_blocks(bc_err_str)
        else:
            assert pl_err_str == bc_err_str

    pl_json_out = io.StringIO()
    pl_json_err = io.StringIO()
    pl_json_rc = run_check(
        ledger_path,
        auto=auto,
        json_output=True,
        stdout=pl_json_out,
        stderr=pl_json_err,
    )
    assert pl_json_rc == bc_rc
    assert not pl_json_err.getvalue()
    pl_payload = json.loads(pl_json_out.getvalue())
    bc_payload = {'errors': [_bc_error_to_json(e) for e in bc_errors]}
    if (
        not unordered_errors
        and not strip_syntax_expecting
        and not strip_import_tb
        and not normalize_set_currencies
    ):
        assert pl_payload == bc_payload
    else:
        assert len(pl_payload['errors']) == len(bc_payload['errors'])

    return pl_entries, pl_errors


def assert_bean_check_conformance(
    ledger_text: str,
    *,
    auto: bool = False,
    expect_valid: bool | None = None,
    unordered_errors: bool = False,
    unordered_entries: bool = False,
    strip_syntax_expecting: bool = False,
    strip_import_tb: bool = False,
    normalize_set_currencies: bool = False,
    check_exact_stderr: bool = True,
    dedent: bool = True,
) -> tuple[list[Any], list[Any]]:
    src = textwrap.dedent(ledger_text) if dedent else ledger_text
    with tempfile.TemporaryDirectory() as tmpdir:
        ledger_path = Path(tmpdir) / 'ledger.beancount'
        ledger_path.write_text(src)
        return assert_bean_check_file_conformance(
            ledger_path,
            auto=auto,
            expect_valid=expect_valid,
            unordered_errors=unordered_errors,
            unordered_entries=unordered_entries,
            strip_syntax_expecting=strip_syntax_expecting,
            strip_import_tb=strip_import_tb,
            normalize_set_currencies=normalize_set_currencies,
            check_exact_stderr=check_exact_stderr,
        )


def assert_bean_check_cli_matches_upstream(
    ledger_path: Path | str,
    *,
    extra_args: tuple[str, ...] = (),
    expect_valid: bool | None = None,
    strip_import_tb: bool = False,
) -> subprocess.CompletedProcess[str]:
    pl_proc = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
        [sys.executable, '-m', 'pyledger.check', *extra_args, str(ledger_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    bc_proc = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
        [
            sys.executable,
            '-m',
            'beancount.scripts.check',
            *extra_args,
            str(ledger_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert pl_proc.returncode == bc_proc.returncode
    if expect_valid is not None:
        assert (pl_proc.returncode == 0) == expect_valid
    assert not _ANSI_ESCAPE_RE.search(pl_proc.stdout)
    assert not _ANSI_ESCAPE_RE.search(pl_proc.stderr)
    if '--json' in extra_args and strip_import_tb:
        pl_data = json.loads(pl_proc.stdout)
        bc_data = json.loads(bc_proc.stdout)
        assert len(pl_data['errors']) == len(bc_data['errors'])
        for pl_err, bc_err in zip(pl_data['errors'], bc_data['errors'], strict=True):
            assert pl_err['filename'] == bc_err['filename']
            assert pl_err['lineno'] == bc_err['lineno']
            assert _normalize_message(
                pl_err['message'], strip_import_tb=True,
            ) == _normalize_message(bc_err['message'], strip_import_tb=True)
    else:
        assert pl_proc.stdout == bc_proc.stdout
    if strip_import_tb:
        assert _strip_import_traceback_blocks(
            pl_proc.stderr,
        ) == _strip_import_traceback_blocks(bc_proc.stderr)
    else:
        assert pl_proc.stderr == bc_proc.stderr
    return pl_proc
