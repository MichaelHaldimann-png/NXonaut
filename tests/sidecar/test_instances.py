"""Several NX windows: the instance registry, routing calls and nx_instances."""

import json
import os
import subprocess
import sys
import time

import pytest

from nx_mcp import instances
from nx_mcp.bridge import BridgeDescriptor, DescriptorBridgeClient
from nx_mcp.core import evidence
from nx_mcp.core.errors import NXError
from nx_mcp.host import heartbeat
from nx_mcp.server import create_server
from nx_mcp.sidecar import instances as routing
from nx_mcp.workspace import Workspace


@pytest.fixture
def registry(tmp_path, monkeypatch):
    """The instance registry under tmp_path (NX_MCP_BRIDGE_DESCRIPTOR names its folder)."""
    monkeypatch.setenv("NX_MCP_BRIDGE_DESCRIPTOR", str(tmp_path / "state" / "bridge.json"))
    monkeypatch.delenv(routing.MAX_ENV, raising=False)
    monkeypatch.delenv(routing.LAUNCHER_ENV, raising=False)
    return tmp_path / "state" / "instances"


def dead_pid() -> int:
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait()
    return process.pid


def register(instance, root, *, port=5000, pid=None, launch=None):
    descriptor = {"port": port + int(instance), "token": f"t{instance}", "pid": pid or os.getpid(),
                  "nx_version": "2406.9160", "protocol_version": 1, "host": "127.0.0.1"}  # fmt: skip
    return instances.register(instance, descriptor, workspace=root, launch=launch)


def beat(root, instance, **values):
    folder = instances.state_dir(root, instance)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / heartbeat.STATE_FILE).write_text(json.dumps({"pid": os.getpid(), **values}))


# -- registry ------------------------------------------------------------------------------


def test_claim_takes_the_lowest_free_id_and_keeps_it(registry):
    assert instances.claim(os.getpid()) == "1"
    assert instances.claim(os.getpid()) == "1"  # the same NX asks again (a host reload)
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"])
    try:
        assert instances.claim(other.pid) == "2"
    finally:
        other.kill()
        other.wait()
    # An ended NX's slot is free again.
    (registry / "nx-1.json").write_text(json.dumps({"pid": dead_pid()}))
    assert instances.claim(4242424) in {"1", "2"}


def test_state_dir_and_ids(tmp_path):
    assert instances.state_dir(tmp_path) == tmp_path / ".nx-mcp"
    assert instances.state_dir(tmp_path, "1") == tmp_path / ".nx-mcp"
    assert instances.state_dir(tmp_path, "3") == tmp_path / ".nx-mcp" / "nx-3"
    assert [instances.normalize(v) for v in (2, "2", "nx2", "NX-2", "0", "x", True, None)] == [
        "2", "2", "2", "2", None, None, None, None,
    ]  # fmt: skip


def test_live_skips_ended_nx_other_workspaces_and_starting_ones(registry, tmp_path):
    root = tmp_path / "ws"
    register("1", root)
    register("2", root, pid=dead_pid())
    register("3", tmp_path / "other")
    instances.claim(os.getpid() + 0)  # pid already holds 1: nothing new
    (registry / "nx-4.json").write_text(json.dumps({"pid": os.getpid(), "instance": "4"}))
    assert [r["instance"] for r in instances.live(root)] == ["1"]
    assert [r["instance"] for r in instances.live(root, starting=True)] == ["1", "4"]
    assert [r["instance"] for r in instances.live()] == ["1", "3"]


def test_release_removes_only_its_own_entry(registry, tmp_path):
    path = register("2", tmp_path)
    instances.release("2", "other-token")
    assert path.exists()
    instances.release("2", "t2")
    assert not path.exists()


def test_descriptor_and_client_read_an_instance_file(registry, tmp_path):
    path = register("2", tmp_path, launch={"exe": "ugraf.exe"})
    descriptor = BridgeDescriptor.read(path)  # the registry file holds more keys
    assert descriptor.port == 5002 and descriptor.token == "t2"
    client = DescriptorBridgeClient()
    assert client.multi_instance and client.for_instance("2").descriptor_path == path
    # Instance 1 without a registry file: the classic descriptor.
    assert client.for_instance("1").descriptor_path.name in {
        "bridge.json",
        "interactive-bridge.json",
    }
    assert not DescriptorBridgeClient(tmp_path / "x.json").multi_instance


