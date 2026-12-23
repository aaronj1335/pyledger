import argparse
import difflib
import importlib
import linecache
import multiprocessing
import os
import re
import shutil
import sys
import traceback
from collections.abc import Callable, Sequence
from enum import Enum
from itertools import starmap
from pathlib import Path
from pprint import pformat
from typing import Literal, NamedTuple
from unittest import SkipTest


class Args:
    exitfirst: bool
    k: re.Pattern[str] | None
    list_only: bool
    parallel: int | Literal['auto']
    paths: list[str]
    verbose: int


def compile_filter_expression(value: str) -> re.Pattern[str]:
    try:
        return re.compile(value)
    except re.error as e:
        raise argparse.ArgumentTypeError(
            f'invalid regular expression {value!r}: {e}') from None


def _validate_auto_or_positive_int(value: str) -> int | Literal['auto']:
    if value == 'auto':
        return value
    try:
        parsed = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(
            '`parallel` argument must be "auto" or >= 1') from None
    if parsed < 1:
        raise argparse.ArgumentTypeError('`parallel` argument must be "auto" or >= 1')
    return parsed


class TestStatus(Enum):
    PASS = 'passed'  # ruff: ignore[hardcoded-password-string]
    FAIL = 'failed'
    SKIP = 'skipped'
    ERROR = 'error'

    @property
    def bad(self) -> bool:
        return self in {self.FAIL, self.ERROR}


_ICONS: dict[TestStatus, str] = {
    TestStatus.PASS: '✓',
    TestStatus.FAIL: '⨯',  # ruff: ignore[ambiguous-unicode-character-string]
    TestStatus.ERROR: '⨯',  # ruff: ignore[ambiguous-unicode-character-string]
    TestStatus.SKIP: '○',
}

_COLORS: dict[TestStatus, str] = {
    TestStatus.PASS: '\033[32m',
    TestStatus.FAIL: '\033[31m',
    TestStatus.ERROR: '\033[31m',
    TestStatus.SKIP: '\033[33m',
}
_RESET = '\033[0m'


def _attach_assertion_locals(
    tbe: traceback.TracebackException, e: BaseException,
) -> None:
    if not isinstance(e, AssertionError) or not e.__traceback__ or not tbe.stack:
        return
    tb = e.__traceback__
    while tb.tb_next:
        tb = tb.tb_next
    frame = tb.tb_frame
    line = linecache.getline(frame.f_code.co_filename, tb.tb_lineno).strip()
    if not (line.startswith('assert') and 'actual' in line and 'expected' in line):
        return
    f_locals = frame.f_locals
    if 'actual' not in f_locals or 'expected' not in f_locals:
        return
    actual, expected = f_locals['actual'], f_locals['expected']
    a_repr, e_repr = repr(actual), repr(expected)
    if len(a_repr) <= 80 and len(e_repr) <= 80:
        tbe.stack[-1].locals = {'actual': a_repr, 'expected': e_repr}
    else:
        diff = '\n'.join(difflib.unified_diff(
            pformat(expected).splitlines(keepends=True),
            pformat(actual).splitlines(keepends=True),
            fromfile='expected', tofile='actual', lineterm='',
        ))
        if diff:
            notes = list(getattr(tbe, '__notes__', None) or [])
            tbe.__notes__ = [*notes, diff]  # type: ignore[attr-defined]


def _format_exception(e: BaseException) -> str:
    tbe = traceback.TracebackException.from_exception(e)
    if isinstance(e, AssertionError) and len(tbe.stack) > 1:
        del tbe.stack[:-1]
    _attach_assertion_locals(tbe, e)
    kwargs = {'colorize': True} if sys.stdout.isatty() else {}
    return ''.join(tbe.format(**kwargs))  # type: ignore[call-arg]


def _colorize(status: TestStatus) -> str:
    icon = _ICONS[status]
    if sys.stdout.isatty():
        return f'{_COLORS[status]}{icon}{_RESET}'
    return icon


def _print_test_result(test_id: str, status: TestStatus, verbose: bool) -> None:
    if verbose:
        width = shutil.get_terminal_size((80, 24)).columns
        prefix = f'  {test_id} '
        dots = max(1, width - len(prefix) - 2)
        print(f'{prefix}{"." * dots} {_colorize(status)}', flush=True)
    else:
        sys.stdout.write(_colorize(status))
        sys.stdout.flush()


def _file_to_module(file: Path, root: Path) -> str:
    return str(file.relative_to(root).with_suffix('')).replace(os.sep, '.')


class TestSelector(NamedTuple):
    path: Path
    name: str | None


def _resolve_path(target: str, root: Path, package_root: Path) -> Path:
    candidates = [root / target, package_root / target]
    parts = target.split('.')
    if all(part.isidentifier() for part in parts):
        for base in (root, package_root):
            module = base.joinpath(*parts)
            candidates += [module.with_suffix('.py'), module]
    return next((c for c in candidates if c.exists()), Path(target))


def parse_selector(value: str, root: Path, package_root: Path) -> TestSelector:
    target, _, name = value.partition('::')
    return TestSelector(_resolve_path(target, root, package_root), name or None)


def _find_test_files(path: Path) -> list[Path]:
    if path.is_file() and path.name.startswith('test_') and path.suffix == '.py':
        return [path]
    if path.is_dir():
        return [
            f for f in sorted(path.rglob('test_*.py'))
            if '__pycache__' not in str(f)
        ]
    return []


