"""Several NX windows: the instance registry, routing calls and nx_instances."""

import json
import os
import subprocess
import sys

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
