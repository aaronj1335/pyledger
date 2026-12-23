from collections.abc import Mapping, Sequence
from typing import Any

from .protocol import (
    LspPosition,
    LspRange,
    PositionEncoding,
    SymbolKind,
    line_end_col,
    str_col_to_lsp,
)


def header_level(line: str) -> int:
    if not line.startswith('*'):
        return 0
    return len(line) - len(line.lstrip('*'))


def _header_name_span(line: str, level: int) -> tuple[str, int, int]:
    rest_start = level + 1 if len(line) > level and line[level] == ' ' else 0
    raw = line[rest_start:]
    stripped = raw.strip()
    if not stripped:
        fallback = line.strip()
        start = line.find(fallback)
        return fallback, start, start + len(fallback)
    leading_ws = len(raw) - len(raw.lstrip())
    start = rest_start + leading_ws
    return stripped, start, start + len(stripped)


def _header_kind(name: str, level: int) -> SymbolKind:
    if 'statement' in name.lower():
        return SymbolKind.CONSTANT
    if level == 1:
        return SymbolKind.CLASS
    return SymbolKind.FUNCTION


def extract_document_symbols(
    text: str,
    encoding: PositionEncoding = 'utf-8',
) -> list[dict[str, Any]]:
    lines = text.splitlines()
    if not lines:
        return []

    last_idx = len(lines) - 1
    doc_end = LspPosition(last_idx, line_end_col(lines[last_idx], encoding))
    root_children: list[dict[str, Any]] = []
    stack: list[dict[str, Any]] = [{'children': root_children}]
    levels: list[int] = [0]

    for lnum, line in enumerate(lines):
        lvl = header_level(line)
        if lvl == 0:
            continue
        name, sel_start, sel_end = _header_name_span(line, lvl)
        while levels[-1] >= lvl:
            levels.pop()
            closed = stack.pop()
            prev_end = LspPosition(
                lnum - 1, line_end_col(lines[lnum - 1], encoding),
            )
            closed['range']['end'] = prev_end.to_dict()

        symbol: dict[str, Any] = {
            'name': name,
            'detail': '',
            'kind': int(_header_kind(name, lvl)),
            'range': LspRange(LspPosition(lnum, 0), doc_end).to_dict(),
            'selectionRange': LspRange(
                LspPosition(lnum, str_col_to_lsp(line, sel_start, encoding)),
                LspPosition(lnum, str_col_to_lsp(line, sel_end, encoding)),
            ).to_dict(),
            'children': [],
        }
        stack[-1]['children'].append(symbol)
        stack.append(symbol)
        levels.append(lvl)

    return root_children


def flatten_document_symbols(
    symbols: Sequence[Mapping[str, Any]],
    uri: str,
    container_name: str | None = None,
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for sym in symbols:
        item: dict[str, Any] = {
            'name': sym['name'],
            'kind': sym['kind'],
            'location': {
                'uri': uri,
                'range': sym['selectionRange'],
            },
        }
        if container_name:
            item['containerName'] = container_name
        result.append(item)
        children = sym.get('children')
        if isinstance(children, Sequence):
            result.extend(
                flatten_document_symbols(children, uri, container_name=sym['name']),
            )
    return result


def _matches_query(name: str, query_lower: str) -> bool:
    if not query_lower:
        return True
    lower = name.lower()
    if query_lower in lower:
        return True
    pos = 0
    for ch in query_lower:
        found = lower.find(ch, pos)
        if found == -1:
            return False
        pos = found + 1
    return True


def filter_workspace_symbols(
    symbols: Sequence[Mapping[str, Any]],
    query: str,
) -> list[dict[str, Any]]:
    query_lower = query.strip().lower()
    return [
        dict(sym)
        for sym in symbols
        if _matches_query(str(sym.get('name', '')), query_lower)
    ]
