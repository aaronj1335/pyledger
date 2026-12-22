import datetime
import re
from collections.abc import Sequence
from pathlib import Path

from .. import account as account_mod
from ..types import (
    EMPTY_SET,
    Directive,
    Document,
    DocumentError,
    LedgerError,
    Options,
    entry_sortkey,
    get_accounts,
    new_metadata,
)

__plugins__ = ('process_documents', 'verify_document_files_exist')

_DATED_FILENAME_RE = re.compile(r'(\d\d\d\d)-(\d\d)-(\d\d)\.(.*)')


def process_documents(
    entries: Sequence[Directive],
    options_map: Options,
) -> tuple[list[Directive], list[LedgerError]]:
    document_dirs: list[str] = options_map['documents']
    if not document_dirs:
        return entries if isinstance(entries, list) else list(entries), []

    filename: str = options_map['filename'] or ''
    accounts = get_accounts(entries)
    autodoc_entries: list[Directive] = []
    autodoc_errors: list[LedgerError] = []

    for directory in document_dirs:
        new_entries, new_errors = find_documents(
            str(Path(directory)), filename, accounts,
        )
        autodoc_entries.extend(new_entries)
        autodoc_errors.extend(new_errors)

    merged = [*entries, *autodoc_entries]
    merged.sort(key=entry_sortkey)
    return merged, autodoc_errors


def verify_document_files_exist(
    entries: Sequence[Directive],
    _options_map: Options,
) -> tuple[list[Directive], list[LedgerError]]:
    errors: list[LedgerError] = []
    doc_type = Document
    for entry in entries:
        if type(entry) is doc_type and not Path(entry.filename).exists():
            errors.append(
                DocumentError(
                    entry.meta,
                    f'File does not exist: "{entry.filename}"',
                    entry,
                ),
            )
    return entries if isinstance(entries, list) else list(entries), errors


def find_documents(
    directory: str,
    input_filename: str,
    accounts_only: set[str] | None = None,
    strict: bool = False,
) -> tuple[list[Document], list[LedgerError]]:
    errors: list[LedgerError] = []
    dir_path = Path(directory)
    if not dir_path.is_absolute():
        dir_path = (Path(input_filename).parent / dir_path).resolve()

    if not dir_path.exists():
        meta = new_metadata(input_filename, 0)
        return (
            [],
            [DocumentError(meta, f"Document root '{dir_path}' does not exist", None)],
        )

    entries: list[Document] = []
    for root_dir, account_name, _dirs, files in account_mod.walk(str(dir_path)):
        for filename in files:
            match = _DATED_FILENAME_RE.match(filename)
            if not match:
                continue
            if accounts_only is not None and account_name not in accounts_only:
                if strict:
                    if any(account_name.startswith(a) for a in accounts_only):
                        errors.append(
                            DocumentError(
                                new_metadata(input_filename, 0),
                                f"Document '{filename}' found in child account "
                                f'{account_name}',
                                None,
                            ),
                        )
                    elif any(a.startswith(account_name) for a in accounts_only):
                        errors.append(
                            DocumentError(
                                new_metadata(input_filename, 0),
                                f"Document '{filename}' found in parent account "
                                f'{account_name}',
                                None,
                            ),
                        )
                continue

            meta = new_metadata(input_filename, 0)
            try:
                doc_date = datetime.date(
                    int(match.group(1)), int(match.group(2)), int(match.group(3)),
                )
            except ValueError as exc:
                errors.append(
                    DocumentError(
                        meta,
                        f"Invalid date on document file '{filename}': {exc}",
                        None,
                    ),
                )
            else:
                entries.append(
                    Document(
                        meta,
                        doc_date,
                        account_name,
                        str(Path(root_dir) / filename),
                        EMPTY_SET,
                        EMPTY_SET,
                    ),
                )

    return entries, errors
