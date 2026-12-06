"""Helpers from `tests/worker/test_egress_docker.py`, shared with the
test files that import them."""

import asyncio
import json
import os
import pwd
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

import pytest

from kraft import events, store
from kraft.adapters import subprocess as sp
from kraft.paths import RunDirs, config_dir
from kraft.vocab import SandboxEvent
from kraft.worker import channel
from kraft.worker.backends import docker
from kraft.worker.egress import EgressProxy
from support.harness import own_files
from support.sandbox_image import pull_failure

IMAGE = "docker.io/library/alpine:3"


#: What `allowed.test` resolves to, for the proxy only: private, so only an
#: exact allow entry reaches it.
ALLOWED_ADDRESS = "10.254.254.254"


def _unavailable(cli: str, why: str):
    # Where the runtime is required, an unreachable daemon or registry is a
    # failure, never a quiet skip past KRAFT_E2E_REQUIRE.
    if cli in os.environ.get("KRAFT_E2E_REQUIRE", "").split(","):
        pytest.fail(why)
    pytest.skip(why)


def _pulled(cli: str, image: str) -> None:
    if subprocess.run([cli, "image", "inspect", image], capture_output=True).returncode == 0:
        return
    if why := pull_failure(cli, image):
        _unavailable(cli, f"e2e: {cli} could not pull {image}: {why}")


