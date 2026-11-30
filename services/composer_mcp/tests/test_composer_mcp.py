"""Tests for the Composer MCP server: its names, and bus identity.

The server lets an agent drive the Composer app on ONE named bus. More than
one ComposeBus may exist, so two instances must never share an MQTT client id
(a broker drops the older of two clients that share one), and an agent must be
able to tell instances apart from what the server tells it.

No network: the MQTT transport is captured, never started.

Run from the repo root with only the worktree on the path:
    PYTHONPATH=python:services SDL_VIDEODRIVER=dummy \\
        python -m pytest services/composer_mcp/tests
"""

from __future__ import annotations

import asyncio
import importlib
import json

import pytest

from composeio.app import ComposeApp

from composer_mcp import server as srv
from composer_mcp.tools import ToolExecutor, get_tool_definitions

EXPECTED_TOOLS = {
    "composer_get_state", "composer_get_layout", "composer_validate",
    "composer_get_namespaces", "composer_add_module", "composer_remove_module",
    "composer_add_widget", "composer_remove_widget", "composer_add_namespace",
    "composer_move_widget", "composer_resize_widget", "composer_set_property",
    "composer_create_binding", "composer_modify_binding", "composer_remove_binding",
    "composer_save", "composer_load", "composer_export", "composer_batch_begin",
    "composer_batch_end", "composer_declare_intent", "composer_suggest",
    "composer_bus_status", "composer_publish_raw",
}


@pytest.fixture
def captured_transports(monkeypatch):
    """Capture connect_transport calls instead of opening a socket."""
    calls: list[dict] = []

    def fake_connect(self, transport_type, **kwargs):
        calls.append({"type": transport_type, **kwargs})

    monkeypatch.setattr(ComposeApp, "connect_transport", fake_connect)
    return calls


def _config(bus_id: str) -> dict:
    return {"host": "127.0.0.1", "port": 0, "mqtt_broker": "localhost",
            "mqtt_port": 1883, "bus_id": bus_id}


# --------------------------------------------------------------------- names

def test_old_package_name_is_gone():
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("intelligence_" + "mcp")


def test_server_name_is_composer_specific():
    assert srv.SERVER_NAME == "composeux-composer"
    assert srv.APP_ID == "composer-mcp"


def test_tool_names_use_composer_prefix_and_none_is_lost():
    names = [d["name"] for d in get_tool_definitions("b")]
    assert len(names) == len(set(names)) == 24
    assert set(names) == EXPECTED_TOOLS
    assert not [n for n in names if not n.startswith("composer_")]


def test_every_tool_has_a_handler():
    missing = [n for n in EXPECTED_TOOLS if not hasattr(ToolExecutor, f"_tool_{n}")]
    assert missing == []


def test_unknown_old_tool_name_is_refused():
    class _Session:
        agent_id = "t"
        async def ensure_joined(self):
            pass
        def update_active_task(self, task):
            pass

    ex = ToolExecutor(_Session(), external_bus=None, app=None)
    out = asyncio.run(ex.execute("composeio_" + "get_state", {}))
    assert "Unknown tool" in json.loads(out[0]["text"])["error"]


# ---------------------------------------------------------------- bus identity

def test_every_tool_description_names_its_one_bus():
    for bus in ("bus-alpha", "bus-beta"):
        for d in get_tool_definitions(bus):
            assert f"bus '{bus}'" in d["description"], d["name"]
            assert "Composer app" in d["description"], d["name"]


def test_bus_id_defaults_and_reads_env(monkeypatch):
    monkeypatch.delenv("BUS_ID", raising=False)
    assert srv.get_config()["bus_id"] == "composeio-dev"
    monkeypatch.setenv("BUS_ID", "shop-floor")
    assert srv.get_config()["bus_id"] == "shop-floor"


def test_client_id_names_bus_and_instance():
    cid = srv.make_client_id("shop-floor", "skipper-123")
    assert cid == "composer-mcp-shop-floor-skipper-123"
    # Same bus, two instances: still distinct.
    assert srv.make_client_id("b", "h-1") != srv.make_client_id("b", "h-2")
    # Unsafe characters never reach the broker.
    assert srv.make_client_id("a/b #c", "h.local-9") == "composer-mcp-a-b-c-h-local-9"


def test_two_instances_on_two_buses_never_share_a_client_id(captured_transports):
    """The multi-bus rule, exercised through the real app constructor.

    Two server instances on the same host serving two different buses (which
    may share one broker) must connect with different MQTT client ids, each
    naming its bus.
    """
    srv.create_compose_app(_config("bus-alpha"))
    srv.create_compose_app(_config("bus-beta"))
    ids = [c["client_id"] for c in captured_transports if c["type"] == "mqtt"]
    assert len(ids) == 2
    assert ids[0] != ids[1], f"two buses share MQTT client id {ids[0]!r}"
    assert "bus-alpha" in ids[0] and "bus-beta" in ids[1]


def test_composer_namespaces_are_unchanged(captured_transports):
    """composer/intelligence/* are Composer's own namespaces; the rename keeps them."""
    app = srv.create_compose_app(_config("b"))
    exports = set(app.status().get("exports") or [])
    assert "composer/intelligence/joined" in exports
    assert "composer/intelligence/intent" in exports


# ------------------------------------------------------- fallback JSON-RPC mode

class _StubSession:
    bus_id = "bus-alpha"


def test_fallback_initialize_names_server_and_bus():
    res = asyncio.run(srv._handle_jsonrpc(_StubSession(), "initialize", {}, 1))["result"]
    assert res["serverInfo"]["name"] == "composeux-composer"
    assert "bus-alpha" in res["instructions"]
    assert "Composer app" in res["instructions"]


def test_fallback_tools_list_is_bus_scoped():
    res = asyncio.run(srv._handle_jsonrpc(_StubSession(), "tools/list", {}, 2))["result"]
    names = {t["name"] for t in res["tools"]}
    assert names == EXPECTED_TOOLS
    assert all("bus 'bus-alpha'" in t["description"] for t in res["tools"])


# ------------------------------------------------------------- MCP SDK mode

def test_sdk_server_lists_composer_tools_in_process(captured_transports):
    """List tools through the real MCP SDK over in-memory streams (no network)."""
    pytest.importorskip("mcp")
    from mcp.shared.memory import create_connected_server_and_client_session

    app = srv.create_compose_app(_config("bus-alpha"))
    mcp_server, *_ = srv.build_mcp_sdk_server(app, _config("bus-alpha"))

    async def run():
        async with create_connected_server_and_client_session(mcp_server) as client:
            init = getattr(client, "_server_info", None)
            listed = await client.list_tools()
            return init, listed

    _, listed = asyncio.run(run())
    names = sorted(t.name for t in listed.tools)
    print("SDK tools/list:", names)
    assert set(names) == EXPECTED_TOOLS
    assert all("bus 'bus-alpha'" in t.description for t in listed.tools)
    assert mcp_server.name == "composeux-composer"
    assert "bus-alpha" in (mcp_server.instructions or "")
