This project is a pure-Python re-implementation of Beancount with a typesafe API and a `TransactionLite`-based `Ledger` interface.

The Python code is in the `pyledger/` directory, and the entry point script is `main.py`. Dependencies and Python 3.14 are managed with `uv`, so run commands with `uv run main.py <command>` (e.g. `uv run main.py test`, `uv run main.py typecheck`, `uv run main.py lint`, `uv run main.py validate`).

`pyledger` has zero third-party runtime dependencies (standard library only). Development tools (`ruff`, `pyrefly`, and upstream `beancount` for conformance tests) live in the `dev` dependency group.

Core modules:
- `pyledger/types.py`: Strictly typed immutable `NamedTuple` directives (`Transaction`, `Posting`, `Amount`, `Cost`, `Open`, `Balance`, `Price`, `Commodity`, etc.) and error types.
- `pyledger/lexer.py` and `pyledger/parser.py`: Pure-Python Beancount lexer and parser.
- `pyledger/booking.py` and `pyledger/interpolate.py`: Lot matching, booking methods, interpolation, and tolerances.
- `pyledger/ops/`: Balance assertions, padding, document discovery, validation, and summarization.
- `pyledger/plugins/`: Built-in plugins (including `implicit_prices`).
- `pyledger/loader.py`: Recursive file/string loading, plugin execution, and validation.
- `pyledger/printer.py` and `pyledger/formatter.py`: Beancount directive serialization and alignment (`align_beancount`).
- `pyledger/ledger.py`: Fast `TransactionLite` / `PostingLite` / `Ledger` API with paged balance and value snapshots.
