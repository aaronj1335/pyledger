'''Run tests.'''

from argparse import ArgumentParser

from . import (
    Args,
    _validate_auto_or_positive_int,
    compile_filter_expression,
    list_tests,
    run,
)


def add_run_arguments(parser: ArgumentParser) -> None:
    parser.add_argument(
        '-k', metavar='EXPRESSION', type=compile_filter_expression,
        help='Only run tests whose ID matches this regular expression.',
    )
    parser.add_argument(
        '--parallel', metavar='WORKERS', default='auto',
        type=_validate_auto_or_positive_int,
        help='Number of parallel workers, or "auto" to use all CPUs.',
    )
    parser.add_argument(
        '--verbose', '-v', action='count', default=0,
        help='Print one line per test with a right-aligned status icon.',
    )
    parser.add_argument(
        '--exitfirst', '-x', action='store_true', default=False,
        help='Stop after first failure.',
    )
    parser.add_argument(
        'paths', nargs='*', metavar='PATHS',
        help='Test files, directories, or dotted module names, '
             'optionally followed by ::test_name.',
    )


def add_arguments(parser: ArgumentParser) -> None:
    add_run_arguments(parser)
    parser.add_argument(
        '--list', dest='list_only', action='store_true', default=False,
        help='List the selected tests without running them.',
    )


def main(args: Args) -> int:
    if args.list_only:
        return list_tests(args)
    return run(args)