def test_heartbeat_reads_the_instance_state_folder(tmp_path):
    beat(tmp_path, "2", running_method="nx_create_extrude")
    assert heartbeat.read(tmp_path) is None
    assert heartbeat.read(tmp_path, "2")["running_method"] == "nx_create_extrude"
    assert (
        heartbeat.running_call(tmp_path, os.getpid(), instance="2")["tool"] == "nx_create_extrude"
    )


def test_workspace_state_folder(tmp_path):
    assert Workspace(tmp_path).state == tmp_path.resolve() / ".nx-mcp"
    state = instances.state_dir(tmp_path, "2")
    assert Workspace(tmp_path, state=state).state == state.resolve()


# -- routing -------------------------------------------------------------------------------


def test_split_takes_the_instance_key_and_part_hints():
    args, explicit, hints = routing.split(
        {"tool": "nx_create_extrude", "arguments": {"instance": "nx2", "part": "housing", "d": 5}}
    )
    assert explicit == "nx2" and hints == ["housing"]
    assert args == {"tool": "nx_create_extrude", "arguments": {"part": "housing", "d": 5}}
    args, explicit, hints = routing.split({"instance": 3, "path": "sub/shaft.prt"})
    assert args == {"path": "sub/shaft.prt"} and explicit == 3 and hints == ["sub/shaft.prt"]


def test_router_without_instances_or_with_one(registry, tmp_path):
    router = routing.Router(tmp_path, enabled=True)
    assert router.choose("a") is None  # the classic single NX
    register("1", tmp_path)
    assert router.choose("a") == "1"
    assert routing.Router(tmp_path, enabled=False).choose("a") is None
    with pytest.raises(NXError) as refused:
        router.choose("a", "5")
    assert refused.value.code == "NX_INVALID_ARGUMENT" and "running: 1" in refused.value.message


def test_router_spreads_callers_and_follows_parts_and_references(registry, tmp_path):
    for ident in ("1", "2", "3"):
        register(ident, tmp_path)
    session = "ab" * 16
    beat(tmp_path, "1", running_method="nx_create_extrude", loaded_files=["housing.prt"])
    beat(tmp_path, "2", loaded_files=["shaft.prt"], session_id=session)
    beat(tmp_path, "3", loaded_files=[])
    router = routing.Router(tmp_path, enabled=True)
    first = router.choose("agent-a")
    second = router.choose("agent-b")
    assert {first, second} == {"2", "3"}  # instance 1 runs a call: the idle ones first
    assert router.choose("agent-a") == first  # stays with its own instance
    # A call naming a part goes where that part is loaded; the caller's own stays.
    assert router.choose("agent-b", hints=["C:/ws/housing.prt"]) == "1"
    assert router.choose("agent-b") == second
    assert router.choose("agent-a", hints=["Shaft"]) == "2"
    # References go to the NX session that made them.
    refs = routing.ref_sessions({"face": f"obj_{session}_{'c' * 32}", "n": 2})
    assert refs == {session} and router.choose("agent-b", sessions=refs) == "2"
    # An explicit instance sends that call only.
    assert router.choose("agent-a", "1") == "1" and router.pins["agent-a"] == first


def test_router_counts_calls_in_flight(registry, tmp_path):
    register("1", tmp_path)
    register("2", tmp_path)
    router = routing.Router(tmp_path, enabled=True)
    router.enter("1")
    assert router.choose("x") == "2"
    router.leave("1")
    assert router.running["1"] == 0


# -- the MCP surface -----------------------------------------------------------------------


class Fleet:
    """A bridge that can address NX instances; records which instance got each call."""

    multi_instance = True

    def __init__(self):
        self.calls = []

    def for_instance(self, instance):
        return Member(self, instance)

    async def call(self, method, params):
        return await Member(self, None).call(method, params)


class Member:
    descriptor_path = None

    def __init__(self, fleet, instance):
        self.fleet, self.instance = fleet, instance

    async def call(self, method, params):
        self.fleet.calls.append((self.instance, method))
        return {"ok": True, "tool": method, "mutation_outcome": "not_applicable",
                "data": {"instance": self.instance}}  # fmt: skip


