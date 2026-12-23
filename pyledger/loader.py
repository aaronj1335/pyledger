import contextlib
import importlib
import io
import os
import time
from collections.abc import Callable, Generator, Mapping, Sequence
from pathlib import Path
from typing import Any

from . import booking, options, parser
from .gc_pause import without_gc
from .ops import balance as balance_ops
from .ops import documents as documents_ops
from .ops import pad as pad_ops
from .ops import validation
from .types import (
    Directive,
    LedgerError,
    LoadError,
    Options,
    RawDirective,
    entry_sortkey,
    new_metadata,
)

_BUILTIN_PLUGIN_MODULES: dict[str, Any] = {
    'beancount.ops.documents': documents_ops,
    'pyledger.ops.documents': documents_ops,
    'beancount.ops.pad': pad_ops,
    'pyledger.ops.pad': pad_ops,
    'beancount.ops.balance': balance_ops,
    'pyledger.ops.balance': balance_ops,
}

_BUILTIN_PLUGIN_NAMES: frozenset[str] = frozenset({
    'auto',
    'auto_accounts',
    'check_average_cost',
    'check_closing',
    'check_commodity',
    'check_drained',
    'close_tree',
    'coherent_cost',
    'commodity_attr',
    'currency_accounts',
    'implicit_prices',
    'leafonly',
    'noduplicates',
    'nounused',
    'onecommodity',
    'pedantic',
    'sellgains',
    'unique_prices',
})

_PRESERVES_SORT_ORDER_PLUGINS: frozenset[str] = frozenset({
    'beancount.ops.balance',
    'pyledger.ops.balance',
})

PLUGINS_PRE: tuple[tuple[str, str | None], ...] = (
    ('pyledger.ops.documents', None),
)
DEFAULT_PLUGINS_AUTO: tuple[tuple[str, str | None], ...] = (
    ('pyledger.plugins.auto', None),
)
PLUGINS_POST: tuple[tuple[str, str | None], ...] = (
    ('pyledger.ops.pad', None),
    ('pyledger.ops.balance', None),
)

_EMPTY_MD5 = 'd41d8cd98f00b204e9800998ecf8427e'


@contextlib.contextmanager
def _log_time(
    operation_name: str,
    log_timings: Callable[[str], Any] | None,
    indent: int = 0,
) -> Generator[None]:
    if log_timings is None:
        yield
        return
    t0 = time.perf_counter()
    try:
        yield
    finally:
        elapsed_ms = (time.perf_counter() - t0) * 1000
        label = f"'{operation_name}'"
        pad = '      ' * indent
        log_timings(f'Operation: {label:48} Time: {pad}{elapsed_ms:6.0f} ms')


def combine_plugins(*plugin_modules: Any) -> list[Callable[..., Any]]:
    callbacks: list[Callable[..., Any]] = []
    for module in plugin_modules:
        for fn in module.__plugins__:
            callbacks.append(getattr(module, fn) if isinstance(fn, str) else fn)
    return callbacks


def _log_errors(errors: Sequence[LedgerError], log_errors: Any) -> None:
    if log_errors and errors:
        from . import printer

        if hasattr(log_errors, 'write'):
            printer.print_errors(errors, file=log_errors)
        else:
            error_io = io.StringIO()
            printer.print_errors(errors, file=error_io)
            log_errors(error_io.getvalue())


def _lookup_override(
    filename: str,
    file_overrides: Mapping[str, str] | None,
) -> str | None:
    if file_overrides is None:
        return None
    text = file_overrides.get(filename)
    if text is not None:
        return text
    real = os.path.realpath(filename)
    if real != filename:
        return file_overrides.get(real)
    return None


