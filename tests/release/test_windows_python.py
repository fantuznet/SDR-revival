"""The compiled Python code of the Windows bundle must fit on the next PC too (#430)."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "packaging" / "windows" / "compile_python.py"


def run(*args):
    r = subprocess.run([sys.executable, "-I", SCRIPT, *args], capture_output=True, text=True)
    return r.returncode, r.stdout


class CompiledPython(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        for i in range(39):
            (self.folder / f"part{i}.py").write_text(f"VALUE = {i}\n")

    def loaded(self):
        """What Python says it does with part0 (-v), without writing anything."""
        r = subprocess.run(
            [sys.executable, "-B", "-v", "-c", "import part0"],
            capture_output=True,
            text=True,
            env={**os.environ, "PYTHONPATH": str(self.folder)},
        )
        return [line for line in r.stderr.splitlines() if "part0" in line]

    def test_another_time_changes_nothing(self):
        # A template that is no Python, as some packages have.
        (self.folder / "template.py").write_text("def ${name}(:\n")
        self.assertEqual(run(self.folder)[0], 0)
        for source in self.folder.glob("*.py"):
            os.utime(source, (1_600_000_000, 1_600_000_000))  # what a ZIP does
        code, told = run("--check", self.folder)
        self.assertEqual((code, told), (0, f"{self.folder}: 39 of 40 Python files are compiled\n"))
        self.assertTrue(any("matches" in line for line in self.loaded()), self.loaded())

    def test_a_changed_file_is_noticed(self):
        run(self.folder)
        (self.folder / "part0.py").write_text("VALUE = 'conda-unpack was here'\n")
        self.assertIn("38 of 39", run("--check", self.folder)[1])
        self.assertFalse(any("matches" in line for line in self.loaded()), self.loaded())

    def test_code_compiled_by_time_does_not_count(self):
        subprocess.run([sys.executable, "-m", "compileall", "-q", self.folder], check=True)
        self.assertEqual(run("--check", self.folder)[0], 1)

    def test_an_empty_folder_is_a_fault(self):
        self.assertEqual(run("--check", self.folder / "nothing")[0], 1)


if __name__ == "__main__":
    unittest.main()
