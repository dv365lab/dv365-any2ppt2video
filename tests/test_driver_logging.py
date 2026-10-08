"""The native logger must drain stdout/stderr and preserve Windows argument boundaries."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(os.name == "nt" and shutil.which("powershell"), "Windows PowerShell required")
class NativeLoggingTests(unittest.TestCase):
    def test_both_pipes_arguments_and_nonzero_exit_are_logged(self):
        root = Path(__file__).resolve().parents[1]
        def quote(value):
            return "'" + str(value).replace("'", "''") + "'"
        with tempfile.TemporaryDirectory(prefix="native logger ") as directory:
            temp = Path(directory)
            fixture = temp / "fixture.py"
            fixture.write_text("import sys,json\nsys.stdout.write('O'*70000+'\\n')\n"
                               "sys.stderr.write('E'*70000+'\\n')\nprint(json.dumps(sys.argv[2:]))\n"
                               "sys.exit(int(sys.argv[1]))\n", encoding="utf-8")
            arguments = ["with spaces", 'with "quotes"', "trailing space slash \\", "", "中文路径"]
            for code in (0, 7):
                log = temp / f"native_{code}.log"
                script = temp / f"run_{code}.ps1"
                argv = ",".join(quote(value) for value in [fixture, str(code), *arguments])
                script.write_text("$ErrorActionPreference='Stop'\n"
                                  f". {quote(root / 'gpu_verify/native_process.ps1')}\n"
                                  "try {\n"
                                  f"Invoke-LoggedProcess -Executable {quote(sys.executable)} -ArgumentList @({argv}) "
                                  f"-LogPath {quote(log)}\nexit 0\n"
                                  "} catch { Write-Output $_.Exception.Message; exit 23 }\n",
                                  encoding="utf-8-sig")
                completed = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                                            "-File", str(script)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                           timeout=30)
                self.assertEqual(completed.returncode, 0 if code == 0 else 23,
                                 (completed.stdout[-2000:], completed.stderr[-2000:]))
                output = log.read_text(encoding="utf-8")
                self.assertIn("[stdout] " + "O" * 70000, output)
                self.assertIn("[stderr] " + "E" * 70000, output)
                self.assertIn("[stdout] " + json.dumps(arguments), output)
                self.assertIn(f"[exit] {code}", output)


if __name__ == "__main__":
    unittest.main()
