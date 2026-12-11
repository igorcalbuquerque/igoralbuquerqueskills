"""Shared support for verifiers: throwaway database containers and check reporting.

Containers are started by the runner, named dbeng-eval-*, bound to 127.0.0.1 on a random
port, and removed afterwards. Nothing here connects to a database it did not start.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

DIMENSIONS = {
    "functional", "integrity", "transactions", "concurrency", "security",
    "query_efficiency", "resources", "architecture", "maintainability", "tests",
}

# Disposable data: no fsync and data in memory, so that scores depend less on the host's disk.
PG_FAST = ["-c", "fsync=off", "-c", "full_page_writes=off", "-c", "synchronous_commit=off", "-c", "max_wal_size=8GB"]
IN_MEMORY = {"postgres": "/var/lib/postgresql", "pgvector": "/var/lib/postgresql"}

# image, container port, environment, command, readiness probe run inside the container,
# and the URL handed to the agent and the verifier.
SERVICES = {
    "postgres": ("postgres:18-alpine", 5432, {"POSTGRES_PASSWORD": "eval"}, PG_FAST,
                 ["pg_isready", "-h", "127.0.0.1", "-U", "postgres"],
                 ("DATABASE_URL", "postgresql://postgres:eval@127.0.0.1:{port}/postgres")),
    "pgvector": ("pgvector/pgvector:pg18", 5432, {"POSTGRES_PASSWORD": "eval"}, PG_FAST,
                 ["pg_isready", "-h", "127.0.0.1", "-U", "postgres"],
                 ("DATABASE_URL", "postgresql://postgres:eval@127.0.0.1:{port}/postgres")),
    "mongodb": ("mongo:8.0", 27017, {}, [],
                ["mongosh", "--quiet", "--eval", "db.runCommand({ping:1}).ok"],
                ("MONGODB_URL", "mongodb://127.0.0.1:{port}/?directConnection=true")),
    "dynamodb": ("amazon/dynamodb-local:latest", 8000, {}, [], None,
                 ("DYNAMODB_URL", "http://127.0.0.1:{port}")),
    "redis": ("redis:8-alpine", 6379, {}, [], ["redis-cli", "ping"],
              ("REDIS_URL", "redis://127.0.0.1:{port}/0")),
    "neo4j": ("neo4j:5-community", 7687, {"NEO4J_AUTH": "none"}, [],
              ["cypher-shell", "RETURN 1"],
              ("NEO4J_URL", "bolt://127.0.0.1:{port}")),
    "clickhouse": ("clickhouse/clickhouse-server:26.8", 8123,
                   {"CLICKHOUSE_SKIP_USER_SETUP": "1"}, [],
                   ["clickhouse-client", "--query", "SELECT 1"],
                   ("CLICKHOUSE_URL", "http://default:@127.0.0.1:{port}/default")),
}


class InfrastructureError(Exception):
    """A container could not be provided: the run is blocked, not failed."""


def docker(*args, timeout=600) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as err:
        raise InfrastructureError(f"docker {args[0]}: {err}") from err


@contextmanager
def services(names):
    """Start the named services and yield the environment variables that locate them."""
    started, env = [], {}
    try:
        for service in names:
            image, port, variables, command, probe, (key, url) = SERVICES[service]
            name = f"dbeng-eval-{service}-{uuid.uuid4().hex[:8]}"
            options = [x for k, v in variables.items() for x in ("-e", f"{k}={v}")]
            if service in IN_MEMORY:
                options += ["--tmpfs", f"{IN_MEMORY[service]}:rw"]
            result = docker("run", "-d", "--rm", "--name", name, "-p", f"127.0.0.1::{port}",
                            *options, image, *command)
            if result.returncode:
                raise InfrastructureError(f"{image}: {result.stderr.strip()[-300:]}")
            started.append(name)
            host_port = docker("port", name, str(port)).stdout.strip().splitlines()[0].rsplit(":", 1)[1]
            wait_ready(name, probe)
            env[key] = url.format(port=host_port)
        yield env
    finally:
        for name in started:
            docker("rm", "-f", "-v", name)


def wait_ready(name, probe, timeout=120) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if docker("inspect", "-f", "{{.State.Running}}", name).stdout.strip() != "true":
            raise InfrastructureError(f"{name} exited during startup")
        if probe is None:
            time.sleep(2)
            return
        if docker("exec", name, *probe, timeout=60).returncode == 0:
            return
        time.sleep(1)
    raise InfrastructureError(f"{name} not ready after {timeout}s")


class Checks:
    """Runs named checks. Any exception, including one from the code under test, is a failure."""

    def __init__(self):
        self.results = []

    def check(self, check_id: str, dimension: str, func, timeout: float = 90) -> None:
        assert dimension in DIMENSIONS, dimension
        outcome = {}

        def target():
            try:
                func()
                outcome.update(passed=True, detail="")
            except AssertionError as err:
                outcome.update(passed=False, detail=str(err) or "assertion failed")
            except BaseException as err:  # noqa: BLE001 - the code under test may raise anything
                last = traceback.extract_tb(err.__traceback__)[-1]
                outcome.update(passed=False, detail=f"{type(err).__name__}: {err} ({Path(last.filename).name}:{last.lineno})")

        worker = threading.Thread(target=target, daemon=True)
        worker.start()
        worker.join(timeout)
        if not outcome:
            outcome.update(passed=False, detail=f"timed out after {timeout:g}s")
        self.results.append({"id": check_id, "dimension": dimension, "passed": outcome["passed"],
                             "detail": outcome["detail"][:500]})

    def finish(self) -> None:
        print("\n@@CHECKS@@" + json.dumps(self.results))
        sys.stdout.flush()
        os._exit(0)  # do not wait for threads stuck in the code under test


def load_module(workdir: Path, relative: str, name: str | None = None):
    """Import a module of the project under test."""
    path = workdir / relative
    assert path.is_file(), f"{relative} does not exist"
    if str(workdir) not in sys.path:
        sys.path.insert(0, str(workdir))
    spec = importlib.util.spec_from_file_location(name or path.stem, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def race(func, args_list, workers=None):
    """Call func(*args) for each args at the same moment. Returns results or exceptions."""
    args_list = list(args_list)
    barrier = threading.Barrier(min(len(args_list), workers or len(args_list)))

    def call(args):
        try:
            barrier.wait(timeout=20)
        except threading.BrokenBarrierError:
            pass
        try:
            return func(*args)
        except Exception as err:  # noqa: BLE001 - callers inspect the exception
            return err

    with ThreadPoolExecutor(workers or len(args_list)) as pool:
        return list(pool.map(call, args_list))


def unchanged(workdir: Path, original: Path, names) -> None:
    for name in names:
        assert (workdir / name).is_file(), f"{name} was removed"
        assert (workdir / name).read_bytes() == (original / name).read_bytes(), f"{name} was modified"
