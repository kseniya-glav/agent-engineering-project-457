"""Behavioral verification: start the app copy with clean data and replay scenarios."""

from __future__ import annotations

import json
import math
import subprocess
import time
import uuid
from typing import Any

import httpx

from .workspace import Workspace, _app_env

SUPPORTED_ROUTES = ("/api/search", "/api/cart", "/api/orders")
SEARCH_TERMS = ("Книга", "бЛоКнОт", "not-a-product-739")


class VerificationError(Exception):
    def __init__(self, code: str, detail: str = ""):
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}")


def _free_port() -> int:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _wait_health(base: str, proc: subprocess.Popen, timeout_s: int = 30) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise VerificationError("VERIFICATION_FAILED", "app process exited during startup")
        try:
            resp = httpx.get(f"{base}/health", timeout=2)
            if resp.status_code == 200:
                return
        except httpx.HTTPError:
            time.sleep(0.2)
    raise VerificationError("VERIFICATION_FAILED", "app did not become healthy in time")


def _search_url_from_api_js(workspace: Workspace, term: str) -> str:
    """Build the search URL through the candidate's public/api.js (executed, not parsed)."""
    api_js = (workspace.root / "public" / "api.js").read_text(encoding="utf-8")
    script = f"{api_js}\nconsole.log(JSON.stringify(searchUrl({json.dumps(term)})))"
    proc = subprocess.run(
        ["node", "-e", script],
        cwd=workspace.root,
        capture_output=True,
        text=True,
        timeout=30,
        env=_app_env(),
        check=False,
    )
    if proc.returncode != 0:
        raise VerificationError("VERIFICATION_FAILED", f"searchUrl failed: {proc.stderr[-500:]}")
    for line in reversed(proc.stdout.splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, str) and value.startswith("/"):
            return value
    raise VerificationError("VERIFICATION_FAILED", "searchUrl did not return a path")


def _search_expectations(catalog: list[dict], term: str) -> list[int]:
    needle = term.lower()
    return [p["id"] for p in catalog if needle in p["name"].lower()]


def verify_app(workspace: Workspace, route: str, run_id: str | None = None) -> dict[str, Any]:
    """Independent scenario check on a fresh server: controls plus route targets."""
    if route not in SUPPORTED_ROUTES:
        raise VerificationError("UNSUPPORTED_ROUTE", route)
    rid = run_id or f"verification-{uuid.uuid4().hex[:8]}"
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    data_dir = workspace.root.parent / f"verify-data-{rid}"
    # The checked revision is the current commit of the copy: on the base it is
    # the initial SHA, on the candidate it is the verified local commit.
    checked_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=workspace.root, capture_output=True, text=True
    ).stdout.strip()
    env = _app_env()
    env.update(
        {
            "HOST": "127.0.0.1",
            "PORT": str(port),
            "DATA_DIR": str(data_dir),
            "RELEASE": checked_sha,
            "RUN_ID": rid,
        }
    )
    proc = subprocess.Popen(
        ["node", "src/server.ts"],
        cwd=workspace.root,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
    )
    checks: list[dict[str, Any]] = []
    try:
        _wait_health(base, proc)
        with httpx.Client(timeout=15, headers={"x-run-id": rid}) as client:
            checks.append(_control_catalog(client, base))
            catalog_resp = client.get(f"{base}/api/products")
            catalog = catalog_resp.json().get("products", [])
            first = catalog[0] if catalog else {"id": 0, "name": "", "price": 0}
            checks.append(_control_cart(client, base, first))
            checks.append(_control_coupon(client, base, first))
            targets = _route_targets(client, base, workspace, route, catalog, first)
            checks.extend(targets)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        import shutil

        shutil.rmtree(data_dir, ignore_errors=True)
    targets = [c for c in checks if c["name"].startswith("target:")]
    controls = [c for c in checks if c["name"].startswith("control:")]
    return {
        "passed": all(c["passed"] for c in checks),
        "targetPassed": len([c for c in targets if c["passed"]]) == 3 and len(targets) == 3,
        "controlsPassed": all(c["passed"] for c in controls),
        "release": checked_sha,
        "runId": rid,
        "errors": len([c for c in targets if not c["passed"]]),
        "successes": len([c for c in targets if c["passed"]]),
        "checks": checks,
    }


def _check(name: str, ok: bool) -> dict[str, Any]:
    return {"name": name, "status": "passed" if ok else "failed", "passed": ok}


def _control_catalog(client: httpx.Client, base: str) -> dict[str, Any]:
    resp = client.get(f"{base}/api/products")
    ok = resp.status_code == 200 and len(resp.json().get("products", [])) == 3
    return _check("control:catalog", ok)


def _control_cart(client: httpx.Client, base: str, first: dict) -> dict[str, Any]:
    resp = client.get(f"{base}/api/cart")
    body = resp.json() if resp.status_code == 200 else {}
    ok = (
        resp.status_code == 200
        and body.get("total") == first["price"]
        and len(body.get("lines", [])) == 1
    )
    return _check("control:cart", ok)


def _control_coupon(client: httpx.Client, base: str, first: dict) -> dict[str, Any]:
    expected = math.floor(first["price"] * 0.9 + 0.5)
    resp = client.post(
        f"{base}/api/orders",
        json={"items": [{"productId": first["id"], "quantity": 1}], "coupon": "WELCOME"},
    )
    body = resp.json() if resp.status_code < 500 else {}
    ok = resp.status_code == 201 and body.get("total") == expected
    return _check("control:coupon", ok)


def _route_targets(
    client: httpx.Client,
    base: str,
    workspace: Workspace,
    route: str,
    catalog: list[dict],
    first: dict,
) -> list[dict[str, Any]]:
    if route == "/api/search":
        return _search_targets(client, base, workspace, catalog)
    if route == "/api/cart":
        return _cart_targets(client, base, first)
    return _order_targets(client, base, first)


def _search_targets(
    client: httpx.Client, base: str, workspace: Workspace, catalog: list[dict]
) -> list[dict[str, Any]]:
    results = []
    for index, term in enumerate(SEARCH_TERMS):
        path = _search_url_from_api_js(workspace, term)
        resp = client.get(f"{base}{path}")
        expected = _search_expectations(catalog, term)
        got = [p["id"] for p in resp.json().get("products", [])] if resp.status_code == 200 else []
        results.append(_check(f"target:search:{index}", got == expected))
    return results


def _cart_targets(client: httpx.Client, base: str, first: dict) -> list[dict[str, Any]]:
    results = []
    for index in range(3):
        resp = client.get(f"{base}/api/cart?saved=1")
        body = resp.json() if resp.status_code == 200 else {}
        lines = body.get("lines", [])
        ok = (
            resp.status_code == 200
            and body.get("total") == first["price"]
            and len(lines) == 1
            and lines
            and lines[0].get("productId") == first["id"]
        )
        results.append(_check(f"target:cart:{index}", ok))
    return results


def _order_targets(client: httpx.Client, base: str, first: dict) -> list[dict[str, Any]]:
    results = []
    for index, quantity in enumerate((1, 2, 3), start=1):
        resp = client.post(
            f"{base}/api/orders",
            json={"items": [{"productId": first["id"], "quantity": quantity}]},
        )
        body = resp.json() if resp.status_code < 500 else {}
        expected = first["price"] * quantity
        order_id = body.get("id")
        ok = resp.status_code == 201 and body.get("total") == expected and isinstance(order_id, int)
        results.append(_check(f"target:order:{index}", ok))
    return results
