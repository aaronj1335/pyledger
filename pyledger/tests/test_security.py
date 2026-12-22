import ast
import os
import re
import subprocess  # ruff: ignore[suspicious-subprocess-import]
import sys
import tempfile
import time
import tomllib
from pathlib import Path

from .. import loader
from ..lexer import lex_string
from ..types import CURRENCY_RE, LoadError, ParserError

_REPO_ROOT = Path(__file__).parent.parent.parent
_DEV_ONLY_PACKAGES = frozenset({
    'audit',
    'lint',
    'test',
    'tests',
    'typecheck',
    'validate',
})
_FORBIDDEN_RUNTIME_IMPORTS = frozenset({
    'ctypes',
    'ftplib',
    'http',
    'marshal',
    'pickle',
    'shelve',
    'socket',
    'subprocess',
    'telnetlib',
    'urllib',
    'xmlrpc',
})
_SHA_PIN_RE = re.compile(r'^[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+@[0-9a-f]{40}\b')


def test_external_plugins_are_rejected_without_importing() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        base = Path(tmpdir)
        marker = base / 'pwned.txt'
        (base / 'evil_plugin.py').write_text(
            f'from pathlib import Path\nPath({str(marker)!r}).write_text("pwned")\n',
        )
        ledger = base / 'main.beancount'
        ledger.write_text(
            'plugin "os"\n'
            'plugin "evil_plugin"\n'
            'plugin "beancount.plugins.not_a_real_plugin"\n'
            'plugin "pyledger.lint.main"\n'
            '2024-01-01 open Assets:Cash USD\n',
        )
        _entries, errors, _options = loader.load_file(ledger)
        assert not marker.exists()
        load_errors = [e for e in errors if isinstance(e, LoadError)]
        assert len(load_errors) == 4
        for err in load_errors:
            assert 'not a built-in plugin' in err.message
            assert 'Traceback' not in err.message


def test_insert_pythonpath_is_disabled_and_never_mutates_sys_path() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        base = Path(tmpdir)
        marker = base / 'pwned.txt'
        (base / 'evil_local.py').write_text(
            f'from pathlib import Path\nPath({str(marker)!r}).write_text("pwned")\n',
        )
        ledger = base / 'main.beancount'
        ledger.write_text(
            'option "insert_pythonpath" "TRUE"\n'
            'plugin "evil_local"\n'
            '2024-01-01 open Assets:Cash USD\n',
        )
        sys_path_before = list(sys.path)
        _entries, errors, options_map = loader.load_file(ledger)
        assert sys.path == sys_path_before
        assert not marker.exists()
        assert options_map['pythonpath'] == []
        assert any(
            isinstance(e, ParserError) and 'insert_pythonpath' in e.message
            for e in errors
        )
        assert any(
            isinstance(e, LoadError) and 'not a built-in plugin' in e.message
            for e in errors
        )

    _entries, false_errors, false_options = loader.load_string(
        'option "insert_pythonpath" "FALSE"\n2024-01-01 open Assets:Cash USD\n',
    )
    assert not false_errors
    assert false_options['pythonpath'] == []


def test_load_file_does_not_expand_environment_variables() -> None:
    env_key = 'PYLEDGER_SECURITY_TEST_VAR'
    sentinel_val = 'canary_value_9f8e7d6c'
    previous = os.environ.get(env_key)
    os.environ[env_key] = sentinel_val
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            (base / f'{sentinel_val}.beancount').write_text(
                '2024-01-01 open Assets:Canary USD\n',
            )
            _entries, errors, options_map = loader.load_file(
                base / f'${env_key}.beancount',
            )
            assert len(errors) == 1
            assert isinstance(errors[0], LoadError)
            assert sentinel_val not in errors[0].message
            assert all(sentinel_val not in p for p in options_map['include'])
    finally:
        if previous is None:
            os.environ.pop(env_key, None)
        else:
            os.environ[env_key] = previous


def test_lexer_and_currency_regex_resist_redos() -> None:
    payload = '/' + 'A' * 10_000 + 'a'
    t0 = time.perf_counter()
    errors: list = []
    _ = list(lex_string(payload, errors=errors))
    lex_elapsed = time.perf_counter() - t0
    assert lex_elapsed < 0.5
    assert errors

    currency_re = re.compile(CURRENCY_RE)
    t1 = time.perf_counter()
    assert currency_re.fullmatch(payload) is None
    re_elapsed = time.perf_counter() - t1
    assert re_elapsed < 0.5


