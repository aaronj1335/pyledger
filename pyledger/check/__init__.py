import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any, NoReturn

from .. import loader
from ..ops import validation
from ..types import LedgerError

if TYPE_CHECKING:
    import argparse


def _get_version() -> str:
    import importlib.metadata

    try:
        return importlib.metadata.version('pyledger')
    except importlib.metadata.PackageNotFoundError:
        return '0.1.0'


def error_to_json(error: LedgerError) -> dict[str, object]:
    meta = error.source or {}
    return {
        'message': error.message,
        'filename': meta.get('filename'),
        'lineno': meta.get('lineno'),
    }


def add_check_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument('filename', help='Path to the ledger file to check.')
    parser.add_argument(
        '--verbose', '-v', action='store_true', default=False,
        help='Print timings.',
    )
    parser.add_argument(
        '--no-cache', '-C', action='store_true', default=False,
        help='Disable the cache.',
    )
    parser.add_argument(
        '--cache-filename', default=None,
        help='Override the cache filename.',
    )
    parser.add_argument(
        '--auto', '-a', action='store_true', default=False,
        help='Implicitly enable auto-plugins.',
    )
    parser.add_argument(
        '--json', dest='json_output', action='store_true', default=False,
        help='Output errors as JSON.',
    )


def build_parser() -> argparse.ArgumentParser:
    import argparse

    class _VersionAction(argparse.Action):
        def __call__(
            self,
            parser: argparse.ArgumentParser,
            namespace: argparse.Namespace,
            values: Any,
            option_string: str | None = None,
        ) -> None:
            del namespace, values, option_string
            parser.exit(message=f'{_get_version()}\n')

    parser = argparse.ArgumentParser(
        prog='bean-check',
        description='Parse, check and realize a beancount ledger.',
    )
    add_check_arguments(parser)
    parser.add_argument(
        '--version',
        nargs=0,
        action=_VersionAction,
        help="show program's version number and exit",
    )
    return parser


def run_check(
    filename: str | Path,
    *,
    verbose: bool = False,
    auto: bool = False,
    json_output: bool = False,
    stdout: IO[str] | None = None,
    stderr: IO[str] | None = None,
) -> int:
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    log_errors = None if json_output else err
    extra_plugins = loader.DEFAULT_PLUGINS_AUTO if auto else None

    if verbose:
        import logging

        logging.basicConfig(
            level=logging.INFO, format='%(levelname)-8s: %(message)s',
        )
        log_timings = logging.info
    else:
        log_timings = None

    t0 = time.perf_counter()
    _entries, errors, _options = loader.load_file(
        filename,
        log_timings=log_timings,
        log_errors=log_errors,
        extra_validations=validation.HARDCORE_VALIDATIONS,
        extra_plugins=extra_plugins,
    )
    if log_timings is not None:
        elapsed_ms = (time.perf_counter() - t0) * 1000
        label = "'pyledger.loader (total)'"
        log_timings(f'Operation: {label:48} Time: {elapsed_ms:6.0f} ms')

    if json_output:
        import json

        json.dump({'errors': [error_to_json(error) for error in errors]}, out)
        out.write('\n')

    return 1 if errors else 0


def cli(argv: Sequence[str] | None = None) -> NoReturn:
    raw_args = sys.argv[1:] if argv is None else list(argv)
    if len(raw_args) == 1 and not raw_args[0].startswith('-'):
        sys.exit(run_check(raw_args[0]))

    args = build_parser().parse_args(raw_args)
    code = run_check(
        args.filename,
        verbose=args.verbose,
        auto=args.auto,
        json_output=args.json_output,
    )
    sys.exit(code)
