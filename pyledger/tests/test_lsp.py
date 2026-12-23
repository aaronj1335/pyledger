import datetime
import io
import string
import subprocess  # ruff: ignore[suspicious-subprocess-import]
import sys
import tempfile
from pathlib import Path
from typing import Any

from beancount import loader as bc_loader
from beancount.ops import validation as bc_validation

from ..lsp.analysis import (
    SEMANTIC_TOKEN_TYPES,
    analyze_ledger,
    complete_at,
    semantic_tokens_full,
)
from ..lsp.protocol import (
    CompletionItemKind,
    CompletionItemTag,
    DiagnosticSeverity,
    ErrorCodes,
    LspPosition,
    SymbolKind,
    apply_content_changes,
    lsp_col_to_str,
    path_to_uri,
    read_message,
    str_col_to_lsp,
    uri_to_path,
    write_message,
)
from ..lsp.server import LanguageServer
from ..lsp.symbols import extract_document_symbols

_MAIN_FIXTURE = '''\
option "title" "Test ledger"
option "operating_currency" "USD"
* Assets
** Cash
2026-01-01 open Assets:Cash USD
** Bank
2026-01-01 open Assets:Bank USD
*** Checking
2026-01-02 * "Opening balance"
  Assets:Bank  100.00 USD
  Equity:Opening

** Vanguard
2026-01-01 open Assets:Vanguard:IRA
2026-01-03 * "Buy fund"
  Assets:Vanguard:IRA 10.673 VFIFXG {127.64 USD}
  Equity:Opening

* Statements
** 2026-01 statement
2026-01-31 balance Assets:Bank 100.00 USD

* Expenses
2026-01-01 open Expenses:Food USD
2026-01-01 open Equity:Opening
; 0.1 + 0.2
'''


def _init_server(
    root_dir: Path,
    root_file: Path | None = None,
    *,
    position_encodings: list[str] | None = None,
    hierarchical_symbols: bool = True,
) -> tuple[LanguageServer, list[dict[str, Any]], dict[str, Any]]:
    notifications: list[dict[str, Any]] = []
    server = LanguageServer(send=lambda msg: notifications.append(dict(msg)))
    caps: dict[str, Any] = {
        'textDocument': {
            'documentSymbol': {
                'hierarchicalDocumentSymbolSupport': hierarchical_symbols,
            },
        },
    }
    if position_encodings is not None:
        caps['general'] = {'positionEncodings': position_encodings}
    params: dict[str, Any] = {
        'processId': None,
        'rootUri': path_to_uri(root_dir),
        'capabilities': caps,
        'initializationOptions': (
            {'root_file': str(root_file)} if root_file is not None else {}
        ),
    }
    resp = server.handle_message({
        'jsonrpc': '2.0',
        'id': 1,
        'method': 'initialize',
        'params': params,
    })
    assert resp is not None
    assert 'result' in resp
    server.handle_message({
        'jsonrpc': '2.0',
        'method': 'initialized',
        'params': {},
    })
    return server, notifications, resp['result']


def _latest_diagnostics(
    notifications: list[dict[str, Any]],
    uri: str,
) -> list[dict[str, Any]]:
    latest: list[dict[str, Any]] = []
    for note in notifications:
        if note.get('method') != 'textDocument/publishDiagnostics':
            continue
        params = note.get('params', {})
        if params.get('uri') == uri:
            latest = list(params.get('diagnostics', []))
    return latest


def _decode_semantic_tokens(data: list[int]) -> list[tuple[int, int, int, str]]:
    tokens: list[tuple[int, int, int, str]] = []
    line = 0
    col = 0
    for idx in range(0, len(data), 5):
        delta_line, delta_start, length, tok_type, _mods = data[idx:idx + 5]
        line += delta_line
        col = col + delta_start if delta_line == 0 else delta_start
        tokens.append((line, col, length, SEMANTIC_TOKEN_TYPES[tok_type]))
    return tokens


def test_protocol_framing_uri_and_encoding() -> None:
    buf = io.BytesIO()
    payload = {'jsonrpc': '2.0', 'id': 1, 'result': {'msg': 'café € 😀'}}
    write_message(buf, payload)
    buf.seek(0)
    assert read_message(buf) == payload
    assert read_message(buf) is None

    raw = (
        b'content-type: application/vscode-jsonrpc; charset=utf-8\r\n'
        b'CONTENT-LENGTH: 15\r\n\r\n'
        b'{"method":"hi"}'
    )
    assert read_message(io.BytesIO(raw)) == {'method': 'hi'}

    sample_path = Path('/ledger/dir with spaces/a%20b.beancount')
    uri = path_to_uri(sample_path)
    assert uri.startswith('file:///')
    assert uri_to_path(uri) == str(sample_path)
    assert uri_to_path('untitled:scratch') is None

    line = 'a€😀b'
    assert str_col_to_lsp(line, 2, 'utf-8') == 4
    assert str_col_to_lsp(line, 3, 'utf-8') == 8
    assert lsp_col_to_str(line, 4, 'utf-8') == 2
    assert lsp_col_to_str(line, 8, 'utf-8') == 3

    assert str_col_to_lsp(line, 2, 'utf-16') == 2
    assert str_col_to_lsp(line, 3, 'utf-16') == 4
    assert lsp_col_to_str(line, 4, 'utf-16') == 3


def test_incremental_content_changes() -> None:
    text = (
        '2026-01-01 open Assets:Cash\n\n'
        '2026-01-02 * "Lunch"\n'
        '  Assets:Cash -10 USD\n'
    )
    updated = apply_content_changes(
        text,
        [
            {
                'range': {
                    'start': {'line': 3, 'character': 23},
                    'end': {'line': 3, 'character': 23},
                },
                'text': '\n  Expenses:Food 10 USD',
            },
            {
                'range': {
                    'start': {'line': 2, 'character': 14},
                    'end': {'line': 2, 'character': 19},
                },
                'text': 'Dinner',
            },
        ],
        'utf-8',
    )
    assert '2026-01-02 * "Dinner"' in updated
    assert '  Expenses:Food 10 USD\n' in updated

    replaced = apply_content_changes(updated, [{'text': 'fresh\n'}], 'utf-8')
    assert replaced == 'fresh\n'