@pytest.fixture
def listed(monkeypatch):
    monkeypatch.setattr(evidence, "_CACHE", {"nx_list_parts": {"v2406": {"variants": []}}})
    monkeypatch.delenv("NX_MCP_DEV", raising=False)


async def test_calls_go_to_the_chosen_instance(registry, tmp_path, listed):
    register("1", tmp_path)
    register("2", tmp_path)
    fleet = Fleet()
    server = create_server(fleet, Workspace(tmp_path), surface="agent", build="v2406")
    answer = await server.call_tool("nx_list_parts", {"instance": "2"})
    assert answer.structuredContent["ok"], answer.structuredContent
    assert fleet.calls[-1] == ("2", "nx_list_parts")
    await server.call_tool("nx_invoke_read", {"tool": "nx_list_parts", "arguments": {}})
    assert fleet.calls[-1] == ("1", "nx_list_parts")  # the least busy one, now its own
    await server.call_tool("nx_instances", {"use": "2"})
    await server.call_tool("nx_invoke_read", {"tool": "nx_list_parts", "arguments": {}})
    assert fleet.calls[-1] == ("2", "nx_list_parts")
    await server.call_tool(
        "nx_invoke_read", {"tool": "nx_list_parts", "arguments": {"instance": 1}}
    )
    assert fleet.calls[-1] == ("1", "nx_list_parts")
    refused = await server.call_tool("nx_list_parts", {"instance": "7"})
    error = refused.structuredContent["error"]
    assert error["code"] == "NX_INVALID_ARGUMENT" and error["field"] == "/instance"
    assert fleet.calls[-1] == ("1", "nx_list_parts")  # nothing was sent


async def test_one_nx_without_registry_uses_the_classic_bridge(registry, tmp_path, listed):
    fleet = Fleet()
    server = create_server(fleet, Workspace(tmp_path), surface="agent", build="v2406")
    await server.call_tool("nx_list_parts", {})
    assert fleet.calls[-1] == (None, "nx_list_parts")


async def test_nx_instances_lists_switches_and_refuses(registry, tmp_path, listed):
    register("1", tmp_path)
    register("2", tmp_path)
    beat(tmp_path, "2", loaded_files=["a.prt", "b.prt"], running_method="nx_create_hole",
         parts={"work": {"file": "a.prt"}})  # fmt: skip
    server = create_server(Fleet(), Workspace(tmp_path), surface="agent", build="v2406")
    names = [t.name for t in await server.list_tools()]
    assert "nx_instances" in names
    answer = (await server.call_tool("nx_instances", {"use": "2"})).structuredContent
    rows = {r["id"]: r for r in answer["data"]["instances"]}
    assert answer["data"]["yours"] == "2" and rows["2"]["yours"] and not rows["1"]["yours"]
    assert rows["2"]["state"] == "busy" and rows["2"]["running"] == "nx_create_hole"
    assert rows["2"]["files"] == ["a.prt", "b.prt"] and rows["2"]["work_part"] == "a.prt"
    assert rows["1"]["state"] == "idle" and answer["data"]["max"] == 4
    bad = (await server.call_tool("nx_instances", {"use": "9"})).structuredContent
    assert bad["error"]["code"] == "NX_INVALID_ARGUMENT"
    bad = (await server.call_tool("nx_instances", {"stop": True})).structuredContent
    assert bad["error"]["field"] == "/stop"


