import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONPATH": str(ROOT)}
failed = []

for path in sorted(TESTS.glob("check_*.py")):
    print(f"\n=== {path.name} ===", flush=True)
    result = subprocess.run(
        [sys.executable, "-B", str(path)],
        cwd=str(ROOT),
        env=env,
    )
    if result.returncode != 0:
        failed.append(path.name)

print()
if failed:
    print("FAILED:", ", ".join(failed))
    raise SystemExit(1)
print("ALL OK")
