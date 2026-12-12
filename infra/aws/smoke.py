"""Validate the verified Oddyssey release from an operator's machine."""

import argparse
import json
import sys
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

RELEASE = Path(__file__).resolve().parents[2] / "data/releases/verified.v2.json"
ORIGIN = "http://localhost:3000"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def probe(base, wait):
    versions = json.loads(RELEASE.read_text(encoding="utf-8"))["versions"]
    require(versions["data_mode"] == "verified", "Expected a verified release")
    deadline = time.monotonic() + wait
    while True:
        try:
            with urlopen(base + "/health", timeout=5) as response:
                health = json.load(response)
            break
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(1)
    require(health["status"] == "ok" and health["versions"] == versions, "Health or release mismatch")
    print("GET /health passed", versions, flush=True)

    url = base + "/api/v1/rankings"
    request = Request(url, data=b"{}", headers={"Content-Type": "application/json", "Origin": ORIGIN})
    with urlopen(request, timeout=15) as response:
        allowed = response.headers.get("Access-Control-Allow-Origin")
        ranking = json.load(response)
    require(ranking["versions"] == versions, "Ranking release mismatch")
    require(len(ranking["ranked"]) == 20, "Expected 20 ranked candidates")
    print("POST /api/v1/rankings passed, 20 candidates", flush=True)

    preflight = Request(url, method="OPTIONS", headers={
        "Origin": ORIGIN,
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type",
    })
    with urlopen(preflight, timeout=5) as response:
        headers = response.headers
        require(headers.get("Access-Control-Allow-Origin") == ORIGIN, "Preflight origin mismatch")
        require("POST" in headers.get("Access-Control-Allow-Methods", ""), "POST blocked")
        require("content-type" in headers.get("Access-Control-Allow-Headers", "").lower(), "Header blocked")
    require(allowed == ORIGIN, "Ranking response origin mismatch")
    print("OPTIONS and POST allow", ORIGIN)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("base_url")
    parser.add_argument("--wait", type=int, default=0, help="Seconds to retry startup")
    args = parser.parse_args()
    try:
        probe(args.base_url.rstrip("/"), args.wait)
    except HTTPError as error:
        sys.exit(f"HTTP {error.code} on {error.url}: {error.read(160).decode(errors='replace')}")
    except (OSError, ValueError, KeyError) as error:
        sys.exit(f"Smoke check failed: {error}")