def _dead(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        pass
    return False


def _sweep_dead_runs(cli: str) -> None:
    """Remove what a test process left behind when it died before its
    teardown ran (pytest-timeout's thread method ends the process with
    `os._exit`; a kill -9 does the same): its relays and volume, which are
    `close_session`'s to remove, and under podman its exited worker, whose
    `--rm` was the killed client's to do (Kraft-bwaok). Kraft's own `sweep`
    would at that home's next start, which a test's home never has. Only
    what `launch` names, `s<pid>`, for a pid no longer running and a home
    under pytest's temp root, so a concurrent run's live session is left
    alone."""

    def run(*argv: str) -> str:
        return subprocess.run([cli, *argv], capture_output=True, text=True).stdout

    for kind, listing, labels in (
        ("container", ("ps", "-a", "--format", "{{.Names}}"), ".Config.Labels"),
        ("volume", ("volume", "ls", "--format", "{{.Name}}"), ".Labels"),
    ):
        # The worker before the relay whose network it joined, which podman
        # refuses to remove first.
        names = sorted(run(*listing, "--filter", "label=kraft.home").split(), key=len)
        for name in names:
            owner = re.fullmatch(r"kraft-(?:relay-(?:b-)?|egress-)?(?:w1-)?s(\d+)", name)
            if owner is None or not _dead(int(owner[1])):
                continue
            home = run(kind, "inspect", "-f", f'{{{{index {labels} "kraft.home"}}}}', name)
            if "/pytest-of-" in home:
                run(kind, "rm", "-f", name)


@pytest.fixture(name="short_run")
def fixture_short_run(monkeypatch):
    """A run dir short enough for a unix socket path, for the probe
    (`KRAFT_RUN_DIR`) and the channels alike."""
    # Resolved: podman machine shares macOS's /private/tmp, not /tmp.
    base = Path(tempfile.mkdtemp(prefix="kraft-e2e-", dir="/tmp")).resolve()
    monkeypatch.setenv("KRAFT_RUN_DIR", str(base))
    yield RunDirs(base).ensure()
    shutil.rmtree(base, ignore_errors=True)


@pytest.fixture(
    params=[
        pytest.param("docker", marks=pytest.mark.e2e("docker")),
        pytest.param("podman", marks=pytest.mark.e2e("podman")),
    ],
    name="probed",
)
def fixture_probed(request, monkeypatch, short_run) -> docker.Runtime:
    """The runtime under test made this machine's through `sandbox.yaml`,
    with alpine and the relay image pulled, and its socket probe answered."""
    cli = request.param
    if cli == "podman" and sys.platform == "darwin":
        # podman on macOS is a client of podman machine, whose connection is
        # under the operator's real HOME; KRAFT_HOME still isolates Kraft.
        monkeypatch.setenv("HOME", pwd.getpwuid(os.getuid()).pw_dir)
    templates = config_dir()
    templates.mkdir(parents=True, exist_ok=True)
    (templates / "sandbox.yaml").write_text(f"cli: {cli}\n")
    relay = docker._forward._sandbox_host(os.environ).relay_image
    _pulled(cli, IMAGE)
    _pulled(cli, relay)
    _sweep_dead_runs(cli)
    monkeypatch.setattr(docker, "_RUNTIME", docker.detect_runtime())
    if docker.socket_channel(relay) is None:
        _unavailable(cli, f"e2e: {docker.runtime().describe()} could not be probed")
    return docker.runtime()


@pytest.fixture(params=["probed", "forced-tls"], name="runtime")
def fixture_runtime(request, probed, monkeypatch) -> docker.Runtime:
    """`probed`, over its own transport or forced onto the two-hop one."""
    if request.param == "probed":
        return probed
    if probed.socket_channel is False:
        pytest.skip("the probe already takes the two-hop transport here")
    # The seam, in the test only: a refused socket, and the runtime saying
    # it runs in a VM, which a Linux runner never does.
    monkeypatch.setattr(docker, "_RUNTIME", replace(probed, socket_channel=False))
    monkeypatch.setattr(docker, "_vm_evidence", lambda host: "forced by the test")
    if not probed.podman:
        # Podman adds host.containers.internal, the host's address, itself.
        real = docker.relay_b_argv

        def relay_b_argv(*args):
            argv = real(*args)
            return [*argv[:2], "--add-host=host.docker.internal:host-gateway", *argv[2:]]

        monkeypatch.setattr(docker, "relay_b_argv", relay_b_argv)
    return docker.runtime()


def _gateway(cli: str) -> str:
    """The default network's gateway: the host, as a container on it sees it."""
    net, field = ("podman", ".Subnets") if cli == "podman" else ("bridge", ".IPAM.Config")
    fmt = f"{{{{range {field}}}}}{{{{.Gateway}}}}{{{{end}}}}"
    done = subprocess.run([cli, "network", "inspect", net, "--format", fmt], capture_output=True)
    return done.stdout.decode().strip() or "172.17.0.1"


@pytest.fixture(name="launch")
async def fixture_launch(probed, runtime, database, short_run, tmp_path, monkeypatch):
    """`launch(script, network)`: `script` run by `run_task` in a sandbox
    with `network`, beside a host server listening on every address
    (`upstream=(host, port)` sends `host` to that port on this host instead,
    `sandbox=` replaces the one built from `network` and `image=`, and the
    rest are `run_task`'s). Returns
    `(what the script wrote to ./out, the refusal events, the NetworkMode
    of the relay and of relay B while it ran, and the transport)`; a launch
    that never ran fails with its log."""

    async def serve(reader, writer):
        await reader.read(1024)
        writer.write(b"HTTP/1.0 200 OK\r\nContent-Length: 15\r\n\r\nhello-from-host")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(serve, "0.0.0.0", 0)
    port = server.sockets[0].getsockname()[1]
    routed = ["allowed.test", port]

    async def resolve(host, port_, **kw):
        if host == routed[0]:
            return [(0, 0, 0, "", (ALLOWED_ADDRESS, port_))]
        return await asyncio.get_running_loop().getaddrinfo(host, port_, **kw)

    async def connect(address, port_):
        if address == ALLOWED_ADDRESS:
            return await asyncio.open_connection("127.0.0.1", routed[1])
        return await asyncio.open_connection(address, port_)

    registry = channel.ChannelRegistry(
        short_run, database, EgressProxy(getaddrinfo=resolve, connect=connect, environ={})
    )
    channel.install(registry)
    # Forced on a Linux host, whose containers reach the host at the
    # bridge's gateway, never its loopback.
    forced = probed.socket_channel and not runtime.socket_channel
    listener = channel.TLSListener(registry, short_run, host="0.0.0.0" if forced else "127.0.0.1")
    await listener.start()
    modes: list[tuple[str, ...]] = []
    real_close = docker.DockerBackend.close_session

    async def close_session(self, session_id, *, work_item_id):
        inspect = [runtime.cli, "inspect", "-f", "{{.HostConfig.NetworkMode}}"]
        relays = (
            docker.relay_name(work_item_id, session_id),
            docker.relay_b_name(work_item_id, session_id),
        )
        done = [subprocess.run([*inspect, r], capture_output=True) for r in relays]
        modes.append(tuple(d.stdout.decode().strip() for d in done))
        await real_close(self, session_id, work_item_id=work_item_id)

    monkeypatch.setattr(docker.DockerBackend, "close_session", close_session)
    await database.write(
        lambda c: store.create_work_item(
            c,
            id="w1",
            bead_id="B",
            title="t",
            repo="/r",
            chain_template="quick-task",
            chain_definition="{}",
        )
    )
    work = tmp_path / "work"
    work.mkdir()

    async def go(
        script: str,
        network: dict,
        *,
        image=IMAGE,
        upstream=None,
        credentials=(),
        sandbox=None,
        **kw,
    ):
        routed[:] = upstream or ("allowed.test", port)
        status = await sp.run_task(
            database,
            short_run,
            session_id=f"s{os.getpid()}",
            work_item_id="w1",
            node_id="verify",
            hook_point="on.test.run",
            cmd=["sh", "-c", script.format(gateway=_gateway(runtime.cli), port=port)],
            cwd=work,
            sandbox=sandbox
            or {
                "kind": "docker",
                "image": image,
                "network": network,
                **({"credentials": [c.model_dump() for c in credentials]} if credentials else {}),
            },
            **kw,
        )
        refused = [
            e["payload"]
            for e in database.read(lambda c: events.read_after(c, 0, "w1"))
            if e["type"] == SandboxEvent.EGRESS_REFUSED
        ]
        out = work / "out"
        log = own_files(short_run, f"s{os.getpid()}").log
        assert status != "config_error", log.read_text() if log.exists() else status
        (row,) = database.read(lambda c: c.execute("SELECT egress FROM worker_sessions").fetchall())
        transport = json.loads(row["egress"])["transport"]
        return out.read_text() if out.exists() else "", refused, modes, transport

    try:
        yield go
    finally:
        await listener.close()
        await registry.close_all()
        channel.install(None)
        server.close()
