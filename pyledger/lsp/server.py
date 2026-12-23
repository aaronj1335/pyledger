import importlib.metadata
import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import IO, Any, NamedTuple

from .analysis import (
    SEMANTIC_TOKEN_MODIFIERS,
    SEMANTIC_TOKEN_TYPES,
    AccountInfo,
    LedgerSnapshot,
    analyze_ledger,
    complete_at,
    definition_at,
    hover_at,
    semantic_tokens_full,
)
from .protocol import (
    ErrorCodes,
    LspPosition,
    LspRange,
    PositionEncoding,
    SymbolKind,
    TextDocumentSyncKind,
    apply_content_changes,
    make_error_response,
    make_notification,
    make_response,
    negotiate_position_encoding,
    normalize_path,
    path_to_uri,
    read_message,
    str_col_to_lsp,
    uri_to_path,
    write_message,
)
from .symbols import (
    extract_document_symbols,
    filter_workspace_symbols,
    flatten_document_symbols,
)


def _get_version() -> str:
    try:
        return importlib.metadata.version('pyledger')
    except importlib.metadata.PackageNotFoundError:
        return '0.1.0'


class OpenDocument(NamedTuple):
    uri: str
    path: str | None
    text: str
    version: int | None


def _realpath_key(path: str) -> str:
    return os.path.realpath(path)


def _snapshot_contains(snapshot: LedgerSnapshot, path: str) -> bool:
    if path in snapshot.included_files:
        return True
    real = _realpath_key(path)
    return any(_realpath_key(p) == real for p in snapshot.included_files)


def _read_line(
    filename: str,
    line_idx: int,
    overrides: Mapping[str, str],
    lines_cache: dict[str, list[str]],
) -> str:
    lines = lines_cache.get(filename)
    if lines is None:
        text = overrides.get(filename) or overrides.get(_realpath_key(filename))
        if text is None:
            try:
                text = Path(filename).read_text(encoding='utf-8')
            except (OSError, UnicodeDecodeError):
                text = ''
        lines = text.splitlines()
        lines_cache[filename] = lines
    return lines[line_idx] if 0 <= line_idx < len(lines) else ''


def _resolve_root_file(
    raw_root: object,
    workspace_root: str | None,
) -> str | None:
    if not isinstance(raw_root, str) or not raw_root:
        return None
    expanded = Path(raw_root).expanduser()
    if not expanded.is_absolute():
        base = Path(workspace_root) if workspace_root is not None else Path.cwd()
        expanded = base / expanded
    return normalize_path(expanded)


def _extract_workspace_root(params: Mapping[str, Any]) -> str | None:
    root_uri = params.get('rootUri')
    if isinstance(root_uri, str):
        path = uri_to_path(root_uri)
        if path is not None:
            return path
    folders = params.get('workspaceFolders')
    if isinstance(folders, list):
        for folder in folders:
            if isinstance(folder, Mapping):
                uri = folder.get('uri')
                if isinstance(uri, str):
                    path = uri_to_path(uri)
                    if path is not None:
                        return path
    root_path = params.get('rootPath')
    if isinstance(root_path, str) and root_path:
        return normalize_path(root_path)
    return None


def _supports_hierarchical_symbols(
    client_capabilities: Mapping[str, Any] | None,
) -> bool:
    if not isinstance(client_capabilities, Mapping):
        return True
    text_doc = client_capabilities.get('textDocument')
    if not isinstance(text_doc, Mapping):
        return True
    doc_sym = text_doc.get('documentSymbol')
    if not isinstance(doc_sym, Mapping):
        return True
    flag = doc_sym.get('hierarchicalDocumentSymbolSupport')
    return True if flag is None else bool(flag)


def _extract_position(params: Mapping[str, Any]) -> LspPosition | None:
    pos = params.get('position')
    if not isinstance(pos, Mapping):
        return None
    line = pos.get('line')
    character = pos.get('character')
    if not isinstance(line, int) or not isinstance(character, int):
        return None
    return LspPosition(line, character)


def _extract_uri(params: Mapping[str, Any]) -> str | None:
    text_doc = params.get('textDocument')
    if not isinstance(text_doc, Mapping):
        return None
    uri = text_doc.get('uri')
    return uri if isinstance(uri, str) else None


