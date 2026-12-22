'''Run ruff lint against Python code in pyledger.'''

from argparse import ArgumentParser
from os import environ
from pathlib import Path
from subprocess import run  # ruff: ignore[suspicious-subprocess-import]

VENV_BIN_DIRECTORY = Path(__file__).parent.parent.parent / '.venv' / 'bin'
_ALLOWED_ENV_KEYS = frozenset({
    'FORCE_COLOR',
    'HOME',
    'LANG',
    'LC_ALL',
    'NO_COLOR',
    'PATH',
    'TEMP',
    'TERM',
    'TMP',
    'TMPDIR',
    'USER',
    'XDG_CACHE_HOME',
    'XDG_CONFIG_HOME',
})


def add_arguments(parser: ArgumentParser) -> None:
    parser.add_argument(
        '--fix', '-f', action='store_true',
        help='Fix issues (where possible).',
    )


def main(args) -> int:
    command = [str(VENV_BIN_DIRECTORY / 'ruff'), 'check', '--quiet']
    if getattr(args, 'fix', False):
        command += ['--fix']
    env = {k: v for k, v in environ.items() if k in _ALLOWED_ENV_KEYS}
    return run(  # ruff: ignore[subprocess-without-shell-equals-true]
        command, env=env, check=False,
    ).returncode
