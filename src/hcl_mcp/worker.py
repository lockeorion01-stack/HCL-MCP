from __future__ import annotations

import argparse
import hashlib
import json
import multiprocessing.connection as ipc
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from multiprocessing import AuthenticationError

from filelock import FileLock

from hcl_mcp.backends import reap_device_processes
from hcl_mcp.config import Settings
from hcl_mcp.errors import DomainError
from hcl_mcp.service import Service

MAX_MESSAGE = 1_048_576


def address(settings):
    key = hashlib.sha256(str(settings.home).encode()).hexdigest()[:20]
    if os.name == "nt":
        return rf"\\.\pipe\hcl-mcp-{key}", "AF_PIPE"
    return str(settings.home / "worker.sock"), "AF_UNIX"


def ipc_key(settings):
    path = settings.home / "ipc.key"
    with FileLock(str(settings.home / "keys.lock"), timeout=10):
        if not path.exists():
            path.write_bytes(os.urandom(32))
            if os.name != "nt":
                path.chmod(0o600)
    return path.read_bytes()


class WorkerClient:
    def __init__(self, settings):
        self.settings = settings

    def _exchange(self, method, params):
        endpoint, family = address(self.settings)
        raw = json.dumps({"version": 1, "method": method, "params": params}).encode()
        if len(raw) > MAX_MESSAGE:
            raise DomainError("REQUEST_TOO_LARGE", "IPC request exceeds 1 MiB")
        with ipc.Client(endpoint, family=family, authkey=ipc_key(self.settings)) as connection:
            connection.send_bytes(raw)
            if not connection.poll(240):
                raise DomainError(
                    "WORKER_TIMEOUT", "Worker reply timed out; query job before retrying"
                )
            response = json.loads(connection.recv_bytes(MAX_MESSAGE * 8))
        if not response["ok"]:
            error = response["error"]
            raise DomainError(error["code"], error["message"], **error.get("details", {}))
        return response["result"]

    def ensure(self):
        try:
            self._exchange("hcl_inspect_environment", {})
            return
        except (OSError, EOFError):
            pass
        with FileLock(str(self.settings.home / "launch.lock"), timeout=25):
            try:
                self._exchange("hcl_inspect_environment", {})
                return
            except (OSError, EOFError):
                pass
            # MCP hosts can kill their Windows Job Object when a client closes.
            # Do not silently place a durable worker in that client-owned job.
            flags = (
                subprocess.CREATE_NO_WINDOW | subprocess.CREATE_BREAKAWAY_FROM_JOB
                if os.name == "nt"
                else 0
            )
            with (self.settings.home / "worker.log").open("ab") as logfile:
                try:
                    subprocess.Popen(
                        [
                            sys.executable,
                            "-X",
                            "utf8",
                            "-m",
                            "hcl_mcp.worker",
                            "--home",
                            str(self.settings.home),
                        ],
                        stdin=subprocess.DEVNULL,
                        stdout=logfile,
                        stderr=logfile,
                        creationflags=flags,
                        start_new_session=os.name != "nt",
                    )
                except OSError as exc:
                    if os.name == "nt" and exc.winerror == 5:
                        raise DomainError(
                            "WORKER_DETACH_UNAVAILABLE",
                            "Cannot start an independent Worker in this host. "
                            "Check executable permissions or run --prepare from a separate "
                            "local terminal before connecting the MCP client; "
                            "the host may forbid Windows Job Object breakaway.",
                        ) from exc
                    raise
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                try:
                    self._exchange("hcl_inspect_environment", {})
                    return
                except (OSError, EOFError):
                    time.sleep(0.1)
            raise DomainError("WORKER_START_FAILED", "Check the local worker.log")

    def call(self, method, **params):
        self.ensure()
        return self._exchange(method, params)

    def stop(self):
        return self._exchange("worker_shutdown", {})


def serve(settings):
    with FileLock(str(settings.home / "worker.lock"), timeout=0):
        reap_device_processes(settings)
        service = Service(settings)
        service.recover_interrupted()
        endpoint, family = address(settings)
        if family == "AF_UNIX":
            from pathlib import Path

            Path(endpoint).unlink(missing_ok=True)
        stopped = threading.Event()
        auth = ipc_key(settings)

        def wake():
            try:
                with ipc.Client(endpoint, family=family, authkey=auth):
                    pass
            except (OSError, EOFError):
                pass

        def handle(connection):
            with connection:
                try:
                    if not connection.poll(10):
                        return
                    request = json.loads(connection.recv_bytes(MAX_MESSAGE))
                    if request.get("version") != 1 or set(request) != {
                        "version",
                        "method",
                        "params",
                    }:
                        raise DomainError("INVALID_REQUEST", "Invalid IPC envelope")
                    if not isinstance(request["params"], dict):
                        raise DomainError("INVALID_REQUEST", "params must be an object")
                    if request["method"] == "worker_shutdown":
                        stopped.set()
                        result = {"status": "stopping"}
                        threading.Timer(0.1, wake).start()
                    else:
                        result = service.dispatch(request["method"], request["params"])
                    response = {"ok": True, "result": result}
                except DomainError as exc:
                    response = {"ok": False, "error": exc.as_dict()}
                except Exception as exc:
                    # Do not expose raw validation input, credentials or local stack traces.
                    response = {
                        "ok": False,
                        "error": {
                            "code": "INVALID_REQUEST"
                            if isinstance(exc, (TypeError, ValueError))
                            else "INTERNAL_ERROR",
                            "message": type(exc).__name__,
                        },
                    }
                try:
                    raw = json.dumps(response).encode()
                    if len(raw) > MAX_MESSAGE * 8:
                        raw = json.dumps(
                            {
                                "ok": False,
                                "error": {
                                    "code": "RESULT_TOO_LARGE",
                                    "message": "Use paginated results",
                                },
                            }
                        ).encode()
                    connection.send_bytes(raw)
                except (OSError, EOFError):
                    # A disconnected client does not cancel a durable job.
                    pass

        try:
            with ipc.Listener(endpoint, family=family, authkey=auth) as listener:
                with ThreadPoolExecutor(max_workers=8, thread_name_prefix="hcl-rpc") as pool:
                    while not stopped.is_set():
                        try:
                            connection = listener.accept()
                        except AuthenticationError:
                            continue
                        if stopped.is_set():
                            connection.close()
                            break
                        pool.submit(handle, connection)
        finally:
            service.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--home", required=True)
    args = parser.parse_args()
    serve(Settings.load(args.home))


if __name__ == "__main__":
    main()
