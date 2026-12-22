import io
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from ..check import run_check


def _bean_check_bin() -> str:
    return str(Path(sys.executable).parent / 'bean-check')


def test_bean_check_success() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        ledger = Path(tmpdir) / 'ok.beancount'
        ledger.write_text(
            '''\
2013-01-01 open Expenses:Restaurant
2013-01-01 open Assets:Cash

2014-03-02 * "Something"
  Expenses:Restaurant   50.02 USD
  Assets:Cash
''',
        )
        stdout = io.StringIO()
        stderr = io.StringIO()
        assert run_check(ledger, stdout=stdout, stderr=stderr) == 0
        assert not stdout.getvalue()
        assert not stderr.getvalue()

        proc = subprocess.run(
            [_bean_check_bin(), str(ledger)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0
        assert not proc.stdout
        assert not proc.stderr


def test_bean_check_failure_matches_upstream() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        ledger = Path(tmpdir) / 'bad.beancount'
        ledger.write_text(
            '''\
2013-01-01 open Expenses:Restaurant
2013-01-01 open Assets:Cash

2014-03-02 * "Something"
  Expenses:Restaurant   50.02 USD
  Assets:Cash

2014-03-07 balance Assets:Cash  100 USD
''',
        )
        pl_proc = subprocess.run(
            [_bean_check_bin(), str(ledger)],
            capture_output=True,
            text=True,
            check=False,
        )
        bc_proc = subprocess.run(
            [sys.executable, '-m', 'beancount.scripts.check', str(ledger)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert pl_proc.returncode == 1
        assert bc_proc.returncode == 1
        assert not pl_proc.stdout
        assert not bc_proc.stdout
        assert pl_proc.stderr == bc_proc.stderr


def test_bean_check_json_matches_upstream() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        ledger = Path(tmpdir) / 'bad.beancount'
        ledger.write_text(
            '''\
2024-01-01 open Assets:Cash
2024-01-02 balance Assets:Cash  10 USD
''',
        )
        pl_proc = subprocess.run(
            [_bean_check_bin(), '--json', str(ledger)],
            capture_output=True,
            text=True,
            check=False,
        )
        bc_proc = subprocess.run(
            [sys.executable, '-m', 'beancount.scripts.check', '--json', str(ledger)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert pl_proc.returncode == 1
        assert not pl_proc.stderr
        assert pl_proc.stdout == bc_proc.stdout
        payload = json.loads(pl_proc.stdout)
        assert len(payload['errors']) == 1
        assert payload['errors'][0]['lineno'] == 2


def test_bean_check_auto_and_flags() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        ledger = Path(tmpdir) / 'auto.beancount'
        ledger.write_text(
            '''\
2014-03-02 * "Something"
  Expenses:Restaurant   50.02 USD
  Assets:Cash
''',
        )
        assert run_check(ledger, stderr=io.StringIO()) == 1

        stdout = io.StringIO()
        stderr = io.StringIO()
        assert run_check(ledger, auto=True, stdout=stdout, stderr=stderr) == 0
        assert not stdout.getvalue()
        assert not stderr.getvalue()

        proc = subprocess.run(
            [
                _bean_check_bin(),
                '--auto',
                '--no-cache',
                '--cache-filename',
                str(Path(tmpdir) / 'cache'),
                '--verbose',
                str(ledger),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0
        assert 'Operation:' in proc.stderr


def test_bean_check_missing_file() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        missing = str(Path(tmpdir) / 'missing.beancount')
        pl_proc = subprocess.run(
            [_bean_check_bin(), missing],
            capture_output=True,
            text=True,
            check=False,
        )
        bc_proc = subprocess.run(
            [sys.executable, '-m', 'beancount.scripts.check', missing],
            capture_output=True,
            text=True,
            check=False,
        )
        assert pl_proc.returncode == 1
        assert pl_proc.stderr == bc_proc.stderr
