"""Session-scoped server containers: the single address source for the suite.

Supersedes the docker-compose server services (``docker/redis.compose.yaml``,
``docker/valkey.compose.yaml``): every pytest process starts its own
standalone server plus a 3-node cluster for the selected backend family
(``FUNC_CACHE_TEST_BACKEND``) and stops them at interpreter exit.

- ``redis``:  ``redis:alpine`` standalone + 3-node ``redis`` cluster
- ``valkey``: ``valkey/valkey:9-alpine`` standalone + 3-node cluster
- ``glide``:  same valkey server pair as the ``valkey`` backend (glide is a
  client library, its server needs are identical)

Cluster nodes run on the default bridge network with port mappings — the
officially supported testcontainers pattern — and make themselves reachable
via ``--cluster-announce-ip`` (the bridge gateway) plus
``--cluster-announce-port`` / ``--cluster-announce-bus-port`` (the mapped
host ports): every address a cluster client sees routes through a host port
mapping, so no explicit network configuration is needed anywhere. (An
earlier ``network_mode: host`` layout hung redis-server at startup on CI
runners; the default bridge never did.) Host ports are picked dynamically
(the bus port is the client port + 10000, both probed for availability).

If the selected family's client library is not installed, no containers are
started (``tests/conftest.py`` skips the session in that case).
"""

from __future__ import annotations

import atexit
import random
import shlex
import socket
import time
from importlib.util import find_spec
from os import getenv

from testcontainers.core.container import DockerContainer

_IMAGES = {
    "redis": "redis:alpine",
    "valkey": "valkey/valkey:9-alpine",
    "glide": "valkey/valkey:9-alpine",
}


def _server_and_cli(backend: str) -> tuple[str, str]:
    """(server binary, cli binary) for the backend's image."""
    if backend == "redis":
        return "redis-server", "redis-cli"
    return "valkey-server", "valkey-cli"


_CONTAINERS: list[DockerContainer] = []


def _family_available(backend: str) -> bool:
    if backend == "glide":
        return find_spec("glide") is not None and find_spec("glide_sync") is not None
    return find_spec("valkey" if backend == "valkey" else "redis") is not None