def test_start_launches_like_the_running_nx_and_waits(registry, tmp_path, monkeypatch):
    launch = {"exe": r"C:\NX\NXBIN\ugraf.exe", "cwd": str(tmp_path),
              "env": {"SPLM_LICENSE_SERVER": "28000@lic", "UGII_USER_DIR": "x"}}  # fmt: skip
    register("1", tmp_path, launch=launch)
    router = routing.Router(tmp_path, enabled=True)
    started = []

    class Process:
        pid = 777

    def popen(command, **options):
        started.append((command, options))
        register(str(len(started) + 1), tmp_path)  # the new NX registers itself
        return Process()

    clock = iter(range(100))
    out = router.start(2, 30, popen=popen, clock=lambda: next(clock), sleep=lambda s: None)
    assert out["pids"] == [777, 777] and out["ready"] == ["2", "3"] and "note" not in out
    command, options = started[0]
    assert command == [r"C:\NX\NXBIN\ugraf.exe"] and options["cwd"] == str(tmp_path)
    assert options["creationflags"] & routing.CREATE_BREAKAWAY_FROM_JOB and "warning" not in out
    env = options["env"]
    assert env["SPLM_LICENSE_SERVER"] == "28000@lic" and env["NX_MCP_WORKSPACE"] == str(tmp_path)
    with pytest.raises(NXError) as limit:  # 3 run, 2 more would pass the default 4
        router.start(2, 0, popen=popen)
    assert limit.value.code == "NX_TOO_MANY_OBJECTS"
    monkeypatch.setenv(routing.MAX_ENV, "8")
    assert routing.max_instances(tmp_path) == 8


def test_start_without_a_running_nx_finds_the_installation(registry, tmp_path, monkeypatch):
    base = tmp_path / "NX2512"
    (base / "NXBIN").mkdir(parents=True)
    (base / "NXBIN" / "ugraf.exe").write_text("")
    monkeypatch.setenv("UGII_BASE_DIR", str(base))
    monkeypatch.delenv("UGII_USER_DIR", raising=False)
    command, env, cwd, how = routing.launch_plan(tmp_path, [])
    assert command == [str(base / "NXBIN" / "ugraf.exe")] and "UGII_BASE_DIR" in how
    assert env["UGII_BASE_DIR"] == str(base) and env["UGII_USER_DIR"].endswith("nx_app")
    assert cwd == tmp_path / ".nx-mcp" / "nx-cwd"
    monkeypatch.setenv(routing.LAUNCHER_ENV, r"C:\bfh\start_nx.bat")
    command, _env, _cwd, how = routing.launch_plan(tmp_path, [])
    assert command == ["cmd.exe", "/c", r"C:\bfh\start_nx.bat"]


def test_config_file_sets_the_limit(tmp_path, monkeypatch):
    monkeypatch.delenv(routing.MAX_ENV, raising=False)
    (tmp_path / ".nxonaut").mkdir()
    (tmp_path / ".nxonaut" / "config.json").write_text('{"max_nx_instances": 2}')
    assert routing.max_instances(tmp_path) == 2
    assert routing.max_instances(tmp_path / "none") == routing.DEFAULT_MAX


# -- parallel jobs -------------------------------------------------------------------------


def test_check_jobs_reads_tools_steps_names_and_after():
    jobs = routing.check_jobs(
        [
            {"name": "disc", "tool": "nx_run_batch", "arguments": {"steps": []}},
            {
                "steps": [
                    {"tool": "nx_create_part", "arguments": {"path": "shaft.prt"}},
                    {"tool": "nx_save_part"},
                ]
            },
            {"tool": "nx_add_component", "instance": "nx1", "after": ["disc", 1]},
        ],  # fmt: skip
        {"nx_invoke"},
    )
    assert jobs[0]["steps"] == [("nx_run_batch", {"steps": []})] and jobs[0]["name"] == "disc"
    assert jobs[1]["hints"] == ["shaft.prt"] and len(jobs[1]["steps"]) == 2
    assert jobs[2]["instance"] == "1" and jobs[2]["after"] == [0, 1]
    for bad, field in (
        ([{"tool": "a", "steps": []}], "/jobs/0"),
        ([{"tool": "nx_invoke"}], "/jobs/0/tool"),
        ([{"tool": "a", "after": ["later"]}, {"name": "later", "tool": "b"}], "/jobs/0/after"),
        ([{"tool": "a", "colour": 1}], "/jobs/0"),
        ([], "/jobs"),
    ):
        with pytest.raises(NXError) as refused:
            routing.check_jobs(bad, {"nx_invoke"})
        assert refused.value.field == field


def fleet_of(tmp_path, count, engineer=()):
    for ident in map(str, range(1, count + 1)):
        register(ident, tmp_path)
        beat(tmp_path, ident, engineer_parts=1 if ident in engineer else 0, loaded_files=[])
    return routing.Router(tmp_path, enabled=True)


