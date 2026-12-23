import importlib.metadata
import sys
from collections.abc import Sequence
from typing import IO, TYPE_CHECKING, Any, NoReturn

from .server import LanguageServer

if TYPE_CHECKING:
    import argparse

__all__ = [
    'LanguageServer',
    'add_lsp_arguments',
    'build_parser',
    'cli',
    'run_server',
]


def _get_version() -> str:
    try:
        return importlib.metadata.version('pyledger')
    except importlib.metadata.PackageNotFoundError:
        return '0.1.0'


def add_lsp_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        '--stdio',
        action='store_true',
        default=True,
        help='Communicate over stdio (default).',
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
            sys.stdout.write(f'{_get_version()}\n')
            parser.exit(0)

    parser = argparse.ArgumentParser(
        prog='beancount-lsp',
        description='Run the Beancount Language Server Protocol (LSP) server.',
    )
    add_lsp_arguments(parser)
    parser.add_argument(
        '--version',
        nargs=0,
        action=_VersionAction,
        help="show program's version number and exit",
    )
    return parser


def run_server(
    stdin: IO[bytes] | None = None,
    stdout: IO[bytes] | None = None,
) -> int:
    in_stream = sys.stdin.buffer if stdin is None else stdin
    out_stream = sys.stdout.buffer if stdout is None else stdout
    server = LanguageServer()
    return server.serve(in_stream, out_stream)


def cli(argv: Sequence[str] | None = None) -> NoReturn:
    raw_args = sys.argv[1:] if argv is None else list(argv)
    if not raw_args or raw_args == ['--stdio']:
        sys.exit(run_server())
    build_parser().parse_args(raw_args)
    sys.exit(run_server())