def _port_free(port: int) -> bool:
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _wait_port(host: str, port: int, timeout: float = 30.0) -> None:
    """Block until ``host:port`` accepts connections."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with socket.socket() as s:
            s.settimeout(1.0)
            if s.connect_ex((host, port)) == 0:
                return
        time.sleep(0.2)
    raise TimeoutError(f"{host}:{port} did not open within {timeout}s")


def _free_port(used: set[int]) -> int:
    """Pick a free port whose +10000 bus twin is free too, never reusing one."""
    while True:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        if port in used or port + 10000 > 65535:
            continue
        if _port_free(port) and _port_free(port + 10000):
            used.add(port)
            return port


def _stop_all() -> None:
    for container in reversed(_CONTAINERS):
        try:
            container.stop(force=True)
        except Exception:  # noqa: BLE001, S110  # best-effort cleanup at exit
            pass


def _start_standalone(backend: str) -> str:
    """Start the standalone server with a dynamically mapped port.

    Retries on start failures: on Windows/WSL2 a port that binds locally may
    still fall inside a Hyper-V excluded range and be refused by the Docker
    port forwarder.
    """
    server, cli = _server_and_cli(backend)
    last_error: Exception | None = None
    for _ in range(5):
        port = _free_port(set())
        container = DockerContainer(
            _IMAGES[backend],
            ports=[6379],
            command=f"{server} --port 6379 --appendonly no --save ''",
        ).with_bind_ports(6379, port)
        try:
            container.start()
        except Exception as err:  # noqa: BLE001  # retry with another port
            last_error = err
            continue
        _CONTAINERS.append(container)
        host = container.get_container_host_ip()
        # Poll readiness with PINGs inside the container (its own 6379), not
        # just a listening socket: the docker port forwarder binds the mapped
        # host port before the server is up (observed on CI runners), so
        # _wait_port alone can pass while the server still refuses commands.
        result = None
        for _ in range(30):
            result = container.exec([cli, "-p", "6379", "ping"])
            if result.exit_code == 0:
                return f"redis://{host}:{port}"
            time.sleep(0.5)
        last_error = RuntimeError(
            f"standalone server not answering PING after 15s: {(result.output if result is not None else b'')!r}"
        )
    raise RuntimeError("could not start the standalone server after 5 attempts") from last_error


def _wildcard_free(port: int) -> bool:
    """Whether neither the wildcard nor the loopback address holds ``port``.

    ``_port_free`` only probes the loopback, but a host-networked server binds
    the wildcard address: a service already listening on ``0.0.0.0:port`` makes
    the server's bind fail even though the loopback probe reported the port
    free (observed on GitHub runners).
    """
    for addr in ("0.0.0.0", "127.0.0.1"):
        with socket.socket() as s:
            try:
                s.bind((addr, port))
            except OSError:
                return False
    return True


def _cluster_ports(used: set[int]) -> list[int]:
    """Pick ``size`` free cluster ports below the ephemeral range.

    ``_free_port`` probes by binding the ephemeral range and releasing — on a
    busy CI runner the kernel hands those ports out as source ports for
    outbound connections in the check-to-bind window, so a server can find
    its port taken at startup and exit. Ports below ``ip_local_port_range``
    are never used for that, and +10000 keeps the cluster bus below it too.
    Both the client and the bus port are probed on the wildcard address as
    well (see ``_wildcard_free``).
    """
    ports = []
    for _ in range(20):
        port = random.randrange(12000, 20000)
        if (
            port not in used
            and _port_free(port)
            and _port_free(port + 10000)
            and _wildcard_free(port)
            and _wildcard_free(port + 10000)
        ):
            used.add(port)
            ports.append(port)
        if len(ports) == 3:
            break
    return ports


def _start_cluster(backend: str, size: int = 3) -> str:
    """Start a cluster of nodes in ONE container and form it via ``--cluster create``.

    No explicit network configuration anywhere. All ``size`` server processes
    share a single default-bridge container, so one address works for both
    sides: every node listens directly on its dynamic host port and announces
    ``127.0.0.1:<port>`` — peers resolve it inside the shared netns, and the
    host test process reaches the same port through the default docker port
    mapping (127.0.0.1 -> container). This replaces an earlier
    ``network_mode: host`` layout, in which redis-server hung at startup on
    GitHub runners. The host ports stay below the ephemeral range so nothing
    else claims them in the check-to-bind window.
    """
    server, cli = _server_and_cli(backend)
    last_error: Exception | None = None
    attempt_logs: list[str] = []
    container: DockerContainer | None = None
    for _ in range(3):
        used: set[int] = set()
        ports = _cluster_ports(used)
        if len(ports) < size:
            raise RuntimeError("could not find free ports below the ephemeral range")
        # Redis >= 8.12 refuses to start a cluster whose bus port is not
        # TLS-authenticated unless this is acknowledged; the single test
        # container only exposes the bus to trusted hosts (its own nodes).
        # Valkey has no such directive — passing it there is a fatal config
        # error — so the acknowledgement is redis-only.
        bus_ack = " --cluster-bus-port-protected-mode no" if backend == "redis" else ""
        servers = [
            f"{server} --port {port} --cluster-enabled yes "
            f"--cluster-config-file /tmp/nodes-{port}.conf "
            f"--cluster-announce-ip 127.0.0.1 --appendonly no --save ''{bus_ack} &"
            for port in ports
        ]
        container = DockerContainer(
            _IMAGES[backend],
            # DockerContainer declares command: str; the daemon shellword-splits
            # it, and shlex quoting survives that parsing.
            command=f"sh -c {shlex.quote(chr(10).join(servers) + chr(10) + 'wait')}",
        )
        for port in ports:
            container.with_bind_ports(port, port)
        try:
            container.start()
        except Exception as err:  # noqa: BLE001  retry with other ports
            container = None
            last_error = err
            continue
        try:
            for port in ports:
                _wait_port("127.0.0.1", port)
                # Poll PING inside the container: the mapped port forwards
                # the moment the container starts, long before the server
                # answers commands, so a single probe races its readiness
                # (this is the same race the standalone server had).
                for _ in range(30):
                    try:
                        result = container.exec([cli, "-p", str(port), "ping"])
                    except Exception:  # noqa: BLE001  container may be stopping
                        result = None
                    if result is not None and result.exit_code == 0:
                        break
                    time.sleep(0.5)
                else:
                    raise TimeoutError(f"node on port {port} not answering PING after 15s")
        except Exception as err:  # noqa: BLE001  any startup failure retries with fresh ports
            # A node may have exited or stalled at startup. Capture BOTH
            # streams (get_logs() -> (stdout, stderr); early redis errors can
            # land on either) and the container state BEFORE tearing the
            # attempt down — stop(force=True) removes the container and with
            # it all evidence.
            try:
                stdout, stderr = container.get_logs()
                attempt_logs.append(
                    f"[stdout]\n{stdout.decode(errors='replace')}\n[stderr]\n{stderr.decode(errors='replace')}"
                )
            except Exception as log_err:  # noqa: BLE001  diagnostics only
                attempt_logs.append(f"<logs unavailable: {log_err!r}>")
            try:
                info = container.get_container_info()
                state = info.State if info is not None else None
                attempt_logs.append(f"[state] {state}")
            except Exception as log_err:  # noqa: BLE001  diagnostics only
                attempt_logs.append(f"<state unavailable: {log_err!r}>")
            try:
                container.stop(force=True)
            except Exception:  # noqa: BLE001, S110  best-effort cleanup
                pass
            container = None
            last_error = last_error or err
            continue
        _CONTAINERS.append(container)

        node_cli = [cli, "-p", str(ports[0])]
        addresses = " ".join(f"127.0.0.1:{p}" for p in ports)
        result = container.exec(node_cli + ["--cluster", "create", *addresses.split(), "--cluster-yes"])
        for _ in range(30):
            if result.exit_code == 0:
                break
            time.sleep(1.0)
            result = container.exec(node_cli + ["--cluster", "create", *addresses.split(), "--cluster-yes"])
        if result is None or result.exit_code != 0:
            detail = result.output.decode(errors="replace") if result is not None else "no exec result captured"
            raise RuntimeError(f"cluster create failed: {detail}")

        # Wait until EVERY node reports a healthy cluster: clients (notably glide)
        # probe all nodes, and gossip state can lag the create on the non-seed nodes.
        checks: list = []
        for _ in range(60):
            checks = [container.exec([cli, "-p", str(p), "cluster", "info"]) for p in ports]
            if all(b"cluster_state:ok" in c.output for c in checks):
                return " ".join(f"127.0.0.1:{p}" for p in ports)
        raise RuntimeError(f"cluster did not converge: {[c.output.decode(errors='replace') for c in checks]}")
    logs = "\n".join(attempt_logs) or "<no logs captured>"
    raise RuntimeError(f"could not start the cluster after 3 attempts: {last_error}\n{logs}") from last_error


def start_servers(backend: str | None = None) -> tuple[str, str | None]:
    """Start the backend's server containers, returning ``(url, cluster_nodes)``.

    Called once at ``tests/_catches.py`` import time. When the selected
    family's client library is missing, returns empty markers without
    starting anything — the session is skipped by ``tests/conftest.py``.
    """
    backend = "" if backend is None else backend.strip().lower()
    backend = (backend or getenv("FUNC_CACHE_TEST_BACKEND", "redis")).strip().lower()
    if backend not in _IMAGES:
        raise ValueError(f"FUNC_CACHE_TEST_BACKEND must be 'redis', 'valkey' or 'glide', got {backend!r}")
    if not _family_available(backend):
        return "", None
    # Register cleanup before starting: a mid-way failure (e.g. cluster
    # formation) must not leak the already-started containers.
    atexit.register(_stop_all)
    url = _start_standalone(backend)
    nodes = _start_cluster(backend)
    return url, nodes
