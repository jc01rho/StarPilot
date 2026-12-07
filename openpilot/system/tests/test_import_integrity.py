import ast
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
SOURCE = REPO / 'openpilot'
MOVED_PACKAGES = ('cereal', 'common', 'selfdrive', 'system', 'starpilot')
COMPILED_SUFFIXES = ('.py', '.so')
PROCESS_CONFIG = SOURCE / 'system' / 'manager' / 'process_config.py'
PYTHON_PROCESS_CLASSES = ('PythonProcess', 'DaemonProcess', 'ModeldProcess', 'JetlinkProcess')


def _registered_modules() -> list[tuple[str, str]]:
  tree = ast.parse(PROCESS_CONFIG.read_text(encoding='utf-8'))
  found: list[tuple[str, str]] = []
  for node in ast.walk(tree):
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in PYTHON_PROCESS_CLASSES:
      name, module = node.args[0], node.args[1]
      if not (isinstance(name, ast.Constant) and isinstance(module, ast.Constant)):
        raise AssertionError(f'process_config.py:{node.lineno} is not a literal registration')
      if not (isinstance(name.value, str) and isinstance(module.value, str)):
        raise AssertionError(f'process_config.py:{node.lineno} is not a string registration')
      found.append((name.value, module.value))
  return found


def _module_exists(dotted: str, *, type_only: bool = False) -> bool:
  target = REPO.joinpath(*dotted.split('.'))
  if target.is_dir():
    return True
  suffixes = COMPILED_SUFFIXES + (('.pyi',) if type_only else ())
  return any(target.with_suffix(suffix).exists() for suffix in suffixes) or bool(list(target.parent.glob(f'{target.name}.*.so')))


def _catches_import_error(node: ast.Try) -> bool:
  names = {'ImportError', 'ModuleNotFoundError', 'Exception', 'BaseException'}
  for handler in node.handlers:
    if handler.type is None:
      return True
    caught = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    if any(isinstance(c, ast.Name) and c.id in names for c in caught):
      return True
  return False


def _absolute_imports(path: Path):
  tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
  optional: set[int] = set()
  type_only: set[int] = set()
  type_names = {alias.asname or alias.name: node.lineno for node in tree.body
                if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module == 'typing'
                for alias in node.names if alias.name == 'TYPE_CHECKING'}
  typing_names = {alias.asname or alias.name: node.lineno for node in tree.body
                  if isinstance(node, ast.Import) for alias in node.names if alias.name == 'typing'}
  assigned = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del))}
  assigned.update(node.arg for node in ast.walk(tree) if isinstance(node, ast.arg))
  assigned.update(node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)))
  assigned.update(node.name for node in ast.walk(tree) if isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and node.name)
  assigned.update(node.rest for node in ast.walk(tree) if isinstance(node, ast.MatchMapping) and node.rest)
  for node in ast.walk(tree):
    if isinstance(node, ast.Import):
      assigned.update(alias.asname or alias.name.split('.')[0] for alias in node.names
                      if alias.name != 'typing' or (alias.asname or alias.name) in type_names)
    elif isinstance(node, ast.ImportFrom):
      if any(alias.name == '*' for alias in node.names):
        assigned.update(type_names)
        assigned.update(typing_names)
      assigned.update(alias.asname or alias.name for alias in node.names
                      if node.level != 0 or node.module != 'typing' or alias.name != 'TYPE_CHECKING' or
                      (alias.asname or alias.name) in typing_names)
    elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.attr == 'TYPE_CHECKING' and \
        isinstance(node.ctx, (ast.Store, ast.Del)):
      assigned.add(node.value.id)
  for node in ast.walk(tree):
    if isinstance(node, ast.Try) and _catches_import_error(node):
      optional.update(id(child) for stmt in node.body for child in ast.walk(stmt))
    elif isinstance(node, ast.If) and (
      isinstance(node.test, ast.Name) and node.test.id not in assigned and type_names.get(node.test.id, node.lineno) < node.lineno or
      isinstance(node.test, ast.Attribute) and isinstance(node.test.value, ast.Name) and
      node.test.value.id not in assigned and typing_names.get(node.test.value.id, node.lineno) < node.lineno and node.test.attr == 'TYPE_CHECKING'
    ):
      type_only.update(id(child) for stmt in node.body for child in ast.walk(stmt))
  for node in ast.walk(tree):
    if id(node) in optional:
      continue
    if isinstance(node, ast.Import):
      for alias in node.names:
        yield node.lineno, alias.name, id(node) in type_only
    elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
      yield node.lineno, node.module, id(node) in type_only


def _python_files():
  return sorted(p for p in SOURCE.rglob('*.py') if '__pycache__' not in p.parts and 'vendor' not in p.parts)


