import sys
from pathlib import Path
import subprocess
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support


if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit("usage: python3 -I tests/test.py ./nvc-test ./nvc")
    support.BINARY = str(Path(sys.argv.pop(1)).resolve())
    production = str(Path(sys.argv.pop(1)).resolve())
    version = subprocess.run([production, "--version"], env=support.test_env(),
                             capture_output=True, timeout=5)
    if version.returncode or not version.stdout.startswith(b"nvc "):
        raise SystemExit(f"production binary required: {production}")
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "invalid.ini"
        path.write_text("[bad]\nsource=unknown\n")
        invalid = subprocess.run([production, "-c", str(path)], env=support.test_env(),
                                 capture_output=True, timeout=5)
        if invalid.returncode != 1 or invalid.stdout or b"invalid source configuration" not in invalid.stderr:
            raise SystemExit("production binary accepted invalid configuration")
    try:
        version = subprocess.run([support.BINARY, "--version"], env=support.test_env(),
                                 capture_output=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise SystemExit(f"cannot identify test binary: {error}")
    if version.returncode or not version.stdout.startswith(b"nvc-test "):
        raise SystemExit(f"fixture binary required: {support.BINARY}")
    if len(sys.argv) == 1:
        sys.argv.extend(["discover", "-s", str(Path(__file__).resolve().parent), "-p", "test_*.py"])
    unittest.main(module=None)
