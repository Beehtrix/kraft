"""`sandbox.network` against a real container runtime, docker and podman: a
worker launched by `run_task` shares a network-less relay's namespace, so it
has loopback and nothing else, and reaches out only through the daemon's
egress proxy (`sandbox-egress-is-deny-by-default-when-declared`).

Each runs over the transport the runtime's probe picks: a socket per session
on Linux-native docker and podman, the two-hop mTLS relay on Docker Desktop
and podman machine, where a container cannot connect to a host socket (spike
4.5a). The documented manual run, on a Mac with both:

    KRAFT_E2E_REQUIRE=docker,podman just test tests/worker/test_egress_docker.py --no-testmon

A Linux runner also forces the two-hop transport (`forced-tls`), with the
listener on every address instead of loopback and, for docker, relay B's
gateway name mapped to the bridge's gateway: Linux containers cannot reach
the host's loopback. Only the test does that; the daemon listens on
127.0.0.1.

The container side is all real: the relay, the worker, the proxy env Kraft
gives it, the socket into this process. Only the proxy's last hop is a
seam: `allowed.test` resolves to a private address its exact allow entry
admits, and dialling that address reaches the fake server on this host."""

from support.egress_docker import fixture_launch, fixture_probed, fixture_runtime, fixture_short_run  # noqa: F401 -- the fixtures

_ISOLATION = """
echo up: $(ip -o link show up | cut -d: -f2 | cut -d@ -f1 | xargs) > out
for target in "169.254.169.254 80" "1.1.1.1 443" "{gateway} {port}"; do
  if nc -w 3 $target </dev/null >/dev/null 2>&1; then echo "reached $target"; \
else echo "blocked $target"; fi >> out
done
"""


async def test_a_worker_under_network_has_loopback_and_no_route_out(launch):
    """Only `lo`; the metadata address, a public address and the host's
    gateway unreachable directly; the relay itself on no network, and relay
    B, only under the TLS transport, on the default one."""
    out, _, modes, transport = await launch(_ISOLATION, {"runtime": {"allow": ["**"]}})

    lines = out.splitlines()
    assert lines[0] == "up: lo", out
    assert [line.split()[0] for line in lines[1:]] == ["blocked"] * 3, out
    ((relay, relay_b),) = modes
    assert relay == "none"
    assert relay_b not in ("", "none") if transport == "tls" else relay_b == ""


_THROUGH_PROXY = """
wget -q -T 10 -O - http://allowed.test/ > out 2>&1; echo " rc=$?" >> out
for i in 1 2; do wget -q -T 10 -O - http://denied.test/ >> out 2>&1; echo " rc=$?" >> out; done
"""


async def test_a_worker_under_network_reaches_only_its_allowed_hosts(launch):
    """The allowed host through the proxy Kraft set in its environment; a
    host off the list answered 403, refused once however often it is asked."""
    out, refused, *_ = await launch(_THROUGH_PROXY, {"runtime": {"allow": ["allowed.test"]}})

    assert out.startswith("hello-from-host rc=0\n"), out
    assert "403" in out and out.count("rc=1") == 2, out
    assert [(r["host"], r["phase"]) for r in refused] == [("denied.test", "runtime")]