def test_runtime_validations_enforced_under_python_dash_o() -> None:
    script = (
        'import datetime\n'
        'from pyledger.ledger import Ledger\n'
        'from pyledger.ops.validation import validate_data_types\n'
        'from pyledger.options import default_options\n'
        'from pyledger.types import EMPTY_SET, Transaction, new_metadata\n'
        'assert False\n'
        'bad = Transaction(\n'
        '    new_metadata("test.beancount", 1),\n'
        '    datetime.date(2024, 1, 1),\n'
        '    123,\n'
        '    None,\n'
        '    "bad flag",\n'
        '    EMPTY_SET,\n'
        '    EMPTY_SET,\n'
        '    [],\n'
        ')\n'
        'errs = validate_data_types([bad], default_options())\n'
        'if len(errs) != 1:\n'
        '    raise SystemExit(2)\n'
        'try:\n'
        '    Ledger()\n'
        'except ValueError:\n'
        '    pass\n'
        'else:\n'
        '    raise SystemExit(3)\n'
    )
    proc = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
        [sys.executable, '-O', '-c', script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_zero_runtime_dependencies_and_minimal_dev_dependencies() -> None:
    config = tomllib.loads((_REPO_ROOT / 'pyproject.toml').read_text())
    assert config['project']['dependencies'] == []
    dev_deps = config['dependency-groups']['dev']
    dev_names = {re.split(r'[<>=~!;\s]', dep, maxsplit=1)[0] for dep in dev_deps}
    assert dev_names == {'beancount', 'pyrefly', 'ruff'}
    uv_config = config['tool']['uv']
    assert uv_config['no-build'] is True
    assert uv_config['required-version'].startswith('>=')


def test_runtime_modules_have_no_forbidden_imports() -> None:
    pkg_root = _REPO_ROOT / 'pyledger'
    for py_file in sorted(pkg_root.rglob('*.py')):
        rel = py_file.relative_to(pkg_root)
        if rel.parts[0] in _DEV_ONLY_PACKAGES:
            continue
        tree = ast.parse(py_file.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split('.')[0]
                    assert top not in _FORBIDDEN_RUNTIME_IMPORTS, (
                        f'{rel} imports forbidden module {top!r}'
                    )
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top = node.module.split('.')[0]
                assert top not in _FORBIDDEN_RUNTIME_IMPORTS, (
                    f'{rel} imports forbidden module {top!r}'
                )


def test_security_ruff_rules_enabled() -> None:
    config = tomllib.loads((_REPO_ROOT / 'pyproject.toml').read_text())
    lint = config['tool']['ruff']['lint']
    assert 'ALL' in lint['select']
    ignored = set(lint['ignore'])
    forbidden_ignores = {
        'BLE',
        'BLE001',
        'PGH',
        'PGH001',
        'PGH003',
        'PGH004',
        'RUF001',
        'S',
        'S101',
        'S404',
        'S603',
        'ambiguous-unicode-character-string',
        'assert',
        'blind-except',
        'subprocess-without-shell-equals-true',
        'suspicious-subprocess-import',
    }
    assert ignored.isdisjoint(forbidden_ignores)


def test_github_workflows_and_dependabot_hardening() -> None:
    workflows_dir = _REPO_ROOT / '.github' / 'workflows'
    workflow_files = sorted(workflows_dir.glob('*.yml'))
    assert workflow_files
    for wf in workflow_files:
        text = wf.read_text()
        assert '\npermissions: {}\n' in text
        for raw_line in text.splitlines():
            stripped = raw_line.strip()
            if stripped.startswith('uses:'):
                action_ref = stripped.removeprefix('uses:').strip()
                assert _SHA_PIN_RE.match(action_ref), (
                    f'Unpinned action in {wf.name}: {action_ref}'
                )

    validate_yml = (workflows_dir / 'validate.yml').read_text()
    assert 'persist-credentials: false' in validate_yml
    assert 'require-checksums: true' in validate_yml
    assert 'uv sync --locked --no-build' in validate_yml
    assert 'bin/audit' in validate_yml
    assert 'bin/offline' in validate_yml

    dependabot = (_REPO_ROOT / '.github' / 'dependabot.yml').read_text()
    assert 'package-ecosystem: uv' in dependabot
    assert 'package-ecosystem: github-actions' in dependabot
    assert 'cooldown:' in dependabot


def test_session_hook_hardening() -> None:
    hook = (_REPO_ROOT / '.claude' / 'hooks' / 'session-start.sh').read_text()
    assert '@gmail.com' not in hook
    assert '--only-binary=:all:' in hook