class LanguageServer:
    def __init__(
        self,
        send: Callable[[Mapping[str, Any]], None] | None = None,
    ) -> None:
        self._send = send
        self._encoding: PositionEncoding = 'utf-16'
        self._hierarchical_symbols: bool = True
        self._workspace_root: str | None = None
        self._configured_root_file: str | None = None
        self._open_docs: dict[str, OpenDocument] = {}
        self._snapshots: dict[str, LedgerSnapshot] = {}
        self._fallback_accounts: dict[str, dict[str, AccountInfo]] = {}
        self._published_by_root: dict[str, set[str]] = {}
        self._shutdown_requested: bool = False
        self._exited: bool = False
        self._exit_code: int = 0

    @property
    def exited(self) -> bool:
        return self._exited

    @property
    def exit_code(self) -> int:
        return self._exit_code

    @property
    def position_encoding(self) -> PositionEncoding:
        return self._encoding

    def _emit(self, payload: Mapping[str, Any]) -> None:
        if self._send is not None:
            self._send(payload)

    def _file_overrides(self) -> dict[str, str]:
        overrides: dict[str, str] = {}
        for doc in self._open_docs.values():
            if doc.path is not None:
                overrides[doc.path] = doc.text
                real = _realpath_key(doc.path)
                if real != doc.path:
                    overrides[real] = doc.text
        return overrides

    def _open_uri_by_realpath(self) -> dict[str, OpenDocument]:
        result: dict[str, OpenDocument] = {}
        for doc in self._open_docs.values():
            if doc.path is not None:
                result[doc.path] = doc
                result[_realpath_key(doc.path)] = doc
        return result

    def _analyze_root(self, root_file: str) -> LedgerSnapshot:
        norm_root = normalize_path(root_file)
        snapshot = analyze_ledger(
            norm_root,
            file_overrides=self._file_overrides(),
            encoding=self._encoding,
        )
        self._snapshots[norm_root] = snapshot
        if snapshot.accounts:
            self._fallback_accounts[norm_root] = snapshot.accounts
        return snapshot

    def _resolve_snapshot_for_path(
        self,
        path: str,
        *,
        refresh: bool,
    ) -> LedgerSnapshot:
        norm_path = normalize_path(path)
        if self._configured_root_file is not None:
            cfg = self._configured_root_file
            cfg_snapshot = self._snapshots.get(cfg)
            cfg_exists = (
                Path(cfg).exists()
                or cfg in self._file_overrides()
                or _realpath_key(cfg) in self._file_overrides()
            )
            if cfg_exists:
                if cfg_snapshot is None:
                    cfg_snapshot = self._analyze_root(cfg)
                    if _snapshot_contains(cfg_snapshot, norm_path):
                        return cfg_snapshot
                elif _snapshot_contains(cfg_snapshot, norm_path):
                    return self._analyze_root(cfg) if refresh else cfg_snapshot

        for root_key, snap in list(self._snapshots.items()):
            if _snapshot_contains(snap, norm_path):
                return self._analyze_root(root_key) if refresh else snap

        existing = self._snapshots.get(norm_path)
        if existing is not None and not refresh:
            return existing
        return self._analyze_root(norm_path)

    def _publish_snapshot(self, snapshot: LedgerSnapshot) -> None:
        open_by_path = self._open_uri_by_realpath()
        uri_to_diags: dict[str, list[dict[str, Any]]] = {}
        uri_to_version: dict[str, int | None] = {}

        for file_path, diags in snapshot.diagnostics_by_file.items():
            open_doc = open_by_path.get(file_path) or open_by_path.get(
                _realpath_key(file_path),
            )
            if open_doc is not None:
                uri = open_doc.uri
                uri_to_version[uri] = open_doc.version
            else:
                uri = path_to_uri(file_path)
                uri_to_version.setdefault(uri, None)
            uri_to_diags.setdefault(uri, []).extend(diags)

        prev_uris = self._published_by_root.get(snapshot.root_file, set())
        for stale_uri in sorted(prev_uris - set(uri_to_diags)):
            self._emit(
                make_notification(
                    'textDocument/publishDiagnostics',
                    {'uri': stale_uri, 'diagnostics': []},
                ),
            )

        active_uris: set[str] = set()
        for uri in sorted(uri_to_diags):
            diags_list = uri_to_diags[uri]
            params: dict[str, Any] = {'uri': uri, 'diagnostics': diags_list}
            version = uri_to_version.get(uri)
            if version is not None:
                params['version'] = version
            self._emit(
                make_notification('textDocument/publishDiagnostics', params),
            )
            if diags_list:
                active_uris.add(uri)

        self._published_by_root[snapshot.root_file] = active_uris

    def _get_document_text(self, uri: str) -> tuple[str | None, str | None]:
        doc = self._open_docs.get(uri)
        if doc is not None:
            return doc.text, doc.path
        path = uri_to_path(uri)
        if path is None:
            return None, None
        try:
            return Path(path).read_text(encoding='utf-8'), path
        except (OSError, UnicodeDecodeError):
            return None, path

    def _handle_initialize(self, params: Mapping[str, Any]) -> dict[str, Any]:
        capabilities = params.get('capabilities')
        caps_map = capabilities if isinstance(capabilities, Mapping) else None
        self._encoding = negotiate_position_encoding(caps_map)
        self._hierarchical_symbols = _supports_hierarchical_symbols(caps_map)
        self._workspace_root = _extract_workspace_root(params)

        init_opts = params.get('initializationOptions')
        if isinstance(init_opts, Mapping):
            raw_root = init_opts.get('root_file') or init_opts.get('journal_file')
            self._configured_root_file = _resolve_root_file(
                raw_root, self._workspace_root,
            )

        return {
            'capabilities': {
                'positionEncoding': self._encoding,
                'textDocumentSync': {
                    'openClose': True,
                    'change': int(TextDocumentSyncKind.INCREMENTAL),
                    'save': {'includeText': True},
                },
                'completionProvider': {
                    'triggerCharacters': [
                        ':', '#', '^', ' ', '-',
                        '0', '1', '2', '3', '4', '5', '6', '7', '8', '9',
                    ],
                },
                'definitionProvider': True,
                'documentSymbolProvider': True,
                'workspaceSymbolProvider': True,
                'hoverProvider': True,
                'semanticTokensProvider': {
                    'legend': {
                        'tokenTypes': list(SEMANTIC_TOKEN_TYPES),
                        'tokenModifiers': list(SEMANTIC_TOKEN_MODIFIERS),
                    },
                    'full': True,
                },
            },
            'serverInfo': {
                'name': 'pyledger-lsp',
                'version': _get_version(),
            },
        }

    def _handle_initialized(self) -> None:
        if (
            self._configured_root_file is not None
            and Path(self._configured_root_file).exists()
        ):
            snapshot = self._analyze_root(self._configured_root_file)
            self._publish_snapshot(snapshot)

    def _handle_did_open(self, params: Mapping[str, Any]) -> None:
        text_doc = params.get('textDocument')
        if not isinstance(text_doc, Mapping):
            return
        uri = text_doc.get('uri')
        text = text_doc.get('text')
        if not isinstance(uri, str) or not isinstance(text, str):
            return
        raw_version = text_doc.get('version')
        version = raw_version if isinstance(raw_version, int) else None
        path = uri_to_path(uri)
        self._open_docs[uri] = OpenDocument(uri, path, text, version)
        if path is not None:
            snapshot = self._resolve_snapshot_for_path(path, refresh=True)
            self._publish_snapshot(snapshot)

    def _handle_did_change(self, params: Mapping[str, Any]) -> None:
        text_doc = params.get('textDocument')
        changes = params.get('contentChanges')
        if not isinstance(text_doc, Mapping) or not isinstance(changes, list):
            return
        uri = text_doc.get('uri')
        if not isinstance(uri, str):
            return
        existing = self._open_docs.get(uri)
        if existing is None:
            return
        raw_version = text_doc.get('version')
        version = raw_version if isinstance(raw_version, int) else existing.version
        updated_text = apply_content_changes(existing.text, changes, self._encoding)
        self._open_docs[uri] = OpenDocument(
            uri, existing.path, updated_text, version,
        )
        if existing.path is not None:
            snapshot = self._resolve_snapshot_for_path(existing.path, refresh=True)
            self._publish_snapshot(snapshot)

    def _handle_did_save(self, params: Mapping[str, Any]) -> None:
        uri = _extract_uri(params)
        if uri is None:
            return
        existing = self._open_docs.get(uri)
        saved_text = params.get('text')
        if existing is not None and isinstance(saved_text, str):
            self._open_docs[uri] = OpenDocument(
                uri, existing.path, saved_text, existing.version,
            )
        path = existing.path if existing is not None else uri_to_path(uri)
        if path is not None:
            snapshot = self._resolve_snapshot_for_path(path, refresh=True)
            self._publish_snapshot(snapshot)

    def _handle_did_close(self, params: Mapping[str, Any]) -> None:
        uri = _extract_uri(params)
        if uri is None:
            return
        closed = self._open_docs.pop(uri, None)
        if closed is None or closed.path is None:
            return
        norm_path = normalize_path(closed.path)

        for root_key, snap in list(self._snapshots.items()):
            if root_key == norm_path:
                continue
            if _snapshot_contains(snap, norm_path):
                if Path(root_key).exists():
                    updated = self._analyze_root(root_key)
                    self._publish_snapshot(updated)
                return

        if norm_path in self._snapshots:
            if (
                self._configured_root_file is not None
                and _realpath_key(norm_path)
                == _realpath_key(self._configured_root_file)
                and Path(self._configured_root_file).exists()
            ):
                updated = self._analyze_root(self._configured_root_file)
                self._publish_snapshot(updated)
                return
            self._snapshots.pop(norm_path, None)
            self._fallback_accounts.pop(norm_path, None)
            stale_uris = self._published_by_root.pop(norm_path, set()) | {uri}
            for stale_uri in sorted(stale_uris):
                self._emit(
                    make_notification(
                        'textDocument/publishDiagnostics',
                        {'uri': stale_uri, 'diagnostics': []},
                    ),
                )

    def _handle_completion(self, params: Mapping[str, Any]) -> dict[str, Any]:
        uri = _extract_uri(params)
        position = _extract_position(params)
        if uri is None or position is None:
            return {'isIncomplete': False, 'items': []}
        text, path = self._get_document_text(uri)
        if text is None or path is None:
            return {'isIncomplete': False, 'items': []}
        snapshot = self._resolve_snapshot_for_path(path, refresh=False)
        items = complete_at(
            text,
            position,
            snapshot,
            encoding=self._encoding,
            fallback_accounts=self._fallback_accounts.get(snapshot.root_file),
        )
        return {'isIncomplete': False, 'items': items}

    def _handle_definition(
        self,
        params: Mapping[str, Any],
    ) -> dict[str, Any] | list[dict[str, Any]] | None:
        uri = _extract_uri(params)
        position = _extract_position(params)
        if uri is None or position is None:
            return None
        text, path = self._get_document_text(uri)
        if text is None or path is None:
            return None
        snapshot = self._resolve_snapshot_for_path(path, refresh=False)
        locations = definition_at(
            text,
            position,
            path,
            snapshot,
            encoding=self._encoding,
            file_overrides=self._file_overrides(),
        )
        if not locations:
            return None
        open_by_path = self._open_uri_by_realpath()
        resolved_dicts: list[dict[str, Any]] = []
        for loc in locations:
            loc_dict = loc.to_dict()
            loc_path = uri_to_path(loc.uri)
            if loc_path is not None:
                open_doc = open_by_path.get(loc_path) or open_by_path.get(
                    _realpath_key(loc_path),
                )
                if open_doc is not None:
                    loc_dict['uri'] = open_doc.uri
            resolved_dicts.append(loc_dict)
        if len(resolved_dicts) == 1:
            return resolved_dicts[0]
        return resolved_dicts

    def _handle_document_symbol(
        self,
        params: Mapping[str, Any],
    ) -> list[dict[str, Any]]:
        uri = _extract_uri(params)
        if uri is None:
            return []
        text, _path = self._get_document_text(uri)
        if text is None:
            return []
        symbols = extract_document_symbols(text, encoding=self._encoding)
        if self._hierarchical_symbols:
            return symbols
        return flatten_document_symbols(symbols, uri)

    def _handle_workspace_symbol(
        self,
        params: Mapping[str, Any],
    ) -> list[dict[str, Any]]:
        query = params.get('query')
        query_str = query if isinstance(query, str) else ''
        overrides = self._file_overrides()
        open_by_path = self._open_uri_by_realpath()
        seen_paths: set[str] = set()
        all_symbols: list[dict[str, Any]] = []

        candidate_files: list[str] = []
        for snap in self._snapshots.values():
            candidate_files.extend(sorted(snap.included_files))
        for doc in self._open_docs.values():
            if doc.path is not None:
                candidate_files.append(doc.path)

        for file_path in candidate_files:
            real = _realpath_key(file_path)
            if real in seen_paths:
                continue
            seen_paths.add(real)
            open_doc = open_by_path.get(file_path) or open_by_path.get(real)
            if open_doc is not None:
                uri = open_doc.uri
                text: str | None = open_doc.text
            else:
                uri = path_to_uri(file_path)
                try:
                    text = Path(file_path).read_text(encoding='utf-8')
                except (OSError, UnicodeDecodeError):
                    text = None
            if text is not None:
                doc_syms = extract_document_symbols(text, encoding=self._encoding)
                all_symbols.extend(flatten_document_symbols(doc_syms, uri))

        lines_cache: dict[str, list[str]] = {}
        seen_accounts: set[tuple[str, str, int]] = set()
        for snap in self._snapshots.values():
            for acct, info in sorted(snap.accounts.items()):
                if info.filename is None or info.lineno <= 0:
                    continue
                key = (acct, _realpath_key(info.filename), info.lineno)
                if key in seen_accounts:
                    continue
                seen_accounts.add(key)
                open_doc = open_by_path.get(info.filename) or open_by_path.get(key[1])
                uri = (
                    open_doc.uri
                    if open_doc is not None
                    else path_to_uri(info.filename)
                )
                line_idx = info.lineno - 1
                line_text = _read_line(info.filename, line_idx, overrides, lines_cache)
                start_col = line_text.find(acct) if line_text else -1
                if start_col != -1:
                    start_c = str_col_to_lsp(line_text, start_col, self._encoding)
                    end_c = str_col_to_lsp(
                        line_text, start_col + len(acct), self._encoding,
                    )
                else:
                    start_c = 0
                    end_c = 0
                all_symbols.append({
                    'name': acct,
                    'kind': int(SymbolKind.STRUCT),
                    'location': {
                        'uri': uri,
                        'range': LspRange(
                            LspPosition(line_idx, start_c),
                            LspPosition(line_idx, end_c),
                        ).to_dict(),
                    },
                })

            for comm_name, comm in sorted(snap.commodities.items()):
                if comm.filename is None or comm.lineno <= 0:
                    continue
                real_c = _realpath_key(comm.filename)
                open_doc = open_by_path.get(comm.filename) or open_by_path.get(real_c)
                uri = (
                    open_doc.uri
                    if open_doc is not None
                    else path_to_uri(comm.filename)
                )
                line_idx = comm.lineno - 1
                line_text = _read_line(comm.filename, line_idx, overrides, lines_cache)
                start_col = line_text.find(comm_name) if line_text else -1
                if start_col != -1:
                    start_c = str_col_to_lsp(line_text, start_col, self._encoding)
                    end_c = str_col_to_lsp(
                        line_text, start_col + len(comm_name), self._encoding,
                    )
                else:
                    start_c = 0
                    end_c = 0
                all_symbols.append({
                    'name': comm_name,
                    'kind': int(SymbolKind.ENUM_MEMBER),
                    'location': {
                        'uri': uri,
                        'range': LspRange(
                            LspPosition(line_idx, start_c),
                            LspPosition(line_idx, end_c),
                        ).to_dict(),
                    },
                })

        return filter_workspace_symbols(all_symbols, query_str)

    def _handle_hover(self, params: Mapping[str, Any]) -> dict[str, Any] | None:
        uri = _extract_uri(params)
        position = _extract_position(params)
        if uri is None or position is None:
            return None
        text, path = self._get_document_text(uri)
        if text is None or path is None:
            return None
        snapshot = self._resolve_snapshot_for_path(path, refresh=False)
        return hover_at(text, position, snapshot, encoding=self._encoding)

    def _handle_semantic_tokens_full(
        self,
        params: Mapping[str, Any],
    ) -> dict[str, list[int]]:
        uri = _extract_uri(params)
        if uri is None:
            return {'data': []}
        text, _path = self._get_document_text(uri)
        if text is None:
            return {'data': []}
        return {'data': semantic_tokens_full(text, encoding=self._encoding)}

    def _handle_document_diagnostic(
        self,
        params: Mapping[str, Any],
    ) -> dict[str, Any]:
        uri = _extract_uri(params)
        if uri is None:
            return {'kind': 'full', 'items': []}
        _text, path = self._get_document_text(uri)
        if path is None:
            return {'kind': 'full', 'items': []}
        snapshot = self._resolve_snapshot_for_path(path, refresh=True)
        real = _realpath_key(path)
        items: list[dict[str, Any]] = []
        for file_path, diags in snapshot.diagnostics_by_file.items():
            if file_path == path or _realpath_key(file_path) == real:
                items.extend(diags)
        return {'kind': 'full', 'items': items}

    def handle_message(self, message: Mapping[str, Any]) -> dict[str, Any] | None:
        method = message.get('method')
        has_id = 'id' in message
        req_id = message.get('id')
        raw_params = message.get('params')
        params: Mapping[str, Any] = (
            raw_params if isinstance(raw_params, Mapping) else {}
        )

        if not isinstance(method, str):
            if has_id:
                return make_error_response(
                    req_id, int(ErrorCodes.INVALID_REQUEST), 'Missing method',
                )
            return None

        if method == 'exit':
            self._exited = True
            self._exit_code = 0 if self._shutdown_requested else 1
            return None

        if self._shutdown_requested:
            if has_id:
                return make_error_response(
                    req_id,
                    int(ErrorCodes.INVALID_REQUEST),
                    'Server is shutting down',
                )
            return None

        if method == 'initialize':
            return make_response(req_id, self._handle_initialize(params))
        if method == 'initialized':
            self._handle_initialized()
            return None
        if method == 'shutdown':
            self._shutdown_requested = True
            return make_response(req_id, None)
        if method == 'textDocument/didOpen':
            self._handle_did_open(params)
            return None
        if method == 'textDocument/didChange':
            self._handle_did_change(params)
            return None
        if method == 'textDocument/didSave':
            self._handle_did_save(params)
            return None
        if method == 'textDocument/didClose':
            self._handle_did_close(params)
            return None
        if method == 'textDocument/completion':
            return make_response(req_id, self._handle_completion(params))
        if method == 'textDocument/definition':
            return make_response(req_id, self._handle_definition(params))
        if method == 'textDocument/documentSymbol':
            return make_response(req_id, self._handle_document_symbol(params))
        if method == 'workspace/symbol':
            return make_response(req_id, self._handle_workspace_symbol(params))
        if method == 'textDocument/hover':
            return make_response(req_id, self._handle_hover(params))
        if method == 'textDocument/semanticTokens/full':
            return make_response(req_id, self._handle_semantic_tokens_full(params))
        if method == 'textDocument/diagnostic':
            return make_response(req_id, self._handle_document_diagnostic(params))
        if method.startswith('$/'):
            return None

        if has_id:
            return make_error_response(
                req_id,
                int(ErrorCodes.METHOD_NOT_FOUND),
                f'Method not found: {method}',
            )
        return None

    def serve(self, stdin: IO[bytes], stdout: IO[bytes]) -> int:
        self._send = lambda payload: write_message(stdout, payload)
        while not self._exited:
            message = read_message(stdin)
            if message is None:
                break
            response = self.handle_message(message)
            if response is not None:
                write_message(stdout, response)
        return self._exit_code
