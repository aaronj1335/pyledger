'''Audit the project's locked dependencies for known security advisories.'''

import sys
from argparse import ArgumentParser
from os import environ
from pathlib import Path
from subprocess import PIPE, STDOUT, run  # ruff: ignore[suspicious-subprocess-import]

AUDIT_SCRIPT = Path(__file__).parent.parent.parent / 'bin' / 'audit'
_ALLOWED_ENV_KEYS = frozenset({
    'HOME',
    'HTTP_PROXY',
    'HTTPS_PROXY',
    'LANG',
    'LC_ALL',
    'NO_PROXY',
    'PATH',
    'SSL_CERT_DIR',
    'SSL_CERT_FILE',
    'TEMP',
    'TMP',
    'TMPDIR',
    'USER',
    'UV_CACHE_DIR',
    'XDG_CACHE_HOME',
    'http_proxy',
    'https_proxy',
    'no_proxy',
})


def add_arguments(parser: ArgumentParser) -> None:
    del parser


def main(_: object) -> int:
    env = {k: v for k, v in environ.items() if k in _ALLOWED_ENV_KEYS}
    process = run(  # ruff: ignore[subprocess-without-shell-equals-true]
        (str(AUDIT_SCRIPT),),
        env=env,
        stdout=PIPE,
        stderr=STDOUT,
        text=True,
        check=False,
    )
    if process.returncode:
        sys.stderr.write(process.stdout)
    return process.returncode
