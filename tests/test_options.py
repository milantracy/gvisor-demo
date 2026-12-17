"""demo.py start and options."""

import ast
import contextlib
import io
import subprocess
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import demo  # noqa: E402

REMOVED = ["--workdir", "--reference", "--runs", "--burst", "--churn-levels",
           "--churn-seconds", "--cr-mb", "--clones", "--step", "--parallel",
           "--probes", "--sample-interval", "--idle-window",
           "--activity-width"]


def args_reads():
    """Return each name that the code reads as args.<name>, with its file."""
    found = set()
    for path in [REPO / "demo.py", *sorted((REPO / "gvdemo").rglob("*.py"))]:
        for node in ast.walk(ast.parse(path.read_text())):
            if (isinstance(node, ast.Attribute)
                    and isinstance(node.value, ast.Name)
                    and node.value.id == "args"
                    # runsc.py has a list named args.
                    and node.attr not in dir(list)):
                found.add((node.attr, path.relative_to(REPO)))
    return found


class StartTest(unittest.TestCase):
    def test_no_rich(self):
        # -S: no site-packages, so no rich. A clear message, not a traceback.
        r = subprocess.run([sys.executable, "-S", "-I",
                            str(REPO / "demo.py"), "--help"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("rich is missing: run `uv sync`", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_isolated(self):
        # -I does not put the script's folder on sys.path (Python 3.11+).
        r = subprocess.run([sys.executable, "-I", str(REPO / "demo.py"),
                            "--help"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


class OptionsTest(unittest.TestCase):
    def test_removed_options_rejected(self):
        for opt in REMOVED:
            with self.subTest(opt), \
                    contextlib.redirect_stderr(io.StringIO()) as err, \
                    self.assertRaises(SystemExit) as e:
                demo.parse_args([f"{opt}=1"])
            self.assertEqual(e.exception.code, 2)
            self.assertIn("unrecognized arguments", err.getvalue())

    def test_scenes(self):
        self.assertEqual(demo.parse_args([]).scenes, [])  # all scenes
        self.assertEqual(demo.parse_args(["intro", "cr"]).scenes,
                         ["intro", "cr"])
        with contextlib.redirect_stderr(io.StringIO()) as err, \
                self.assertRaises(SystemExit) as e:
            demo.parse_args(["intro", "nope"])
        self.assertEqual(e.exception.code, 2)
        self.assertIn("unknown scene: nope", err.getvalue())

    def test_code_reads_only_known_options(self):
        # A scene that reads a removed option fails only when it runs.
        known = set(vars(demo.parse_args([])))
        unknown = sorted((name, str(f)) for name, f in args_reads()
                         if name not in known)
        self.assertEqual(unknown, [])

    def test_scan_finds_reads(self):
        self.assertIn(("kiosk", Path("demo.py")), args_reads())


if __name__ == "__main__":
    unittest.main()
