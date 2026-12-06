"""Helpers from `tests/remote/test_jobs.py`, shared with the
test files that import them."""

from kraft.remote.jobs import JobRunner, JobSpec


def _spec(argv, *, env=None, setup=None, dirs=(), **extra):
    return JobSpec(
        work_item_id="w1",
        session_id="s1",
        node_id="n",
        hook_point="n.main.a",
        argv=argv,
        cwd="/srv/wt",
        env={"KRAFT_SESSION_ID": "w1/s1", **(env or {})},
        repo_env={},
        passthrough=extra.pop("passthrough", []),
        setup_command=setup,
        branch="kraft/x",
        head="h",
        base="b",
        identity={},
        server_run_dir="/srv/run",
        server_worktree="/srv/wt",
        dirs=list(dirs),
        rw=[],
        **extra,
    )


def _runner(tmp_path, spec, **kw):
    (tmp_path / "area" / "items" / "w1" / "repo").mkdir(parents=True)
    return JobRunner(spec, area=tmp_path / "area", api_port=4242, **kw)


async def _run(runner):
    frames = []

    async def emit(frame):
        frames.append(frame)

    return await runner.run(emit), frames
