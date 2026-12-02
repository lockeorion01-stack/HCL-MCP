"""Maintain an existing worker using only Python's standard library.

This script must not import hcl_mcp, initialize state, or launch a worker: it is
also used when the installed application or its managed environment is broken.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import time
from multiprocessing import AuthenticationError
from multiprocessing.connection import Client
from pathlib import Path


class MaintenanceError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def worker_lock_available(home):
    try:
        stream = (home / "worker.lock").open("r+b")
    except FileNotFoundError:
        return True
    with stream:
        if os.name == "nt":
            import msvcrt

            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                return False
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            try:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
    return True


def exchange(home, key, method):
    identity = hashlib.sha256(str(home).encode()).hexdigest()[:20]
    endpoint, family = (
        (rf"\\.\pipe\hcl-mcp-{identity}", "AF_PIPE")
        if os.name == "nt"
        else (str(home / "worker.sock"), "AF_UNIX")
    )
    try:
        with Client(endpoint, family=family, authkey=key) as connection:
            connection.send_bytes(
                json.dumps({"version": 1, "method": method, "params": {}}).encode()
            )
            if not connection.poll(5):
                raise MaintenanceError("WORKER_TIMEOUT", "Existing worker did not reply")
            response = json.loads(connection.recv_bytes(8 * 1024 * 1024))
    except AuthenticationError as exc:
        raise MaintenanceError(
            "WORKER_AUTH_FAILED", "Existing worker rejected this state's IPC key"
        ) from exc
    except (OSError, EOFError) as exc:
        raise MaintenanceError(
            "WORKER_NOT_RESPONDING", "Worker lock is held, but its IPC endpoint is unavailable"
        ) from exc
    if not response.get("ok"):
        error = response.get("error", {})
        raise MaintenanceError(error.get("code", "WORKER_ERROR"), error.get("message", ""))
    return response["result"]


def maintain(home, action, timeout=90):
    home = Path(home).resolve()
    result = {"state_dir": str(home)}
    if worker_lock_available(home):
        return {**result, "status": "not_running"}
    try:
        key = (home / "ipc.key").read_bytes()
    except FileNotFoundError as exc:
        raise MaintenanceError(
            "WORKER_IPC_KEY_MISSING", "Worker lock is held, but ipc.key is missing"
        ) from exc
    info = exchange(home, key, "hcl_inspect_environment")
    result["worker"] = info
    if action == "inspect":
        return {**result, "status": "running"}
    exchange(home, key, "worker_shutdown")
    deadline = time.monotonic() + timeout
    while not worker_lock_available(home):
        if time.monotonic() >= deadline:
            raise MaintenanceError(
                "WORKER_STOP_TIMEOUT",
                "Shutdown requested; worker is still draining. No process was killed. "
                "Wait for its tasks and inspect again.",
            )
        time.sleep(0.1)
    return {**result, "status": "stopped", "shutdown_confirmed": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True)
    parser.add_argument("action", choices=("inspect", "stop"))
    args = parser.parse_args()
    try:
        result = maintain(args.home, args.action)
    except MaintenanceError as exc:
        result = {"error": {"code": exc.code, "message": str(exc)}}
    print(json.dumps(result, ensure_ascii=False))
    return 1 if "error" in result else 0


if __name__ == "__main__":
    raise SystemExit(main())
