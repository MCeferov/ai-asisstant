"""Run every tests/test_*.py file: `py -3.12 tests/run_all.py`.

The test files are plain scripts (no pytest dependency); each runs in its own
process so a test that patches a module cannot leak into another file.
"""

import subprocess
import sys
from pathlib import Path

here = Path(__file__).resolve().parent
failed = []
for path in sorted(here.glob("test_*.py")):
    proc = subprocess.run([sys.executable, str(path)], capture_output=True, text=True,
                          encoding="utf-8", errors="replace",
                          env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"})
    passed = proc.stdout.count("  PASS  ")
    status = "ok" if proc.returncode == 0 else "FAILED"
    print(f"{status:6} {path.name:28} {passed:3} passed")
    if proc.returncode != 0:
        failed.append(path.name)
        print("\n".join(line for line in proc.stdout.splitlines() if "FAIL" in line))
print(f"\n{'ALL PASSED' if not failed else 'FAILED: ' + ', '.join(failed)}")
sys.exit(1 if failed else 0)
