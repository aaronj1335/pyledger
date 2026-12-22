'''Run all validations (audit, lint, typecheck, and test).'''

import sys
from argparse import ArgumentParser
from collections.abc import Callable

from ..audit.main import add_arguments as add_audit_arguments
from ..audit.main import main as audit
from ..lint.main import add_arguments as add_lint_arguments
from ..lint.main import main as lint
from ..test import run as test
from ..test.main import add_run_arguments as add_test_arguments
from ..typecheck.main import main as typecheck


def _done() -> str:
    if sys.stdout.isatty():
        return '\033[32m✓\033[0m'
    return '✓'


def add_arguments(parser: ArgumentParser) -> None:
    add_test_arguments(parser)
    add_lint_arguments(parser)
    add_audit_arguments(parser)
    parser.add_argument(
        '-A', '--no-audit', action='store_true',
        help='Skip auditing (avoids network).',
    )


def _call_and_reset_argv(fn: Callable, args: object) -> int:
    original_argv = list(sys.argv)
    return_value = fn(args)
    sys.argv = original_argv
    return return_value


def main(args) -> int:
    prefix = ''
    if not getattr(args, 'no_audit', False):
        prefix = f'{_done()}\n'
        print('Auditing...', file=sys.stderr, end='', flush=True)
        if _call_and_reset_argv(audit, args):
            print(file=sys.stderr)
            return 1
    print(f'{prefix}Linting...', file=sys.stderr, end='', flush=True)
    if _call_and_reset_argv(lint, args):
        print(file=sys.stderr)
        return 2
    print(f'{_done()}\nType checking...', file=sys.stderr, end='', flush=True)
    if _call_and_reset_argv(typecheck, args):
        print('\n', file=sys.stderr)
        return 3
    print(f'{_done()}\nTesting...', file=sys.stderr, end='', flush=True)
    if _call_and_reset_argv(test, args):
        return 4
    return 0
