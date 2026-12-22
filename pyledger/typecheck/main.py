'''Check types of Python code in pyledger.'''

import sys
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


def main(_) -> int:
    color = 'always' if sys.stdout.isatty() else 'never'
    env = {k: v for k, v in environ.items() if k in _ALLOWED_ENV_KEYS}
    result = run(  # ruff: ignore[subprocess-without-shell-equals-true]
        [
            str(VENV_BIN_DIRECTORY / 'pyrefly'),
            'check',
            f'--color={color}',
            '--min-severity=warn',
            '--summary=none',
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    sys.stdout.write(result.stdout)
    sys.stderr.writelines(
        line for line in result.stderr.splitlines(keepends=True)
        if 'Checking project configured at' not in line
    )
    return result.returncode or int(bool(result.stdout.strip()))
