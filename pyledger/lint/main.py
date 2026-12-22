'''Run ruff lint against Python code in pyledger.'''

from argparse import ArgumentParser
from os import environ
from pathlib import Path
from subprocess import run

VENV_BIN_DIRECTORY = Path(__file__).parent.parent.parent / '.venv' / 'bin'


def add_arguments(parser: ArgumentParser) -> None:
    parser.add_argument(
        '--fix', '-f', action='store_true',
        help='Fix issues (where possible).',
    )


def main(args) -> int:
    command = [str(VENV_BIN_DIRECTORY / 'ruff'), 'check', '--quiet']
    if getattr(args, 'fix', False):
        command += ['--fix']
    return run(command, env=environ, check=False).returncode