class Recorder:
    """A runner that takes ``delay`` per call and records the calls and the overlap."""

    def __init__(self, delay=0.05, fail=()):
        self.calls, self.now, self.most, self.delay, self.fail = [], 0, 0, delay, set(fail)

    async def __call__(self, instance, tool, arguments):
        import asyncio

        self.now += 1
        self.most = max(self.most, self.now)
        self.calls.append((instance, tool))
        await asyncio.sleep(self.delay)
        self.now -= 1
        if tool in self.fail:
            return {"ok": False, "error": {"code": "NX_ERROR", "message": "broke"}}
        return {"ok": True, "mutation_outcome": "committed", "data": {"tool": tool}}


async def test_jobs_run_in_parallel_but_never_where_the_engineer_works(registry, tmp_path):
    router = fleet_of(tmp_path, 3, engineer={"1"})
    runner = Recorder()
    jobs = routing.check_jobs([{"tool": f"part_{n}"} for n in range(4)], set())
    rows = await router.run_jobs("me", jobs, runner, rescan=0.01)
    assert [r["job"] for r in rows] == [0, 1, 2, 3] and all(r["ok"] for r in rows)
    assert {r["instance"] for r in rows} == {"2", "3"} and runner.most == 2
    assert rows[0]["data"] == {"tool": "part_0"} and rows[0]["started_at"].endswith("Z")
    # A job may still name the engineer's NX itself (they allowed it).
    named = routing.check_jobs([{"tool": "x", "instance": "1"}], set())
    assert (await router.run_jobs("me", named, runner, rescan=0.01))[0]["instance"] == "1"


async def test_one_nx_assembles_each_part_as_it_finishes(registry, tmp_path):
    router = fleet_of(tmp_path, 3)
    runner = Recorder()
    jobs = routing.check_jobs(
        [
            {"name": "asm", "tool": "nx_create_part", "instance": "1"},
            {"name": "a", "tool": "part_a"},
            {"name": "b", "tool": "part_b"},
            {"tool": "add_a", "instance": "1", "after": ["asm", "a"]},
            {"tool": "add_b", "instance": "1", "after": ["asm", "b"]},
        ],
        set(),
    )
    rows = await router.run_jobs("me", jobs, runner, rescan=0.01)
    by = {r["job"]: r for r in rows}
    assert all(r["ok"] for r in rows)
    assert by[1]["instance"] != "1" and by[2]["instance"] != "1"  # parts elsewhere
    assert by[3]["instance"] == by[4]["instance"] == "1"
    order = [tool for _instance, tool in runner.calls]
    assert order.index("add_a") > order.index("part_a") and order.index("add_b") > order.index(
        "part_b"
    )


async def test_a_failed_job_cancels_what_waits_for_it(registry, tmp_path):
    router = fleet_of(tmp_path, 2)
    jobs = routing.check_jobs(
        [
            {"name": "a", "steps": [{"tool": "broken"}, {"tool": "never"}]},
            {"tool": "add_a", "after": ["a"]},
            {"tool": "other"},
        ],  # fmt: skip
        set(),
    )
    runner = Recorder(fail={"broken"})
    rows = await router.run_jobs("me", jobs, runner, rescan=0.01)
    assert not rows[0]["ok"] and rows[0]["skipped"] == 1 and rows[0]["steps"][0]["error"]
    assert rows[1]["error"]["code"] == "NX_CANCELLED" and rows[2]["ok"]
    assert ("any", "never") not in runner.calls and all(t != "add_a" for _i, t in runner.calls)


async def test_jobs_without_a_free_nx_are_not_run(registry, tmp_path):
    router = fleet_of(tmp_path, 1, engineer={"1"})
    rows = await router.run_jobs("me", routing.check_jobs([{"tool": "x"}], set()), Recorder(),
                                 rescan=0.01)  # fmt: skip
    assert rows[0]["error"]["code"] == "NX_BRIDGE_UNAVAILABLE"
    assert "engineer" in rows[0]["error"]["message"]


