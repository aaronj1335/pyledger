import enum
import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import IO, Any, Literal, NamedTuple

PositionEncoding = Literal['utf-8', 'utf-16', 'utf-32']

_MAX_CONTENT_LENGTH = 64 * 1024 * 1024


class DiagnosticSeverity(enum.IntEnum):
    ERROR = 1
    WARNING = 2
    INFORMATION = 3
    HINT = 4


class SymbolKind(enum.IntEnum):
    FILE = 1
    MODULE = 2
    NAMESPACE = 3
    PACKAGE = 4
    CLASS = 5
    METHOD = 6
    PROPERTY = 7
    FIELD = 8
    CONSTRUCTOR = 9
    ENUM = 10
    INTERFACE = 11
    FUNCTION = 12
    VARIABLE = 13
    CONSTANT = 14
    STRING = 15
    NUMBER = 16
    BOOLEAN = 17
    ARRAY = 18
    OBJECT = 19
    KEY = 20
    NULL = 21
    ENUM_MEMBER = 22
    STRUCT = 23


class CompletionItemKind(enum.IntEnum):
    TEXT = 1
    METHOD = 2
    FUNCTION = 3
    CONSTRUCTOR = 4
    FIELD = 5
    VARIABLE = 6
    CLASS = 7
    INTERFACE = 8
    MODULE = 9
    PROPERTY = 10
    UNIT = 11
    VALUE = 12
    ENUM = 13
    KEYWORD = 14
    SNIPPET = 15
    REFERENCE = 18
    ENUM_MEMBER = 20
    CONSTANT = 21
    STRUCT = 22


class CompletionItemTag(enum.IntEnum):
    DEPRECATED = 1


class TextDocumentSyncKind(enum.IntEnum):
    NONE = 0
    FULL = 1
    INCREMENTAL = 2


class ErrorCodes(enum.IntEnum):
    PARSE_ERROR = -32700
    INVALID_REQUEST = -32600
    METHOD_NOT_FOUND = -32601
    INVALID_PARAMS = -32602
    INTERNAL_ERROR = -32603


class LspPosition(NamedTuple):
    line: int
    character: int

    def to_dict(self) -> dict[str, int]:
        return {'line': self.line, 'character': self.character}


class LspRange(NamedTuple):
    start: LspPosition
    end: LspPosition

    def to_dict(self) -> dict[str, dict[str, int]]:
        return {'start': self.start.to_dict(), 'end': self.end.to_dict()}


class LspLocation(NamedTuple):
    uri: str
    range: LspRange

    def to_dict(self) -> dict[str, Any]:
        return {'uri': self.uri, 'range': self.range.to_dict()}


def normalize_path(path: str | Path) -> str:
    file_path = Path(path)
    if not file_path.is_absolute():
        file_path = Path.cwd() / file_path
    return os.path.normpath(str(file_path))


def path_to_uri(path: str | Path) -> str:
    return Path(normalize_path(path)).as_uri()


def uri_to_path(uri: str) -> str | None:
    if not uri.startswith('file://'):
        return None
    try:
        return os.path.normpath(str(Path.from_uri(uri)))
    except ValueError:
        return None


def negotiate_position_encoding(
    client_capabilities: Mapping[str, Any] | None,
) -> PositionEncoding:
    if not isinstance(client_capabilities, Mapping):
        return 'utf-16'
    general = client_capabilities.get('general')
    if not isinstance(general, Mapping):
        return 'utf-16'
    encodings = general.get('positionEncodings')
    if not isinstance(encodings, Sequence) or isinstance(encodings, (str, bytes)):
        return 'utf-16'
    if 'utf-8' in encodings:
        return 'utf-8'
    if 'utf-16' in encodings:
        return 'utf-16'
    if 'utf-32' in encodings:
        return 'utf-32'
    return 'utf-16'


def str_col_to_lsp(line: str, col: int, encoding: PositionEncoding) -> int:
    clamped = max(0, min(col, len(line)))
    if encoding == 'utf-32' or line.isascii():
        return clamped
    if encoding == 'utf-8':
        return len(line[:clamped].encode('utf-8'))
    return len(line[:clamped].encode('utf-16-le')) // 2


