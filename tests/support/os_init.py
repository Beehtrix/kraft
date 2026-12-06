"""Helpers from `tests/worker/test_os_init.py`, shared with the
test files that import them."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

OS_INIT = Path(__file__).parents[2] / "src/kraft/worker/os_init.py"


PY = [sys.executable, "-I", "-S"]


# Stands in for bwrap: checks `--seccomp <fd>` follows argv[0] and that fd is
# open, then runs the rest. It rebuilds the environment from /proc so Python's
# own locale coercion cannot add a name.
BWRAP = """#!@PYTHON@
import os, sys
assert sys.argv[1] == "--seccomp", sys.argv
os.fstat(int(sys.argv[2]))
raw = open("/proc/self/environ", "rb").read().split(b"\\0")
env = dict(kv.split(b"=", 1) for kv in raw if kv)
os.execve(sys.argv[3], sys.argv[3:], env)
"""


# Stands in for sandbox-exec: records its argv and environment beside itself, skips
# `-f FILE` and `-D K=V`, then runs the rest.
SANDBOX_EXEC = """#!@PYTHON@
import json, os, sys
here = os.path.dirname(os.path.realpath(__file__))
with open(os.path.join(here, "record.json"), "w") as f:
    json.dump({"argv": sys.argv, "env": dict(os.environ)}, f)
i = 1
while sys.argv[i] in ("-D", "-f"):
    i += 2
os.execve(sys.argv[i], sys.argv[i:], os.environ)
"""


# What a launcher or init run "on a Mac" is, off one: the platform claimed, and
# the pieces that need libsandbox stubbed (a sweep records its markers and removes
# the marker as the real one does). The real machine check stays.
DRIVER = """
import importlib.util, os, sys
real = sys.platform
sys.platform = "darwin"
log, mode, *rest = sys.argv[1:]
spec = importlib.util.spec_from_file_location("os_init", @OS_INIT@)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
def sweep(marker, control, passes=10):
    with open(log, "a") as f:
        f.write(marker + "\\n" + control + "\\n")
    os.path.exists(marker) and os.unlink(marker)
    return []
m.sweep = sweep
if real != "darwin":
    m._sandbox_check = lambda: None
sys.exit(m.main([mode, *rest]))
"""


def claiming(*claims):
    """A `-c` source that runs os_init.py as __main__ after the given statements."""
    body = "\n".join(claims)
    run_path = f"runpy.run_path({str(OS_INIT)!r}, run_name='__main__')"
    return f"import platform, runpy, sys\n{body}\n{run_path}"


def _script(path, text):
    path.write_text(text.replace("@PYTHON@", os.path.realpath(sys.executable)))
    path.chmod(0o755)
    return str(path)


def session_files(tmp_path):
    """(marker, control, tmpdir) a darwin launcher is given."""
    root = tmp_path / "session"
    return root / "markers" / "s", root / "markers" / "control", root / "tmp" / "s"


@pytest.fixture(name="launcher")
def fixture_launcher(tmp_path):
    """Build the launcher's argv around a stand-in confiner. `darwin` picks the macOS
    form (default: this machine's); off a Mac that runs under the driver, and a
    test on a Mac may ask for the driver too, to see the sweeps (`sweeps=FILE`)."""

    def build(
        mode,
        inner,
        *,
        keep="",
        started=None,
        setenv=(),
        relay=None,
        darwin=None,
        sweeps=None,
        plain=False,
        split=False,
    ):
        real = sys.platform == "darwin"
        darwin = real if darwin is None else darwin
        argv = ["--keep", keep]
        if darwin:
            marker, control, tmpdir = session_files(tmp_path)
            argv += ["--marker", str(marker), "--control", str(control), "--tmpdir", str(tmpdir)]
            argv += ["--relay-sock", str(relay)] if relay else []
            confiner = [_script(tmp_path / "sandbox-exec", SANDBOX_EXEC), "-f", "profile.sb"]
        else:
            (tmp_path / "filter.bpf").write_bytes(b"\0" * 8)
            argv += ["--seccomp-file", str(tmp_path / "filter.bpf")]
            confiner = [_script(tmp_path / "bwrap", BWRAP)]
        for pair in setenv:
            argv += ["--setenv", pair]
        argv += ["--started", str(started)] if started else []
        argv += ["--stdio", "split"] if split else []
        argv += ["--", *confiner, *inner]
        if darwin and (sweeps or not real) and not plain:
            src = DRIVER.replace("@OS_INIT@", repr(str(OS_INIT)))
            return [*PY, "-c", src, str(sweeps or tmp_path / "sweeps.log"), mode, *argv]
        return [*PY, str(OS_INIT), mode, *argv]

    return build


def init_argv(*cmd, sock=None, port=None, darwin=False, chdir=None):
    relay = ["--sock", str(sock), "--port", str(port)] if sock else []
    argv = [
        *PY,
        str(OS_INIT),
        "init",
        *relay,
        *(["--chdir", str(chdir)] if chdir else []),
        "--",
        *cmd,
    ]
    if darwin and sys.platform != "darwin":
        return [*PY, "-c", claiming("sys.platform = 'darwin'"), *argv[4:]]
    return argv


def py(code, *args):
    return [*PY, "-c", code, *args]


def run(argv, **kw):
    kw.setdefault("timeout", 30)
    return subprocess.run(argv, capture_output=True, text=True, env=kw.pop("env", {}), **kw)
