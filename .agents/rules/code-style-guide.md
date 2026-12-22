## Code style

Use 4 spaces for indentation, single quotes around strings.

As much as possible write pure functions whose return value only depends on parameters and immutable constants. Avoid implementing classes with mutable members. If mutability is needed for performance (i.e. the pyledger.Ledger class), classes should behave immutably from the outside to the greatest extent possible.

## Linting

Use `ruff` for linting:

```sh
uv run ruff check
```

## Testing

Always validate changes by running tests:

```sh
uv run main.py test pyledger/path/to/my/file.py
uv run main.py test # test everything
```

## Type checking

Always explicitly specify types.

Always check types with:

```sh
uv run main.py typecheck
```

Prefer defining NamedTuple's for return types instead of just lists, tuples, and dict's.

## Imports

When importing from the `pyledger` module in the pyledger/ directory of this project, use relative imports. Import as specific of a name from the module as possible.

So given a file `pyledger/loader.py` importing `Amount` from `pyledger/types.py`, the import would be:

```py
from .types import Amount
```

## Comments

Generally, agents add too many code comments. Don't add code comments unless specifically instructed to do so.