def test_document_symbols_match_aaro_nvim_outline() -> None:
    symbols = extract_document_symbols(_MAIN_FIXTURE, encoding='utf-8')

    def shape(items: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
        return [
            (
                s['name'],
                s['kind'],
                s['range']['start']['line'],
                s['range']['end']['line'],
                shape(s['children']),
            )
            for s in items
        ]

    assert shape(symbols) == [
        (
            'Assets',
            int(SymbolKind.CLASS),
            2,
            17,
            [
                ('Cash', int(SymbolKind.FUNCTION), 3, 4, []),
                (
                    'Bank',
                    int(SymbolKind.FUNCTION),
                    5,
                    11,
                    [('Checking', int(SymbolKind.FUNCTION), 7, 11, [])],
                ),
                ('Vanguard', int(SymbolKind.FUNCTION), 12, 17, []),
            ],
        ),
        (
            'Statements',
            int(SymbolKind.CONSTANT),
            18,
            21,
            [('2026-01 statement', int(SymbolKind.CONSTANT), 19, 21, [])],
        ),
        ('Expenses', int(SymbolKind.CLASS), 22, 25, []),
    ]
    assert symbols[0]['selectionRange'] == {
        'start': {'line': 2, 'character': 2},
        'end': {'line': 2, 'character': 8},
    }
    assert symbols[0]['children'][0]['range']['end'] == {
        'line': 4,
        'character': 31,
    }


def test_document_symbols_flat_and_workspace_symbols() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        base = Path(tmpdir)
        ledger = base / 'main.beancount'
        ledger.write_text(_MAIN_FIXTURE)
        uri = path_to_uri(ledger)

        server, _notes, _init = _init_server(
            base, ledger, position_encodings=['utf-8'], hierarchical_symbols=False,
        )
        server.handle_message({
            'jsonrpc': '2.0',
            'method': 'textDocument/didOpen',
            'params': {
                'textDocument': {
                    'uri': uri,
                    'languageId': 'beancount',
                    'version': 1,
                    'text': _MAIN_FIXTURE,
                },
            },
        })
        resp = server.handle_message({
            'jsonrpc': '2.0',
            'id': 2,
            'method': 'textDocument/documentSymbol',
            'params': {'textDocument': {'uri': uri}},
        })
        assert resp is not None
        flat = resp['result']
        names = [s['name'] for s in flat]
        assert names == [
            'Assets',
            'Cash',
            'Bank',
            'Checking',
            'Vanguard',
            'Statements',
            '2026-01 statement',
            'Expenses',
        ]
        assert flat[1]['containerName'] == 'Assets'
        assert flat[3]['containerName'] == 'Bank'
        assert flat[3]['location']['uri'] == uri

        ws_resp = server.handle_message({
            'jsonrpc': '2.0',
            'id': 3,
            'method': 'workspace/symbol',
            'params': {'query': 'vanguard'},
        })
        assert ws_resp is not None
        ws_names = [s['name'] for s in ws_resp['result']]
        assert 'Vanguard' in ws_names
        assert 'Assets:Vanguard:IRA' in ws_names


def test_diagnostics_match_upstream_beancount_check() -> None:
    cases = [
        (
            'unknown_account.beancount',
            '''\
2026-01-01 open Assets:Cash USD

2026-01-02 * "Lunch"
  Assets:Cash  -10 USD
  Expenses:Food  10 USD
''',
        ),
        (
            'trades.beancount',
            '''\
2026-01-01 open Assets:Broker
2026-01-01 open Assets:Cash
2026-01-01 open Expenses:Food

2026-01-02 * "Buy"
  Assets:Broker   13.698 GOOG {100.00 USD}
  Assets:Cash    -1369.80 USD

2026-01-03 * "Lunch"
  Assets:Cash  -10 USD
  Expenses:Food  10 USD
  Expenses:Missing  1 USD
''',
        ),
        (
            'balance_and_close.beancount',
            '''\
2026-01-01 open Assets:Cash USD
2026-01-01 open Expenses:Food USD
2026-01-05 close Expenses:Food

2026-01-02 * "Coffee"
  Assets:Cash    -5 USD
  Expenses:Food   5 USD

2026-01-06 * "Late"
  Assets:Cash    -5 USD
  Expenses:Food   5 USD

2026-01-10 balance Assets:Cash  100 USD
''',
        ),
        (
            'currency_and_dup_open.beancount',
            '''\
2026-01-01 open Assets:Cash USD
2026-01-02 open Assets:Cash USD
2026-01-01 open Expenses:Food USD

2026-01-03 * "Euro coffee"
  Assets:Cash   -5 EUR
  Expenses:Food  5 EUR
''',
        ),
    ]

    with tempfile.TemporaryDirectory() as tmpdir:
        base = Path(tmpdir)
        for name, content in cases:
            ledger = base / name
            ledger.write_text(content)

            _bc_entries, bc_errors, _bc_opts = bc_loader.load_file(
                str(ledger),
                extra_validations=bc_validation.HARDCORE_VALIDATIONS,
            )
            bc_pairs = sorted(
                (max(0, (err.source.get('lineno') or 1) - 1), err.message)
                for err in bc_errors
            )

            snapshot = analyze_ledger(str(ledger), encoding='utf-8')
            lsp_diags = snapshot.diagnostics_by_file[str(ledger)]
            lsp_pairs = sorted(
                (d['range']['start']['line'], d['message']) for d in lsp_diags
            )
            assert lsp_pairs == bc_pairs, (name, lsp_pairs, bc_pairs)
            for diag in lsp_diags:
                assert diag['severity'] == int(DiagnosticSeverity.ERROR)
                assert diag['source'] == 'pyledger'
                assert 'inference' not in diag['source']


def test_diagnostics_live_update_clear_and_multi_file() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        base = Path(tmpdir)
        accounts_file = base / 'accounts.beancount'
        txns_file = base / 'txns.beancount'
        main_file = base / 'main.beancount'

        accounts_file.write_text('2026-01-01 open Assets:Cash USD\n')
        txns_file.write_text(
            '2026-01-02 * "Lunch"\n'
            '  Assets:Cash  -10 USD\n'
            '  Expenses:Food  10 USD\n',
        )
        main_file.write_text(
            'include "accounts.beancount"\ninclude "txns.beancount"\n',
        )

        server, notes, init_res = _init_server(
            base, main_file, position_encodings=['utf-8'],
        )
        assert 'diagnosticProvider' not in init_res['capabilities']
        assert init_res['capabilities']['positionEncoding'] == 'utf-8'

        txns_uri = path_to_uri(txns_file)
        accts_uri = path_to_uri(accounts_file)
        diags = _latest_diagnostics(notes, txns_uri)
        assert len(diags) == 1
        assert 'Expenses:Food' in diags[0]['message']
        assert diags[0]['range']['start']['line'] == 0

        server.handle_message({
            'jsonrpc': '2.0',
            'method': 'textDocument/didOpen',
            'params': {
                'textDocument': {
                    'uri': accts_uri,
                    'languageId': 'beancount',
                    'version': 1,
                    'text': accounts_file.read_text(),
                },
            },
        })
        server.handle_message({
            'jsonrpc': '2.0',
            'method': 'textDocument/didChange',
            'params': {
                'textDocument': {'uri': accts_uri, 'version': 2},
                'contentChanges': [
                    {
                        'text': (
                            '2026-01-01 open Assets:Cash USD\n'
                            '2026-01-01 open Expenses:Food USD\n'
                        ),
                    },
                ],
            },
        })
        assert _latest_diagnostics(notes, txns_uri) == []

        pull_resp = server.handle_message({
            'jsonrpc': '2.0',
            'id': 9,
            'method': 'textDocument/diagnostic',
            'params': {'textDocument': {'uri': txns_uri}},
        })
        assert pull_resp is not None
        assert pull_resp['result'] == {'kind': 'full', 'items': []}

        standalone = base / 'standalone_broken.beancount'
        standalone_text = (
            '2026-01-01 open Assets:Cash USD\n'
            '2026-01-02 * "Bad"\n'
            '  Assets:Cash -10 USD\n'
            '  Expenses:Missing 10 USD\n'
        )
        standalone.write_text(standalone_text)
        standalone_uri = path_to_uri(standalone)
        server.handle_message({
            'jsonrpc': '2.0',
            'method': 'textDocument/didOpen',
            'params': {
                'textDocument': {
                    'uri': standalone_uri,
                    'languageId': 'beancount',
                    'version': 1,
                    'text': standalone_text,
                },
            },
        })
        standalone_diags = _latest_diagnostics(notes, standalone_uri)
        assert any('Expenses:Missing' in d['message'] for d in standalone_diags)

        server.handle_message({
            'jsonrpc': '2.0',
            'method': 'textDocument/didClose',
            'params': {'textDocument': {'uri': standalone_uri}},
        })
        assert _latest_diagnostics(notes, standalone_uri) == []


def test_account_currency_and_tag_completion() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        base = Path(tmpdir)
        ledger = base / 'main.beancount'
        text = (
            '2020-01-01 open Assets:Vanguard:Cash USD\n'
            '2020-01-01 open Assets:Vanguard:VTI VTI\n'
            '2020-01-01 open Assets:OldBank USD\n'
            '2022-01-01 close Assets:OldBank\n'
            '2020-01-01 open Expenses:Food:Groceries USD\n'
            '2020-01-01 open Expenses:Food:DiningOut USD\n'
            '2020-01-01 open Equity:Opening USD\n'
            'pushtag #trip-2026\n'
            '\n'
            '2026-01-01 * "Invoice" #vacation ^inv-1\n'
            '  Assets:Vanguard:Cash  -10.00 USD\n'
            '  Expenses:Food:DiningOut  10.00 USD\n'
            '\n'
            '2026-01-02 * "Sample"\n'
            '  Assets:Vang\n'
            '  * Food\n'
            '  Assets:Vanguard:Cash  -100.00 U\n'
            '  ; Assets:Vang\n'
            '  note: "Assets:Vang"\n'
            '  avc\n'
            '2026-01-05 balance Assets:V\n'
            '2026-01-06 pad Assets:Vanguard:Cash Equity:O\n'
            '2026-01-07 * "Tagged" #tr\n'
            '2026-01-08 * "Linked" ^in\n'
        )
        ledger.write_text(text)
        uri = path_to_uri(ledger)
        server, _notes, _init = _init_server(
            base, ledger, position_encodings=['utf-8'],
        )
        server.handle_message({
            'jsonrpc': '2.0',
            'method': 'textDocument/didOpen',
            'params': {
                'textDocument': {
                    'uri': uri,
                    'languageId': 'beancount',
                    'version': 1,
                    'text': text,
                },
            },
        })

        def complete(line: int, character: int) -> list[dict[str, Any]]:
            resp = server.handle_message({
                'jsonrpc': '2.0',
                'id': 100 + line,
                'method': 'textDocument/completion',
                'params': {
                    'textDocument': {'uri': uri},
                    'position': {'line': line, 'character': character},
                },
            })
            assert resp is not None
            return list(resp['result']['items'])

        items = complete(14, 13)
        labels = [i['label'] for i in items]
        assert labels == ['Assets:Vanguard:Cash', 'Assets:Vanguard:VTI']
        assert items[0]['textEdit'] == {
            'range': {
                'start': {'line': 14, 'character': 2},
                'end': {'line': 14, 'character': 13},
            },
            'newText': 'Assets:Vanguard:Cash',
        }
        assert items[0]['detail'] == 'USD'

        flagged_items = complete(15, 8)
        assert [i['label'] for i in flagged_items] == [
            'Expenses:Food:DiningOut',
            'Expenses:Food:Groceries',
        ]
        assert flagged_items[0]['textEdit']['range'] == {
            'start': {'line': 15, 'character': 4},
            'end': {'line': 15, 'character': 8},
        }

        curr_items = complete(16, 33)
        assert [i['label'] for i in curr_items] == ['USD']

        assert complete(17, 15) == []
        assert complete(18, 15) == []

        fuzzy_items = complete(19, 5)
        assert fuzzy_items[0]['label'] == 'Assets:Vanguard:Cash'
        assert fuzzy_items[0]['textEdit']['range'] == {
            'start': {'line': 19, 'character': 2},
            'end': {'line': 19, 'character': 5},
        }

        bal_items = complete(20, 27)
        assert [i['label'] for i in bal_items] == [
            'Assets:Vanguard:Cash',
            'Assets:Vanguard:VTI',
        ]
        assert bal_items[0]['textEdit']['range'] == {
            'start': {'line': 20, 'character': 19},
            'end': {'line': 20, 'character': 27},
        }

        pad_items = complete(21, 44)
        assert [i['label'] for i in pad_items] == ['Equity:Opening']
        assert pad_items[0]['textEdit']['range'] == {
            'start': {'line': 21, 'character': 36},
            'end': {'line': 21, 'character': 44},
        }

        tag_items = complete(22, 25)
        tag_by_label = {i['label']: i for i in tag_items}
        assert '#trip-2026' in tag_by_label
        assert tag_by_label['#trip-2026']['textEdit']['range'] == {
            'start': {'line': 22, 'character': 22},
            'end': {'line': 22, 'character': 25},
        }

        link_items = complete(23, 25)
        assert '^inv-1' in [i['label'] for i in link_items]

        all_items = complete(14, 2)
        all_labels = [i['label'] for i in all_items]
        assert all_labels[-1] == 'Assets:OldBank'
        assert all_items[-1]['tags'] == [int(CompletionItemTag.DEPRECATED)]
        assert 'closed 2022-01-01' in all_items[-1]['detail']


def test_jump_to_definition_and_hover() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        base = Path(tmpdir)
        accounts_file = base / 'accounts.beancount'
        commodities_file = base / 'commodities.beancount'
        main_file = base / 'main.beancount'
        receipt_file = base / 'receipt.txt'

        receipt_file.write_text('receipt\n')
        accounts_file.write_text(
            '2020-01-01 open Assets:Cash USD\n'
            '2020-01-01 open Assets:Vanguard:VTI VTI "FIFO"\n',
        )
        commodities_file.write_text(
            '2020-01-01 commodity VTI\n'
            '  name: "Vanguard Total Stock Market ETF"\n',
        )
        main_text = (
            'include "accounts.beancount"\n'
            'include "commodities.beancount"\n'
            'pushtag #travel\n'
            '\n'
            '2026-01-02 * "Buy VTI" #travel\n'
            '  Assets:Vanguard:VTI  10 VTI {250.00 USD}\n'
            '  Assets:Cash       -2500.00 USD\n'
            '2026-01-03 document Assets:Cash "receipt.txt"\n'
        )
        main_file.write_text(main_text)

        server, _notes, _init = _init_server(
            base, main_file, position_encodings=['utf-8'],
        )
        main_uri = path_to_uri(main_file)
        server.handle_message({
            'jsonrpc': '2.0',
            'method': 'textDocument/didOpen',
            'params': {
                'textDocument': {
                    'uri': main_uri,
                    'languageId': 'beancount',
                    'version': 1,
                    'text': main_text,
                },
            },
        })

        def goto_def(line: int, character: int) -> Any:
            resp = server.handle_message({
                'jsonrpc': '2.0',
                'id': 200 + line,
                'method': 'textDocument/definition',
                'params': {
                    'textDocument': {'uri': main_uri},
                    'position': {'line': line, 'character': character},
                },
            })
            assert resp is not None
            return resp['result']

        inc_def = goto_def(0, 12)
        assert inc_def == {
            'uri': path_to_uri(accounts_file),
            'range': {
                'start': {'line': 0, 'character': 0},
                'end': {'line': 0, 'character': 0},
            },
        }

        acct_def = goto_def(5, 10)
        assert acct_def == {
            'uri': path_to_uri(accounts_file),
            'range': {
                'start': {'line': 1, 'character': 16},
                'end': {'line': 1, 'character': 35},
            },
        }

        comm_def = goto_def(5, 27)
        assert comm_def == {
            'uri': path_to_uri(commodities_file),
            'range': {
                'start': {'line': 0, 'character': 21},
                'end': {'line': 0, 'character': 24},
            },
        }

        tag_def = goto_def(4, 25)
        assert tag_def == {
            'uri': main_uri,
            'range': {
                'start': {'line': 2, 'character': 8},
                'end': {'line': 2, 'character': 15},
            },
        }

        doc_def = goto_def(7, 36)
        assert doc_def == {
            'uri': path_to_uri(receipt_file),
            'range': {
                'start': {'line': 0, 'character': 0},
                'end': {'line': 0, 'character': 0},
            },
        }

        hover_resp = server.handle_message({
            'jsonrpc': '2.0',
            'id': 300,
            'method': 'textDocument/hover',
            'params': {
                'textDocument': {'uri': main_uri},
                'position': {'line': 5, 'character': 10},
            },
        })
        assert hover_resp is not None
        hover_val = hover_resp['result']['contents']['value']
        assert 'Assets:Vanguard:VTI' in hover_val
        assert 'FIFO' in hover_val

        comm_hover = server.handle_message({
            'jsonrpc': '2.0',
            'id': 301,
            'method': 'textDocument/hover',
            'params': {
                'textDocument': {'uri': main_uri},
                'position': {'line': 5, 'character': 27},
            },
        })
        assert comm_hover is not None
        assert 'Vanguard Total Stock Market ETF' in (
            comm_hover['result']['contents']['value']
        )


def test_semantic_tokens_match_aaro_nvim_expectations() -> None:
    assert 'variable' not in SEMANTIC_TOKEN_TYPES
    data = semantic_tokens_full(_MAIN_FIXTURE, encoding='utf-8')
    tokens = _decode_semantic_tokens(data)

    line4_tokens = [
        (col, length, kind) for line, col, length, kind in tokens if line == 4
    ]
    assert (0, 10, 'number') in line4_tokens
    assert (11, 4, 'keyword') in line4_tokens
    assert (16, 11, 'type') in line4_tokens
    assert (28, 3, 'enumMember') in line4_tokens

    line2_tokens = [
        (col, length, kind) for line, col, length, kind in tokens if line == 2
    ]
    assert line2_tokens == [(0, 8, 'namespace')]

    line25_tokens = [
        (col, length, kind) for line, col, length, kind in tokens if line == 25
    ]
    assert line25_tokens == [(0, 11, 'comment')]


def test_stdio_subprocess_end_to_end() -> None:
    ver = subprocess.run(
        [sys.executable, '-m', 'pyledger.lsp', '--version'],
        capture_output=True,
        text=True,
        check=False,
    )
    assert ver.returncode == 0
    assert ver.stdout.strip()

    with tempfile.TemporaryDirectory() as tmpdir:
        base = Path(tmpdir)
        ledger = base / 'main.beancount'
        content = (
            '* Accounts\n'
            '2026-01-01 open Assets:Cash USD\n'
            '\n'
            '* Transactions\n'
            '2026-01-02 * "Lunch"\n'
            '  Assets:Cash  -10 USD\n'
            '  Expenses:Food  10 USD\n'
        )
        ledger.write_text(content)
        uri = path_to_uri(ledger)

        proc = subprocess.Popen(
            [sys.executable, '-m', 'pyledger.lsp', '--stdio'],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert proc.stdin is not None
        assert proc.stdout is not None

        def send(msg: dict[str, Any]) -> None:
            assert proc.stdin is not None
            write_message(proc.stdin, msg)

        def recv_until_id(req_id: int) -> tuple[dict[str, Any], list[dict[str, Any]]]:
            assert proc.stdout is not None
            notes: list[dict[str, Any]] = []
            while True:
                msg = read_message(proc.stdout)
                assert msg is not None
                if msg.get('id') == req_id:
                    return msg, notes
                notes.append(msg)

        try:
            send({
                'jsonrpc': '2.0',
                'id': 1,
                'method': 'initialize',
                'params': {
                    'processId': None,
                    'rootUri': path_to_uri(base),
                    'capabilities': {'general': {'positionEncodings': ['utf-8']}},
                    'initializationOptions': {'root_file': str(ledger)},
                },
            })
            init_msg, _ = recv_until_id(1)
            caps = init_msg['result']['capabilities']
            assert caps['positionEncoding'] == 'utf-8'
            assert caps['definitionProvider'] is True
            assert caps['documentSymbolProvider'] is True
            assert ':' in caps['completionProvider']['triggerCharacters']

            send({'jsonrpc': '2.0', 'method': 'initialized', 'params': {}})
            send({
                'jsonrpc': '2.0',
                'method': 'textDocument/didOpen',
                'params': {
                    'textDocument': {
                        'uri': uri,
                        'languageId': 'beancount',
                        'version': 1,
                        'text': content,
                    },
                },
            })
            send({
                'jsonrpc': '2.0',
                'id': 2,
                'method': 'textDocument/documentSymbol',
                'params': {'textDocument': {'uri': uri}},
            })
            sym_msg, notes = recv_until_id(2)
            assert [s['name'] for s in sym_msg['result']] == [
                'Accounts',
                'Transactions',
            ]
            diags = _latest_diagnostics(notes, uri)
            assert any('Expenses:Food' in d['message'] for d in diags)

            send({
                'jsonrpc': '2.0',
                'id': 3,
                'method': 'textDocument/definition',
                'params': {
                    'textDocument': {'uri': uri},
                    'position': {'line': 5, 'character': 5},
                },
            })
            def_msg, _ = recv_until_id(3)
            assert def_msg['result']['uri'] == uri
            assert def_msg['result']['range']['start']['line'] == 1

            send({
                'jsonrpc': '2.0',
                'id': 4,
                'method': 'textDocument/completion',
                'params': {
                    'textDocument': {'uri': uri},
                    'position': {'line': 5, 'character': 9},
                },
            })
            comp_msg, _ = recv_until_id(4)
            assert [i['label'] for i in comp_msg['result']['items']] == ['Assets:Cash']

            send({
                'jsonrpc': '2.0',
                'id': 5,
                'method': 'unknown/method',
                'params': {},
            })
            err_msg, _ = recv_until_id(5)
            assert err_msg['error']['code'] == int(ErrorCodes.METHOD_NOT_FOUND)

            send({'jsonrpc': '2.0', 'id': 6, 'method': 'shutdown', 'params': None})
            shut_msg, _ = recv_until_id(6)
            assert shut_msg['result'] is None

            send({'jsonrpc': '2.0', 'method': 'exit', 'params': None})
            proc.stdin.close()
            exit_code = proc.wait(timeout=5)
            assert exit_code == 0
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


def test_symlink_paths_and_fallback_accounts_and_utf16() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        real_dir = Path(tmpdir) / 'real'
        real_dir.mkdir()
        link_dir = Path(tmpdir) / 'link'
        link_dir.symlink_to(real_dir)

        real_file = real_dir / 'main.beancount'
        link_file = link_dir / 'main.beancount'
        initial = (
            '* Café 😀\n'
            '2026-01-01 open Assets:Cash USD\n'
            '2026-01-01 open Expenses:Food USD\n'
            '2026-01-02 * "Lunch"\n'
            '  Assets:Cash  -10 USD\n'
            '  Expenses:Missing  10 USD\n'
        )
        real_file.write_text(initial)

        server, notes, init_res = _init_server(
            real_dir, real_file, position_encodings=None,
        )
        assert init_res['capabilities']['positionEncoding'] == 'utf-16'

        link_uri = path_to_uri(link_file)
        server.handle_message({
            'jsonrpc': '2.0',
            'method': 'textDocument/didOpen',
            'params': {
                'textDocument': {
                    'uri': link_uri,
                    'languageId': 'beancount',
                    'version': 1,
                    'text': initial,
                },
            },
        })
        diags = _latest_diagnostics(notes, link_uri)
        assert any('Expenses:Missing' in d['message'] for d in diags)

        def_resp = server.handle_message({
            'jsonrpc': '2.0',
            'id': 10,
            'method': 'textDocument/definition',
            'params': {
                'textDocument': {'uri': link_uri},
                'position': {'line': 4, 'character': 5},
            },
        })
        assert def_resp is not None
        assert def_resp['result']['uri'] == link_uri
        assert def_resp['result']['range']['start']['line'] == 1

        sym_resp = server.handle_message({
            'jsonrpc': '2.0',
            'id': 11,
            'method': 'textDocument/documentSymbol',
            'params': {'textDocument': {'uri': link_uri}},
        })
        assert sym_resp is not None
        assert sym_resp['result'][0]['name'] == 'Café 😀'
        assert sym_resp['result'][0]['selectionRange'] == {
            'start': {'line': 0, 'character': 2},
            'end': {'line': 0, 'character': 9},
        }

        broken = (
            '2026-01-01 * "unclosed quote\n'
            '  Assets:C\n'
        )
        server.handle_message({
            'jsonrpc': '2.0',
            'method': 'textDocument/didChange',
            'params': {
                'textDocument': {'uri': link_uri, 'version': 2},
                'contentChanges': [{'text': broken}],
            },
        })
        comp_resp = server.handle_message({
            'jsonrpc': '2.0',
            'id': 12,
            'method': 'textDocument/completion',
            'params': {
                'textDocument': {'uri': link_uri},
                'position': {'line': 1, 'character': 10},
            },
        })
        assert comp_resp is not None
        assert [i['label'] for i in comp_resp['result']['items']] == ['Assets:Cash']


def test_auto_accounts_plugin_completion_and_definition() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        base = Path(tmpdir)
        ledger = base / 'auto.beancount'
        text = (
            'plugin "beancount.plugins.auto_accounts"\n'
            '2026-01-02 * "Coffee"\n'
            '  Assets:Cash  -5 USD\n'
            '  Expenses:Food  5 USD\n'
            '2026-01-03 * "Next"\n'
            '  Assets:C\n'
        )
        ledger.write_text(text)
        uri = path_to_uri(ledger)
        server, _notes, _init = _init_server(
            base, ledger, position_encodings=['utf-8'],
        )
        server.handle_message({
            'jsonrpc': '2.0',
            'method': 'textDocument/didOpen',
            'params': {
                'textDocument': {
                    'uri': uri,
                    'languageId': 'beancount',
                    'version': 1,
                    'text': text,
                },
            },
        })
        comp_resp = server.handle_message({
            'jsonrpc': '2.0',
            'id': 20,
            'method': 'textDocument/completion',
            'params': {
                'textDocument': {'uri': uri},
                'position': {'line': 5, 'character': 10},
            },
        })
        assert comp_resp is not None
        assert [i['label'] for i in comp_resp['result']['items']] == ['Assets:Cash']

        def_resp = server.handle_message({
            'jsonrpc': '2.0',
            'id': 21,
            'method': 'textDocument/definition',
            'params': {
                'textDocument': {'uri': uri},
                'position': {'line': 2, 'character': 5},
            },
        })
        assert def_resp is not None
        assert def_resp['result'] is None


def test_start_of_line_date_and_directive_completion() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        ledger = Path(tmpdir) / 'main.beancount'
        text = (
            'option "operating_currency" "USD"\n'
            '\n'
            '* Checking\n'
            '; comment line\n'
            '2025-12-31 * "Year end"\n'
            '  Assets:Cash  -10 USD\n'
            '  Expenses:Food  10 USD\n'
            '\n'
            '2026-03-01 * "March"\n'
            '  Assets:Cash  -5 USD\n'
            '  Expenses:Food  5 USD\n'
        )
        ledger.write_text(text)
        snapshot = analyze_ledger(str(ledger), encoding='utf-8')
        fixed_today = datetime.date(2026, 6, 15)

        items = complete_at(
            text, LspPosition(1, 0), snapshot, 'utf-8', today=fixed_today,
        )
        labels = [i['label'] for i in items]
        assert labels[:4] == [
            '2026-01-01',
            '2025-12-30',
            '2025-12-31',
            '2026-06-15',
        ]
        assert items[0]['kind'] == int(CompletionItemKind.VALUE)
        assert items[0]['detail'] == 'day after next directive'
        assert items[1]['detail'] == 'day before next directive'
        assert items[2]['detail'] == 'same date as next directive'
        assert items[3]['detail'] == 'today'
        assert 'option' in labels[4:]
        assert 'include' in labels[4:]
        assert items[4]['kind'] == int(CompletionItemKind.KEYWORD)
        assert items[0]['textEdit'] == {
            'range': {
                'start': {'line': 1, 'character': 0},
                'end': {'line': 1, 'character': 0},
            },
            'newText': '2026-01-01',
        }

        march_items = complete_at(
            text, LspPosition(7, 0), snapshot, 'utf-8', today=fixed_today,
        )
        assert [i['label'] for i in march_items[:4]] == [
            '2026-03-02',
            '2026-02-28',
            '2026-03-01',
            '2026-06-15',
        ]

        dedup_items = complete_at(
            text,
            LspPosition(7, 0),
            snapshot,
            'utf-8',
            today=datetime.date(2026, 3, 2),
        )
        dedup_labels = [i['label'] for i in dedup_items]
        assert dedup_labels.count('2026-03-02') == 1
        assert dedup_labels[:3] == ['2026-03-02', '2026-02-28', '2026-03-01']

        eof_items = complete_at(
            text, LspPosition(11, 0), snapshot, 'utf-8', today=fixed_today,
        )
        assert [i['label'] for i in eof_items[:4]] == [
            '2026-06-15',
            '2026-03-02',
            '2026-03-01',
            '2026-02-28',
        ]

        empty_items = complete_at(
            '', LspPosition(0, 0), snapshot, 'utf-8', today=fixed_today,
        )
        assert empty_items[0]['label'] == '2026-06-15'
        assert 'option' in [i['label'] for i in empty_items[1:]]

        assert complete_at(text, LspPosition(2, 0), snapshot, 'utf-8') == []
        assert complete_at(text, LspPosition(3, 0), snapshot, 'utf-8') == []

        prefix_text = '2026-03\n2026-03-01 * "March"\n'
        filtered = complete_at(
            prefix_text, LspPosition(0, 7), snapshot, 'utf-8', today=fixed_today,
        )
        assert [i['label'] for i in filtered] == ['2026-03-02', '2026-03-01']
        assert filtered[0]['textEdit']['range'] == {
            'start': {'line': 0, 'character': 0},
            'end': {'line': 0, 'character': 7},
        }

        kw_text = 'opt\n2026-03-01 * "March"\n'
        kw_items = complete_at(
            kw_text, LspPosition(0, 3), snapshot, 'utf-8', today=fixed_today,
        )
        assert kw_items[0]['label'] == 'option'

        inc_items = complete_at(
            'inc\n2026-03-01 * "March"\n',
            LspPosition(0, 3),
            snapshot,
            'utf-8',
            today=fixed_today,
        )
        assert [i['label'] for i in inc_items] == ['include']

        replace_text = '2026-03-01 * "March"\n2026-03-05 * "Later"\n'
        replace_items = complete_at(
            replace_text, LspPosition(0, 4), snapshot, 'utf-8', today=fixed_today,
        )
        assert replace_items[0]['label'] == '2026-03-06'
        assert replace_items[0]['textEdit']['range'] == {
            'start': {'line': 0, 'character': 0},
            'end': {'line': 0, 'character': 10},
        }


def test_post_date_directive_completion() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        ledger = Path(tmpdir) / 'main.beancount'
        text = (
            '2026-01-01 open Assets:Cash USD\n'
            '2026-01-02 \n'
            '2026-01-03 b\n'
            '2026-01-04 *\n'
            '2026-01-05 open Assets:Cash\n'
            '2026-01-06  ; todo\n'
            '2026-01-07 * "Trip" #trip-2026 \n'
        )
        ledger.write_text(text)
        snapshot = analyze_ledger(str(ledger), encoding='utf-8')

        items = complete_at(text, LspPosition(1, 11), snapshot, 'utf-8')
        labels = [i['label'] for i in items]
        assert labels[:3] == ['*', 'balance', '!']
        assert 'open' in labels
        assert 'close' in labels
        assert 'price' in labels
        assert 'pad' in labels
        assert 'txn' in labels
        assert items[0]['textEdit'] == {
            'range': {
                'start': {'line': 1, 'character': 11},
                'end': {'line': 1, 'character': 11},
            },
            'newText': '*',
        }

        bal_prefix = complete_at(text, LspPosition(2, 12), snapshot, 'utf-8')
        assert [i['label'] for i in bal_prefix] == ['balance']
        assert bal_prefix[0]['textEdit']['range'] == {
            'start': {'line': 2, 'character': 11},
            'end': {'line': 2, 'character': 12},
        }

        star_prefix = complete_at(text, LspPosition(3, 12), snapshot, 'utf-8')
        assert [i['label'] for i in star_prefix] == ['*']

        mid_replace = complete_at(text, LspPosition(4, 13), snapshot, 'utf-8')
        assert mid_replace[0]['label'] == 'open'
        assert mid_replace[0]['textEdit']['range'] == {
            'start': {'line': 4, 'character': 11},
            'end': {'line': 4, 'character': 15},
        }

        before_comment = complete_at(text, LspPosition(5, 11), snapshot, 'utf-8')
        assert before_comment[0]['label'] == '*'
        assert before_comment[0]['textEdit']['range'] == {
            'start': {'line': 5, 'character': 11},
            'end': {'line': 5, 'character': 11},
        }

        assert complete_at(text, LspPosition(6, 31), snapshot, 'utf-8') == []


def test_balance_assertion_account_and_currency_completion() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        ledger = Path(tmpdir) / 'main.beancount'
        text = (
            'option "operating_currency" "USD"\n'
            '2020-01-01 open Assets:Apple:Savings USD\n'
            '2020-01-01 open Assets:USAA:Checking USD\n'
            '2020-01-01 open Assets:Vanguard:Plan529:VE32 VE32\n'
            '2020-01-01 open Assets:Vanguard:VFIFX VFIFX\n'
            '2020-01-01 open Assets:OldBank USD\n'
            '2022-01-01 close Assets:OldBank\n'
            '2020-01-01 open Liabilities:Robinhood:GoldCard USD\n'
            '2020-01-01 open Equity:Opening USD\n'
            '2020-01-01 open Expenses:Food USD\n'
            '2020-01-01 open Income:Google:Salary USD\n'
            '\n'
            '2026-11-01 balance \n'
            '2026-10-30 balance Assets:Apple:Savings 10 USD\n'
            '* October statement\n'
            '\n'
            '2026-10-28 * "Payroll"\n'
            '  is_payroll: 1\n'
            '  Income:Google:Salary  -1000.00 USD\n'
            '  Expenses:Food           100.00 USD\n'
            '  Assets:USAA:Checking    900.00 USD\n'
            '\n'
            '2026-02-01 balance \n'
            '2026-01-31 * "Vending machine"\n'
            '  Liabilities:Robinhood:GoldCard  -5.10 USD\n'
            '  Expenses:Food                    5.10 USD\n'
            '\n'
            '2026-01-15 balance \n'
            '2026-01-14 * "Pay card"\n'
            '  Liabilities:Robinhood:GoldCard  500.00 USD\n'
            '  Assets:Vanguard:VFIFX           -500.00 USD\n'
            '\n'
            '2026-01-10 balance Assets:Vanguard:VFIFX 10.5 \n'
            '2026-01-10 balance Assets:Vanguard:Plan529:VE32 \n'
            '2026-01-10 balance Assets:Vanguard:Plan529:VE32 100.0 \n'
            '2026-01-10 price VFIFX 127.64 \n'
            '2026-01-10 pad Assets:USAA:Checking \n'
            '2026-01-11 * "Buy VFIFX"\n'
            '  Assets:Vanguard:Plan529:VE32 \n'
            '  Assets:Vanguard:VFIFX  10 VFIFX {127.64 \n'
            '  Assets:Vanguard:VFIFX  10 \n'
            '\n'
            '2026-01-01 balance \n'
        )
        ledger.write_text(text)
        snapshot = analyze_ledger(str(ledger), encoding='utf-8')

        usaa_items = complete_at(text, LspPosition(12, 19), snapshot, 'utf-8')
        usaa_labels = [i['label'] for i in usaa_items]
        assert usaa_labels[:4] == [
            'Assets:USAA:Checking',
            'Assets:Apple:Savings',
            'Assets:Vanguard:Plan529:VE32',
            'Assets:Vanguard:VFIFX',
        ]
        assert usaa_labels[4] == 'Liabilities:Robinhood:GoldCard'
        assert usaa_labels[-1] == 'Assets:OldBank'

        card_items = complete_at(text, LspPosition(22, 19), snapshot, 'utf-8')
        card_labels = [i['label'] for i in card_items]
        assert card_labels[0] == 'Liabilities:Robinhood:GoldCard'
        assert card_labels[1:5] == [
            'Assets:Apple:Savings',
            'Assets:USAA:Checking',
            'Assets:Vanguard:Plan529:VE32',
            'Assets:Vanguard:VFIFX',
        ]

        mixed_items = complete_at(text, LspPosition(27, 19), snapshot, 'utf-8')
        mixed_labels = [i['label'] for i in mixed_items]
        assert mixed_labels[:2] == [
            'Assets:Vanguard:VFIFX',
            'Liabilities:Robinhood:GoldCard',
        ]

        bal_curr = complete_at(text, LspPosition(32, 46), snapshot, 'utf-8')
        assert [i['label'] for i in bal_curr[:2]] == ['VFIFX', 'USD']

        assert complete_at(text, LspPosition(33, 48), snapshot, 'utf-8') == []

        ve32_curr = complete_at(text, LspPosition(34, 54), snapshot, 'utf-8')
        assert [i['label'] for i in ve32_curr[:2]] == ['VE32', 'USD']

        price_curr = complete_at(text, LspPosition(35, 30), snapshot, 'utf-8')
        assert price_curr[0]['label'] == 'USD'

        pad_src = complete_at(text, LspPosition(36, 36), snapshot, 'utf-8')
        assert pad_src[0]['label'] == 'Equity:Opening'

        assert complete_at(text, LspPosition(38, 31), snapshot, 'utf-8') == []

        cost_curr = complete_at(text, LspPosition(39, 42), snapshot, 'utf-8')
        assert cost_curr[0]['label'] == 'USD'

        units_curr = complete_at(text, LspPosition(40, 28), snapshot, 'utf-8')
        assert [i['label'] for i in units_curr[:2]] == ['VFIFX', 'USD']

        tail_items = complete_at(text, LspPosition(42, 19), snapshot, 'utf-8')
        tail_labels = [i['label'] for i in tail_items]
        assert tail_labels[:4] == [
            'Assets:Apple:Savings',
            'Assets:USAA:Checking',
            'Assets:Vanguard:Plan529:VE32',
            'Assets:Vanguard:VFIFX',
        ]


def test_smart_completion_server_flow_and_custom_roots() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        base = Path(tmpdir)
        ledger = base / 'main.beancount'
        initial = (
            'option "operating_currency" "EUR"\n'
            'option "name_assets" "Actifs"\n'
            'option "name_liabilities" "Passifs"\n'
            'option "name_equity" "Capitaux"\n'
            '2020-01-01 open Actifs:Banque EUR\n'
            '2020-01-01 open Actifs:Livret EUR\n'
            '2020-01-01 open Expenses:Repas EUR\n'
            '\n'
            '2026-08-31 * "Boulangerie"\n'
            '  Expenses:Repas   5.00 EUR\n'
            '  Actifs:Livret   -5.00 EUR\n'
        )
        ledger.write_text(initial)
        uri = path_to_uri(ledger)
        server, _notes, init_res = _init_server(
            base, ledger, position_encodings=['utf-8'],
        )
        triggers = init_res['capabilities']['completionProvider']['triggerCharacters']
        assert ' ' in triggers
        assert '-' in triggers
        for digit in string.digits:
            assert digit in triggers

        server.handle_message({
            'jsonrpc': '2.0',
            'method': 'textDocument/didOpen',
            'params': {
                'textDocument': {
                    'uri': uri,
                    'languageId': 'beancount',
                    'version': 1,
                    'text': initial,
                },
            },
        })

        def complete(req_id: int, line: int, character: int) -> list[dict[str, Any]]:
            resp = server.handle_message({
                'jsonrpc': '2.0',
                'id': req_id,
                'method': 'textDocument/completion',
                'params': {
                    'textDocument': {'uri': uri},
                    'position': {'line': line, 'character': character},
                },
            })
            assert resp is not None
            return list(resp['result']['items'])

        step1 = complete(50, 7, 0)
        assert [i['label'] for i in step1[:3]] == [
            '2026-09-01',
            '2026-08-30',
            '2026-08-31',
        ]

        server.handle_message({
            'jsonrpc': '2.0',
            'method': 'textDocument/didChange',
            'params': {
                'textDocument': {'uri': uri, 'version': 2},
                'contentChanges': [
                    {
                        'range': {
                            'start': {'line': 7, 'character': 0},
                            'end': {'line': 7, 'character': 0},
                        },
                        'text': '2026-09-01 ',
                    },
                ],
            },
        })
        step2 = complete(51, 7, 11)
        assert [i['label'] for i in step2[:2]] == ['*', 'balance']

        server.handle_message({
            'jsonrpc': '2.0',
            'method': 'textDocument/didChange',
            'params': {
                'textDocument': {'uri': uri, 'version': 3},
                'contentChanges': [
                    {
                        'range': {
                            'start': {'line': 7, 'character': 11},
                            'end': {'line': 7, 'character': 11},
                        },
                        'text': 'balance ',
                    },
                ],
            },
        })
        step3 = complete(52, 7, 19)
        assert [i['label'] for i in step3[:2]] == ['Actifs:Livret', 'Actifs:Banque']