def test_engineer_windows_are_skipped_by_automatic_routing(registry, tmp_path):
    router = fleet_of(tmp_path, 2, engineer={"1"})
    assert router.choose("new-agent") == "2"
    beat(tmp_path, "2", engineer_active_at=time.time())  # the engineer used it just now
    assert router.engineers() == {"1", "2"}
    assert router.choose("another") in {"1", "2"}  # all are theirs: least busy anyway


async def test_nx_instances_jobs_through_the_server(registry, tmp_path, listed):
    register("1", tmp_path)
    register("2", tmp_path)
    fleet = Fleet()
    server = create_server(fleet, Workspace(tmp_path), surface="agent", build="v2406")
    answer = await server.call_tool(
        "nx_instances",
        {
            "jobs": [
                {"name": "p1", "tool": "nx_list_parts"},
                {"tool": "nx_list_parts", "arguments": {"instance": "2"}},
            ]
        },  # fmt: skip
    )
    data = answer.structuredContent["data"]
    assert answer.structuredContent["ok"] and data["summary"]["jobs"] == 2
    assert data["jobs"][1]["instance"] == "2" and data["jobs"][0]["name"] == "p1"
    assert {i for i, m in fleet.calls if m == "nx_list_parts"} <= {"1", "2"}
    refused = await server.call_tool("nx_instances", {"jobs": [{"tool": "nx_invoke"}]})
    assert refused.structuredContent["error"]["field"] == "/jobs/0/tool"


def test_start_refuses_without_enough_free_memory(registry, tmp_path, monkeypatch):
    register("1", tmp_path, launch={"exe": "ugraf.exe", "env": {}})
    monkeypatch.setattr(routing, "free_memory_gb", lambda: 5.0)
    with pytest.raises(NXError) as refused:
        routing.Router(tmp_path, enabled=True).start(2, 0, popen=lambda *a, **k: None)
    assert "memory" in refused.value.message and refused.value.code == "NX_TOO_MANY_OBJECTS"


async def test_job_steps_pass_earlier_answers_on(registry, tmp_path):
    router = fleet_of(tmp_path, 1)
    seen = []

    async def runner(instance, tool, arguments):
        seen.append(arguments)
        return {"ok": True, "data": {"result": {"c0": "b:7", "list": ["b:8"]}}}

    jobs = routing.check_jobs(
        [
            {
                "steps": [
                    {"tool": "nx_run_journal"},
                    {
                        "tool": "nx_set_appearance",
                        "arguments": {
                            "objects": ["$0.data.result.c0", "$0.data.result.list.0"],
                            "color": "red",
                        },
                    },
                    {
                        "tool": "nx_set_appearance",
                        "arguments": {"objects": ["$1.data.result.nope"]},
                    },
                ]
            }
        ],  # fmt: skip
        set(),
    )
    row = (await router.run_jobs("me", jobs, runner, rescan=0.01))[0]
    assert seen[1] == {"objects": ["b:7", "b:8"], "color": "red"} and len(seen) == 2
    assert not row["ok"] and row["steps"][2]["error"]["code"] == "NX_INVALID_ARGUMENT"
    # A reference to the step itself or a later one is refused before anything runs.
    with pytest.raises(NXError) as refused:
        routing.check_jobs([{"steps": [{"tool": "a", "arguments": {"x": "$0.data"}}]}], set())
    assert refused.value.field == "/jobs/0/steps/0/arguments"


def test_started_nx_leaves_the_clients_job(tmp_path):
    """An NX must outlive the MCP client: breakaway, else tied (the answer warns)."""
    calls = []

    class Process:
        pid = 5

    def refusing(command, **options):  # a job that forbids breakaway
        calls.append(options["creationflags"])
        if options["creationflags"] & routing.CREATE_BREAKAWAY_FROM_JOB:
            raise PermissionError(5, "Access is denied")
        return Process()

    pid, free = routing.spawn(["ugraf"], {}, tmp_path, popen=refusing, windows=True)
    assert (pid, free) == (5, False) and len(calls) == 2
    assert (
        calls[0] & routing.CREATE_BREAKAWAY_FROM_JOB
        and not calls[1] & routing.CREATE_BREAKAWAY_FROM_JOB
    )
    assert not list(tmp_path.iterdir())  # nothing written to disk