def _scan():
  legacy, unresolved = [], []
  for path in _python_files():
    try:
      imports = list(_absolute_imports(path))
    except SyntaxError as e:
      unresolved.append(f'{path.relative_to(REPO)}: syntax error {e}')
      continue
    for lineno, module, type_only in imports:
      top = module.split('.')[0]
      where = f'{path.relative_to(REPO)}:{lineno}'
      if top in MOVED_PACKAGES:
        legacy.append(f'{where} imports {module} (use openpilot.{module})')
      elif top == 'openpilot' and not _module_exists(module, type_only=type_only):
        unresolved.append(f'{where} imports missing module {module}')
  return legacy, unresolved


@pytest.fixture(scope='module')
def scan():
  return _scan()


def test_no_pre_nesting_import_names(scan):
  legacy, _ = scan
  assert not legacy, 'imports still use the layout from before the move into openpilot/:\n' + '\n'.join(legacy)


def test_every_openpilot_import_resolves(scan):
  _, unresolved = scan
  assert not unresolved, 'openpilot imports that do not resolve to a file:\n' + '\n'.join(unresolved)


def test_type_checking_stub_does_not_resolve_runtime_imports_or_processes(tmp_path, monkeypatch):
  source = tmp_path / 'openpilot'
  source.mkdir()
  (source / 'type_stub.pyi').write_text('class Thing: ...\n', encoding='utf-8')
  (source / 'cython_only.pyx').write_text('', encoding='utf-8')
  (source / 'declarations_only.pxd').write_text('', encoding='utf-8')
  (source / 'typed.py').write_text(
    'from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n  from openpilot.type_stub import Thing\n' +
    'import typing\nif typing.TYPE_CHECKING:\n  from openpilot.type_stub import Thing\n' +
    'from typing import TYPE_CHECKING as TC\nif TC:\n  from openpilot.type_stub import Thing\n', encoding='utf-8')
  (source / 'pretend.py').write_text(
    'TYPE_CHECKING = True\nif TYPE_CHECKING:\n  from openpilot.type_stub import Thing\n', encoding='utf-8')
  (source / 'runtime.py').write_text(
    'from openpilot.type_stub import Thing\nfrom openpilot.cython_only import Thing\n' +
    'from openpilot.declarations_only import Thing\n', encoding='utf-8')
  monkeypatch.setitem(globals(), 'REPO', tmp_path)
  monkeypatch.setitem(globals(), 'SOURCE', source)

  legacy, unresolved = _scan()
  assert legacy == []
  assert unresolved == ['openpilot/pretend.py:3 imports missing module openpilot.type_stub',
                        'openpilot/runtime.py:1 imports missing module openpilot.type_stub',
                        'openpilot/runtime.py:2 imports missing module openpilot.cython_only',
                        'openpilot/runtime.py:3 imports missing module openpilot.declarations_only']
  assert not _module_exists('openpilot.type_stub')
  assert not _module_exists('openpilot.cython_only')
  assert not _module_exists('openpilot.declarations_only')
  with pytest.raises(AssertionError, match='stub_process registered module'):
    test_managed_process_module_exists('stub_process', 'openpilot.type_stub')


@pytest.mark.parametrize(('binding', 'condition'), [
  ('from typing import TYPE_CHECKING\ndef TYPE_CHECKING(): return False', 'TYPE_CHECKING'),
  ('from typing import TYPE_CHECKING\nclass TYPE_CHECKING: pass', 'TYPE_CHECKING'),
  ('from typing import TYPE_CHECKING\nfrom pathlib import Path as TYPE_CHECKING', 'TYPE_CHECKING'),
  ('import typing\nclass typing: TYPE_CHECKING = True', 'typing.TYPE_CHECKING'),
])
def test_shadowed_type_checking_import_is_checked_at_runtime(tmp_path, monkeypatch, binding, condition):
  source = tmp_path / 'openpilot'
  source.mkdir()
  (source / '__init__.py').write_text('', encoding='utf-8')
  (source / 'type_stub.pyi').write_text('class Thing: ...\n', encoding='utf-8')
  app = source / 'app.py'
  app.write_text(f'{binding}\nif {condition}:\n  from openpilot.type_stub import Thing\n', encoding='utf-8')
  monkeypatch.setitem(globals(), 'REPO', tmp_path)
  monkeypatch.setitem(globals(), 'SOURCE', source)
  monkeypatch.setenv('PYTHONPATH', str(tmp_path))

  _, unresolved = _scan()
  assert unresolved == ['openpilot/app.py:4 imports missing module openpilot.type_stub']
  process = subprocess.run([sys.executable, str(app)], capture_output=True, text=True, check=False)
  assert process.returncode != 0 and 'ModuleNotFoundError' in process.stderr


def test_process_registrations_are_found():
  assert len(_registered_modules()) >= 50


@pytest.mark.parametrize('name,module', _registered_modules(), ids=lambda v: str(v))
def test_managed_process_module_exists(name, module):
  assert module.split('.')[0] == 'openpilot', f'{name} registered with pre-nesting name {module}'
  assert _module_exists(module), f'{name} registered module {module} has no file'
