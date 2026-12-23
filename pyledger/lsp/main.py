'''Run the Beancount Language Server Protocol (LSP) server over stdio.'''

from argparse import ArgumentParser, Namespace

from . import add_lsp_arguments, run_server


def add_arguments(parser: ArgumentParser) -> None:
    add_lsp_arguments(parser)


def main(args: Namespace) -> int:
    del args
    return run_server()
