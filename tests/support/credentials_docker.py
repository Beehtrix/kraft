"""Helpers from `tests/worker/test_credentials_docker.py`, shared with the
test files that import them."""

import asyncio
import shutil
import ssl
import tempfile
from pathlib import Path

import pytest

from kraft.paths import RunDirs, config_dir
from kraft.worker import ca

IMAGE = "docker.io/curlimages/curl:latest"


REAL = "sk-real-e2e-7f3a9c"


@pytest.fixture(name="api")
async def fixture_api(probed):
    """`api(host, header)`: a fake API for `host` on this machine, answering
    200 only when `header` is the real key: its port, and `header`'s value on
    every request it saw. A test CA signs it, and the daemon trusts that CA
    through `sandbox.yaml`, never the Kraft CA."""
    test_ca = RunDirs(Path(tempfile.mkdtemp(prefix="kraft-e2e-ca-"))).ensure()
    templates = config_dir()
    sandbox_yaml = templates / "sandbox.yaml"
    ca_bundle = ca.ensure_ca(test_ca)[0]
    sandbox_yaml.write_text(f"{sandbox_yaml.read_text()}ca_bundle: {ca_bundle}\n")
    servers = []

    async def start(host: str, header: str, real: str = REAL):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(*ca.mint_host_leaf(test_ca, host))
        seen: list[str] = []

        async def serve(reader, writer):
            head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
            values = [
                line.split(":", 1)[1].strip()
                for line in head.split("\r\n")
                if line.lower().startswith(f"{header}:")
            ]
            seen.append(values[0] if len(values) == 1 else f"{len(values)} values")
            ok = seen[-1] == real
            body = b"api-answered" if ok else b"wrong-key"
            status = b"200 OK" if ok else b"401 Unauthorized"
            writer.write(
                b"HTTP/1.1 "
                + status
                + b"\r\nContent-Length: %d\r\n" % len(body)
                + b"Connection: close\r\n\r\n"
                + body
            )
            await writer.drain()
            writer.close()

        servers.append(await asyncio.start_server(serve, "127.0.0.1", 0, ssl=context))
        return servers[-1].sockets[0].getsockname()[1], seen

    yield start
    for server in servers:
        server.close()
    shutil.rmtree(test_ca.base, ignore_errors=True)
