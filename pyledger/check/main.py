'''Parse, check and realize a beancount ledger.'''

from argparse import ArgumentParser, Namespace

from . import add_check_arguments, run_check


def add_arguments(parser: ArgumentParser) -> None:
    add_check_arguments(parser)


def main(args: Namespace) -> int:
    return run_check(
        args.filename,
        verbose=args.verbose,
        auto=args.auto,
        json_output=args.json_output,
    )