def lsp_col_to_str(line: str, lsp_col: int, encoding: PositionEncoding) -> int:
    if lsp_col <= 0:
        return 0
    if encoding == 'utf-32' or line.isascii():
        return min(lsp_col, len(line))
    if encoding == 'utf-8':
        encoded = line.encode('utf-8')
        if lsp_col >= len(encoded):
            return len(line)
        return len(encoded[:lsp_col].decode('utf-8', errors='ignore'))
    units = 0
    for idx, ch in enumerate(line):
        step = 2 if ord(ch) > 0xFFFF else 1
        if units + step > lsp_col:
            return idx
        units += step
    return len(line)


def line_end_col(line: str, encoding: PositionEncoding) -> int:
    return str_col_to_lsp(line, len(line), encoding)


def _line_offset_at(
    text: str,
    line_idx: int,
    lsp_char: int,
    encoding: PositionEncoding,
) -> int:
    if line_idx <= 0:
        first_nl = text.find('\n')
        line_text = text if first_nl == -1 else text[:first_nl]
        line_text = line_text.removesuffix('\r')
        return lsp_col_to_str(line_text, lsp_char, encoding)

    raw_lines = text.splitlines(keepends=True)
    if line_idx >= len(raw_lines):
        return len(text)
    offset = sum(len(chunk) for chunk in raw_lines[:line_idx])
    line_text = raw_lines[line_idx].rstrip('\r\n')
    return offset + lsp_col_to_str(line_text, lsp_char, encoding)


def apply_content_changes(
    text: str,
    changes: Sequence[Mapping[str, Any]],
    encoding: PositionEncoding,
) -> str:
    current = text
    for change in changes:
        new_text = str(change.get('text', ''))
        change_range = change.get('range')
        if not isinstance(change_range, Mapping):
            current = new_text
            continue
        start = change_range.get('start')
        end = change_range.get('end')
        if not isinstance(start, Mapping) or not isinstance(end, Mapping):
            current = new_text
            continue
        start_offset = _line_offset_at(
            current,
            int(start.get('line', 0)),
            int(start.get('character', 0)),
            encoding,
        )
        end_offset = _line_offset_at(
            current,
            int(end.get('line', 0)),
            int(end.get('character', 0)),
            encoding,
        )
        end_offset = max(end_offset, start_offset)
        current = current[:start_offset] + new_text + current[end_offset:]
    return current


def _read_exact(stream: IO[bytes], count: int) -> bytes | None:
    chunks: list[bytes] = []
    remaining = count
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            return None
        chunks.append(chunk)
        remaining -= len(chunk)
    return b''.join(chunks)


def read_message(stream: IO[bytes]) -> dict[str, Any] | None:
    content_length: int | None = None
    saw_header = False
    while True:
        raw_line = stream.readline()
        if not raw_line:
            return None
        line = raw_line.strip()
        if not line:
            if saw_header:
                break
            continue
        saw_header = True
        colon = line.find(b':')
        if colon == -1:
            continue
        name = line[:colon].strip().lower()
        value = line[colon + 1:].strip()
        if name == b'content-length':
            try:
                content_length = int(value)
            except ValueError:
                return None

    if (
        content_length is None
        or content_length < 0
        or content_length > _MAX_CONTENT_LENGTH
    ):
        return None
    body = _read_exact(stream, content_length)
    if body is None:
        return None
    try:
        parsed = json.loads(body.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def write_message(stream: IO[bytes], payload: Mapping[str, Any]) -> None:
    body = json.dumps(
        payload, separators=(',', ':'), ensure_ascii=False,
    ).encode('utf-8')
    header = f'Content-Length: {len(body)}\r\n\r\n'.encode('ascii')
    stream.write(header)
    stream.write(body)
    stream.flush()


def make_response(request_id: Any, result: Any) -> dict[str, Any]:
    return {'jsonrpc': '2.0', 'id': request_id, 'result': result}


def make_error_response(
    request_id: Any,
    code: int,
    message: str,
) -> dict[str, Any]:
    return {
        'jsonrpc': '2.0',
        'id': request_id,
        'error': {'code': code, 'message': message},
    }


def make_notification(method: str, params: Any) -> dict[str, Any]:
    return {'jsonrpc': '2.0', 'method': method, 'params': params}