def test_a_jobs_part_goes_to_every_step_but_the_one_making_it(tmp_path):
    jobs = routing.check_jobs(
        [
            {
                "name": "asm",
                "instance": "1",
                "part": "ass_x.prt",
                "steps": [
                    {"tool": "nx_create_part", "arguments": {"path": "demo/ass_x.prt"}},
                    {"tool": "nx_create_component", "arguments": {"path": "demo/disc.prt"}},
                    {"tool": "nx_capture_view", "arguments": {"fit": True}},
                    {"tool": "nx_save_part", "arguments": {"part": "other.prt"}},
                ],
            }
        ],  # fmt: skip
        set(),
    )
    steps = jobs[0]["steps"]
    assert "part" not in steps[0][1] and steps[1][1]["part"] == "ass_x.prt"
    assert steps[2][1] == {"fit": True, "part": "ass_x.prt"} and steps[3][1]["part"] == "other.prt"
    with pytest.raises(NXError) as refused:
        routing.check_jobs([{"tool": "a", "part": 3}], set())
    assert refused.value.field == "/jobs/0/part"


def test_a_repeated_job_list_is_refused_before_anything_runs(tmp_path):
    (tmp_path / "demo").mkdir()
    (tmp_path / "demo" / "disc.prt").write_bytes(b"x")
    jobs = [
        {"tool": "nx_create_part", "arguments": {"path": "demo/plate.prt"}},
        {"steps": [{"tool": "nx_create_part", "arguments": {"path": "demo/disc.prt"}}]},
    ]
    assert routing.check_jobs(jobs[:1], set(), tmp_path)
    with pytest.raises(NXError) as taken:
        routing.check_jobs(jobs, set(), tmp_path)
    assert taken.value.code == "NX_NAME_CONFLICT" and "demo/disc.prt" in taken.value.message
    assert taken.value.field == "/jobs/1/steps/0/arguments" and "fresh folder" in taken.value.hint


def test_a_reused_pid_does_not_hold_a_crashed_nx_slot(registry, monkeypatch):
    """After an NX crash Windows gave its pid to another program: a process that started
    after the slot was claimed or registered is not that NX, so the slot is free again."""
    now = time.time()
    started = {os.getpid(): now}  # the number's new owner started just now
    monkeypatch.setattr(instances, "_started", lambda pid: started.get(int(pid)))
    registry.mkdir(parents=True, exist_ok=True)
    entry = {"instance": "1", "pid": os.getpid(), "started_at": now - 3600, "port": 1}
    (registry / "nx-1.json").write_text(json.dumps(entry))
    assert not instances.alive(os.getpid(), now - 3600)
    assert instances.claim(4242) == "1"  # the crashed NX's slot is free again
    started[os.getpid()] = now - 7200  # started before the claim: the same NX
    assert instances.alive(os.getpid(), now - 3600)
    assert instances.alive(os.getpid())  # no claim time: as before


def test_one_state_folder_per_running_nx(tmp_path, monkeypatch):
    from nx_mcp import instances

    path = instances.hold_state(tmp_path, "2", 4242)
    assert path == tmp_path / ".nx-mcp" / "nx-2" / instances.OWNER_FILE
    assert instances.hold_state(tmp_path, "2", 4242) == path  # the same NX again (a reload)
    monkeypatch.setattr(instances, "alive", lambda pid, since=None: pid == 4242)
    with pytest.raises(instances.StateTaken, match="same registry"):
        instances.hold_state(tmp_path, "2", 7)
    monkeypatch.setattr(instances, "alive", lambda pid, since=None: False)  # NX 4242 ended
    instances.hold_state(tmp_path, "2", 7)
    assert json.loads(path.read_text())["pid"] == 7


def test_ended_refused_nx_leave_no_folder(tmp_path, monkeypatch):
    from nx_mcp import instances

    state = tmp_path / ".nx-mcp"
    for pid in ("11", "22"):
        (state / f"{instances.REFUSED}{pid}").mkdir(parents=True)
        (state / f"{instances.REFUSED}{pid}" / "resident-error.txt").write_text("x")
    monkeypatch.setattr(instances, "alive", lambda pid, since=None: int(pid) in (22, 4242))
    instances.hold_state(tmp_path, "1", 4242)
    assert not (state / "refused-11").exists() and (state / "refused-22").exists()