def _select_test_files(
    selectors: Sequence[TestSelector],
) -> dict[Path, frozenset[str] | None]:
    files: dict[Path, frozenset[str] | None] = {}
    for selector in selectors:
        for file in _find_test_files(selector.path):
            names = files.get(file, frozenset())
            if names is None or selector.name is None:
                files[file] = None
            else:
                files[file] = names | {selector.name}
    return files


def collect_tests(
    selectors: Sequence[TestSelector],
    package_root: Path,
    filter_expression: re.Pattern[str] | None,
) -> list[tuple[str, Callable[[], object]]]:
    tests: list[tuple[str, Callable[[], object]]] = []
    for file, names in _select_test_files(selectors).items():
        module_name = _file_to_module(file, package_root.parent)
        try:
            module = importlib.import_module(module_name)
        except Exception as e:  # ruff: ignore[catch-exception-or-base-exception]
            print(f'ERROR importing {module_name}: {e}', file=sys.stderr)
            traceback.print_exc(file=sys.stderr)
            continue

        for name in dir(module):
            if not name.startswith('test_'):
                continue
            if names is not None and name not in names:
                continue
            fn = getattr(module, name)
            if not callable(fn):
                continue
            test_id = f'{module_name}::{name}'
            if filter_expression and not filter_expression.search(test_id):
                continue
            tests.append((test_id, fn))
    return tests


class TestResult(NamedTuple):
    test_id: str
    status: TestStatus
    exception: str


def _run_worker(
    tests: tuple[tuple[str, Callable[[], object]], ...],
) -> list[TestResult]:
    return list(starmap(run_one, tests))


def run_one(test_id: str, fn: Callable[[], object]) -> TestResult:
    try:
        fn()
        return TestResult(test_id, TestStatus.PASS, '')
    except SkipTest as e:
        return TestResult(test_id, TestStatus.SKIP, str(e))
    except AssertionError as e:
        return TestResult(test_id, TestStatus.FAIL, _format_exception(e))
    except Exception as e:  # ruff: ignore[catch-exception-or-base-exception]
        return TestResult(test_id, TestStatus.ERROR, _format_exception(e))


def run_all(
    tests: list[tuple[str, Callable[[], object]]],
    verbose: bool,
    exit_first: bool,
    workers: int = 1,
) -> list[TestResult]:
    workers = min(workers, len(tests))
    if workers <= 1:
        results: list[TestResult] = []
        for test_id, fn in tests:
            result = run_one(test_id, fn)
            _print_test_result(test_id, result.status, verbose)
            results.append(result)
            if exit_first and result.status.bad:
                break
        if not verbose and results:
            print()
        return results

    batches = [(test,) for test in tests]
    unordered: list[TestResult] = []
    context = multiprocessing.get_context('fork')
    with context.Pool(workers) as pool:
        for batch_results in pool.imap_unordered(_run_worker, batches):
            for result in batch_results:
                _print_test_result(result.test_id, result.status, verbose)
            unordered.extend(batch_results)
            if exit_first and any(result.status.bad for result in batch_results):
                pool.terminate()
                break
    if not verbose and unordered:
        print()
    order = {tid: i for i, (tid, _) in enumerate(tests)}
    return sorted(unordered, key=lambda x: order.get(x.test_id, len(tests)))


def report(results: Sequence[TestResult], verbose: int) -> None:
    passed = [r.test_id for r in results if r.status == TestStatus.PASS]
    failed = [r.test_id for r in results if r.status == TestStatus.FAIL]
    errors = [r.test_id for r in results if r.status == TestStatus.ERROR]
    skipped = [r.test_id for r in results if r.status == TestStatus.SKIP]

    if verbose:
        parts = [f'{len(passed)} passed']
        if skipped:
            parts.append(f'{len(skipped)} skipped')
        if failed:
            parts.append(f'{len(failed)} failed')
        if errors:
            parts.append(f'{len(errors)} error(s)')
        print(', '.join(parts))

    if failed or errors:
        for result in results:
            if result.status.bad:
                print(f'\n{"=" * 60}')
                print(f'{_colorize(result.status)} FAILED  {result.test_id}')
                if result.exception:
                    print(result.exception, end='')

    print()


def _collect(args: Args) -> list[tuple[str, Callable[[], object]]]:
    root = Path(__file__).parent.parent.parent
    package_root = root / 'pyledger'
    selectors = [
        parse_selector(path_arg, root, package_root)
        for path_arg in (args.paths or ['pyledger'])
    ]
    tests = collect_tests(selectors, package_root, args.k)
    if not tests:
        print('No tests found.', file=sys.stderr)
    return tests


def list_tests(args: Args) -> int:
    tests = _collect(args)
    for test_id, _ in tests:
        print(test_id)
    return 0 if tests else 1


def run(args: Args) -> int:
    if not __debug__:
        raise RuntimeError('Tests must not run with Python optimization (-O)')
    parallel = args.parallel
    workers = (os.cpu_count() or 4) if parallel == 'auto' else parallel

    tests = _collect(args)
    if not tests:
        return 1

    verbose = bool(args.verbose)
    if args.verbose == 0 and os.environ.get('CI', '').lower() in {'true', '1'}:
        verbose = True

    results = run_all(
        tests,
        verbose=verbose,
        exit_first=args.exitfirst,
        workers=workers,
    )
    report(results, args.verbose)
    return sum(1 for r in results if r.status.bad)
