"""Exercise the exact image before pushing it to ECR. Requires Docker."""

import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

SMOKE = Path(__file__).with_name("smoke.py")
RELEASE = "/app/data/releases/verified.v2.json"


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, timeout=60).strip()


@contextmanager
def container(image, release=RELEASE, origin="http://localhost:3000"):
    identifier = docker(
        "run", "-d", "-p", "127.0.0.1::8000",
        "-e", "ODD_DATA_MODE=verified",
        "-e", f"ODD_DATA_RELEASE={release}",
        "-e", f"ODD_ALLOWED_ORIGINS={origin}",
        image,
    )
    try:
        yield identifier
    finally:
        docker("rm", "-f", identifier)


def smoke(identifier, *, expect_cors_failure=False):
    endpoint = docker("port", identifier, "8000/tcp")
    result = subprocess.run(
        [sys.executable, str(SMOKE), f"http://{endpoint}", "--wait", "30"],
        capture_output=True, text=True, timeout=65,
    )
    print(result.stdout, result.stderr, flush=True)
    expected_error = f"HTTP 400 on http://{endpoint}/api/v1/rankings: Disallowed CORS origin"
    if not expect_cors_failure:
        result.check_returncode()
    elif result.returncode != 1 or expected_error not in result.stderr:
        raise RuntimeError("Expected the CORS preflight to fail")


def rehearse(image):
    with container(image) as baseline:
        smoke(baseline)
        with container(image, release="/app/data/releases/missing.json") as broken:
            code = docker("wait", broken)
            logs = subprocess.check_output(["docker", "logs", broken], stderr=subprocess.STDOUT, text=True)
            if code == "0" or "FileNotFoundError" not in logs or "/app/data/releases/missing.json" not in logs:
                raise RuntimeError(f"Unexpected startup result: {code}\n{logs}")
            print("Startup rejected missing.json with FileNotFoundError", flush=True)
        smoke(baseline)
    with container(image, origin="http://localhost:3001") as wrong_origin:
        smoke(wrong_origin, expect_cors_failure=True)
    with container(image) as restored:
        smoke(restored)


if __name__ == "__main__":
    rehearse(sys.argv[1])
