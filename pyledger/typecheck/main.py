'''Check types of Python code in pyledger.'''

import sys
from pathlib import Path
from subprocess import run

VENV_BIN_DIRECTORY = Path(__file__).parent.parent.parent / '.venv' / 'bin'


def main(_) -> int:
    color = 'always' if sys.stdout.isatty() else 'never'
    result = run(
        [
            str(VENV_BIN_DIRECTORY / 'pyrefly'),
            'check',
            f'--color={color}',
            '--min-severity=warn',
            '--summary=none',
        ],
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