def _glob_paths(
    base_dir: Path,
    pattern: str,
    file_overrides: Mapping[str, str] | None = None,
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
        if full.exists() or _lookup_override(norm_full, file_overrides) is not None:
            return [norm_full]
        return []
    root = Path(*parts[:split_idx]) if split_idx > 0 else Path()
    rel_pattern = str(Path(*parts[split_idx:]))
    return sorted(os.path.normpath(str(p)) for p in root.glob(rel_pattern))


def compute_input_hash(filenames: Sequence[str]) -> str:
    if not filenames:
        return _EMPTY_MD5
    import hashlib
    import struct

    md5 = hashlib.md5(usedforsecurity=False)
    for filename in sorted(filenames):
        md5.update(filename.encode('utf-8'))
        file_path = Path(filename)
        if not file_path.exists():
            continue
        stat = file_path.stat()
        md5.update(struct.pack('dd', stat.st_mtime_ns, stat.st_size))
    return md5.hexdigest()


def _uniquify[T](items: Sequence[T]) -> list[T]:
    seen: set[T] = set()
    result: list[T] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            result.append(item)
    return result


def aggregate_options_map(
    options_map: Options,
    other_options_maps: Sequence[Options],
) -> Options:
    result = options_map.copy()
    currencies = list(result['operating_currency'])
    for omap in other_options_maps:
        currencies.extend(omap['operating_currency'])
        result['dcontext'].update_from(omap['dcontext'])
    result['operating_currency'] = _uniquify(currencies)
    result['pythonpath'] = []
    return result


def _parse_recursive(
    sources: list[tuple[str, bool]],
    encoding: str | None = None,
    file_overrides: Mapping[str, str] | None = None,
) -> tuple[list[RawDirective], list[LedgerError], Options]:
    entries: list[RawDirective] = []
    parse_errors: list[LedgerError] = []
    options_map: Options | None = None
    other_options_maps: list[Options] = []

    source_stack = list(sources)
    filenames_seen: set[str] = set()

    while source_stack:
        source, is_file = source_stack.pop(0)
        is_top_level = options_map is None

        if is_file:
            filename = os.path.normpath(source)
            if filename in filenames_seen:
                parse_errors.append(
                    LoadError(
                        new_metadata('<load>', 0),
                        f'Duplicate filename parsed: "{filename}"',
                    ),
                )
                continue
            file_path = Path(filename)
            override_text = _lookup_override(filename, file_overrides)
            if override_text is not None:
                filenames_seen.add(filename)
                src_entries, src_errors, src_options_map = parser.parse_string(
                    override_text, filename=filename,
                )
            elif not file_path.exists():
                parse_errors.append(
                    LoadError(
                        new_metadata('<load>', 0),
                        f'File "{filename}" does not exist',
                    ),
                )
                continue
            else:
                filenames_seen.add(filename)
                src_entries, src_errors, src_options_map = parser.parse_file(
                    filename, encoding=encoding,
                )
            cwd = file_path.parent
        else:
            cwd = Path.cwd()
            src_entries, src_errors, src_options_map = parser.parse_string(source)

        entries.extend(src_entries)
        parse_errors.extend(src_errors)

        if is_top_level:
            options_map = src_options_map
        else:
            other_options_maps.append(src_options_map)

        for include_filename in src_options_map['include']:
            matched = _glob_paths(cwd, include_filename, file_overrides)
            if matched:
                for match_path in matched:
                    mp = Path(match_path)
                    full = mp if mp.is_absolute() else cwd / mp
                    source_stack.append((os.path.normpath(str(full)), True))
            else:
                parse_errors.append(
                    LoadError(
                        new_metadata('<load>', 0),
                        f'File glob "{include_filename}" does not match any files',
                    ),
                )

    if options_map is None:
        options_map = options.default_options()

    options_map['include'] = sorted(filenames_seen)
    options_map = aggregate_options_map(options_map, other_options_maps)
    return entries, parse_errors, options_map


def _resolve_plugin_module(plugin_name: str) -> Any:
    builtin = _BUILTIN_PLUGIN_MODULES.get(plugin_name)
    if builtin is not None:
        return builtin
    for prefix in ('beancount.plugins.', 'pyledger.plugins.'):
        if plugin_name.startswith(prefix):
            suffix = plugin_name.removeprefix(prefix)
            if suffix in _BUILTIN_PLUGIN_NAMES:
                return importlib.import_module(f'pyledger.plugins.{suffix}')
            break
    raise ImportError(f'Plugin "{plugin_name}" is not a built-in plugin')


def run_transformations(
    entries: list[Directive],
    parse_errors: Sequence[LedgerError],
    options_map: Options,
    log_timings: Callable[[str], Any] | None = None,
    extra_plugins: Sequence[tuple[str, str | None]] | None = None,
) -> tuple[list[Directive], list[LedgerError]]:
    errors: list[LedgerError] = list(parse_errors)
    mode = options_map['plugin_processing_mode']
    auto_plugins = tuple(extra_plugins) if extra_plugins else ()
    if mode == 'raw':
        plugins_iter: list[tuple[str, str | None]] = list(options_map['plugin'])
    elif mode == 'default':
        plugins_iter = [
            *PLUGINS_PRE,
            *options_map['plugin'],
            *auto_plugins,
            *PLUGINS_POST,
        ]
    else:
        raise AssertionError(f'Invalid value for plugin_processing_mode: {mode}')

    for plugin_name, plugin_config in plugins_iter:
        try:
            module = _resolve_plugin_module(plugin_name)
            if not hasattr(module, '__plugins__'):
                continue
        except ImportError as exc:
            errors.append(
                LoadError(
                    new_metadata('<load>', 0),
                    f'Error importing "{plugin_name}": {exc}',
                ),
            )
            continue

        prev_entries = entries
        with _log_time(plugin_name, log_timings, indent=2):
            for function_name in module.__plugins__:
                callback: Callable[..., Any] = (
                    getattr(module, function_name)
                    if isinstance(function_name, str)
                    else function_name
                )
                args = () if plugin_config is None else (plugin_config,)
                try:
                    entries, plugin_errors = callback(entries, options_map, *args)
                    errors.extend(plugin_errors)
                except Exception as exc:  # ruff: ignore[catch-exception-or-base-exception]
                    errors.append(
                        LoadError(
                            new_metadata('<load>', 0),
                            f'Error applying plugin "{plugin_name}": '
                            f'{type(exc).__name__}: {exc}',
                        ),
                    )
                    continue

            if (
                plugin_name not in _PRESERVES_SORT_ORDER_PLUGINS
                and (
                    plugin_name not in _BUILTIN_PLUGIN_MODULES
                    or entries is not prev_entries
                )
            ):
                entries.sort(key=entry_sortkey)

    return entries, errors


@without_gc
def _load(
    sources: list[tuple[str, bool]],
    log_timings: Callable[[str], Any] | None,
    extra_validations: Sequence[validation.ValidationFn] | None,
    encoding: str | None,
    extra_plugins: Sequence[tuple[str, str | None]] | None = None,
    file_overrides: Mapping[str, str] | None = None,
) -> tuple[list[Directive], list[LedgerError], Options]:
    with _log_time('pyledger.parser', log_timings, indent=1):
        raw_entries, parse_errors, options_map = _parse_recursive(
            sources, encoding, file_overrides=file_overrides,
        )
        parsed_count = len(options_map['include']) + sum(
            1 for _, is_file in sources if not is_file
        )
        if parsed_count > 1:
            raw_entries.sort(key=entry_sortkey)

    with _log_time('pyledger.booking', log_timings, indent=1):
        entries, balance_errors = booking.book(raw_entries, options_map)
        parse_errors.extend(balance_errors)

    with _log_time('pyledger.loader.run_transformations', log_timings, indent=1):
        entries, errors = run_transformations(
            entries,
            parse_errors,
            options_map,
            log_timings=log_timings,
            extra_plugins=extra_plugins,
        )

    with _log_time('pyledger.ops.validation', log_timings, indent=1):
        valid_errors = validation.validate(entries, options_map, extra_validations)
        errors.extend(valid_errors)

    options_map['input_hash'] = compute_input_hash(options_map['include'])
    return entries, errors, options_map


def load_file(
    filename: str | Path,
    log_timings: Callable[[str], Any] | None = None,
    log_errors: Any = None,
    extra_validations: Sequence[validation.ValidationFn] | None = None,
    encoding: str | None = None,
    extra_plugins: Sequence[tuple[str, str | None]] | None = None,
    file_overrides: Mapping[str, str] | None = None,
) -> tuple[list[Directive], list[LedgerError], Options]:
    file_path = Path(filename).expanduser()
    if not file_path.is_absolute():
        file_path = Path.cwd() / file_path
    normalized = os.path.normpath(str(file_path))
    entries, errors, options_map = _load(
        [(normalized, True)],
        log_timings,
        extra_validations,
        encoding,
        extra_plugins,
        file_overrides=file_overrides,
    )
    _log_errors(errors, log_errors)
    return entries, errors, options_map


def load_string(
    string: str,
    log_timings: Callable[[str], Any] | None = None,
    log_errors: Any = None,
    extra_validations: Sequence[validation.ValidationFn] | None = None,
    dedent: bool = False,
    encoding: str | None = None,
    extra_plugins: Sequence[tuple[str, str | None]] | None = None,
) -> tuple[list[Directive], list[LedgerError], Options]:
    if dedent:
        import textwrap

        string = textwrap.dedent(string)
    entries, errors, options_map = _load(
        [(string, False)],
        log_timings,
        extra_validations,
        encoding,
        extra_plugins,
    )
    _log_errors(errors, log_errors)
    return entries, errors, options_map
