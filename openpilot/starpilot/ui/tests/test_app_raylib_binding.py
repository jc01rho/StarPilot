"""Onroad UI code must draw through the app's Raylib binding, never the standalone pyray package.

pyray is a separate Raylib build with no window or GL context in the UI process; its first draw call
segfaults the UI (SIGSEGV, no Python traceback), so the failure only shows up as a UI restart onroad.
"""
import ast
from pathlib import Path

from openpilot.starpilot.ui.raylib import rl
import openpilot.starpilot.ui.onroad_traffic_signal as traffic_signal

UI_DIR = Path(__file__).resolve().parents[1]


def standalone_pyray_imports(path: Path):
  tree = ast.parse(path.read_text(), filename=str(path))
  for node in ast.walk(tree):
    if isinstance(node, ast.Import) and any(a.name == "pyray" or a.name.startswith("pyray.") for a in node.names):
      yield node.lineno
    elif (isinstance(node, ast.ImportFrom) and node.level == 0 and node.module is not None and
          (node.module == "pyray" or node.module.startswith("pyray."))):
      yield node.lineno


def test_ui_modules_do_not_import_standalone_pyray():
  offenders = [f"{path.relative_to(UI_DIR)}:{line}"
               for path in sorted(UI_DIR.rglob("*.py")) if "tests" not in path.parts
               for line in standalone_pyray_imports(path)]
  assert offenders == [], f"import Raylib from openpilot.starpilot.ui.raylib instead of pyray: {offenders}"


def test_traffic_signal_overlay_draws_through_the_app_binding():
  assert traffic_signal.rl is rl
