"""Synthetic end-to-end checks. Never touch the user's data directory."""
import asyncio
from contextlib import asynccontextmanager, contextmanager
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

import pytest

if sys.version_info < (3, 10) or os.name != "posix":
    pytest.skip("Local MCP service needs POSIX and Python 3.10+", allow_module_level=True)
pytest.importorskip("mcp")
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from lmc5.shiguang_service import HOST, DATABASE, KEY_FILE, LocalClients, initialize

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def server(home):
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        port = sock.getsockname()[1]
    url = f"http://{HOST}:{port}/mcp"
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
    proc = subprocess.Popen(
        [sys.executable, "-m", "lmc5.shiguang_service", "serve",
         "--home", str(home), "--port", str(port)],
        env=env, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        with httpx.Client(trust_env=False, timeout=2) as http:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    pytest.fail("Server failed during startup: " + proc.stdout.read()[-900:])
                try:
                    if http.post(url, json={}).status_code == 401:
                        break
                except httpx.ConnectError:
                    pass
                time.sleep(0.05)
            else:
                pytest.fail("Server did not become ready")
        yield url
    finally:
        proc.terminate()
        try:
            log, _ = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise
        keys = json.loads((home / KEY_FILE).read_text())
        if any(value in log for value in [*keys.values(), "虚构茶单", "星砂糕"]):
            pytest.fail("private content in server output")


@asynccontextmanager
async def client(url, key):
    async with httpx.AsyncClient(headers={"Authorization": "Bearer " + key},
                                 trust_env=False, timeout=10) as http:
        async with streamable_http_client(url, http_client=http) as (rx, tx, _):
            async with ClientSession(rx, tx) as session:
                await session.initialize()
                yield session


async def call(session, name, **arguments):
    reply = await session.call_tool("memory_" + name, arguments=arguments)
    assert not reply.isError, reply.content
    data = reply.structuredContent
    assert data["ok"]
    return data


def decision(value, request, base=None):
    return dict(fact_key="demo.tea", title="虚构茶单", content=value,
                request_id=request, base_id=base)


@pytest.fixture
def home(tmp_path):
    folder = tmp_path / "private"
    initialize(folder)
    return folder


def test_private_files_and_reinit(home):
    original = (home / KEY_FILE).read_bytes()
    with pytest.raises(ValueError):
        initialize(home)
    assert (home / KEY_FILE).read_bytes() == original
    assert (home / DATABASE).stat().st_mode & 0o077 == 0
    (home / KEY_FILE).chmod(0o644)
    with pytest.raises(ValueError):
        LocalClients(home)


def test_duplicate_credentials_rejected(home):
    path = home / KEY_FILE
    keys = json.loads(path.read_text())
    keys["operit"] = keys["chatgpt"]
    path.write_text(json.dumps(keys))
    with pytest.raises(ValueError):
        LocalClients(home)


def test_unauthenticated_requests(home):
    keys = json.loads((home / KEY_FILE).read_text())
    with server(home) as url, httpx.Client(trust_env=False) as http:
        assert http.post(url, json={}).status_code == 401
        assert http.get(url, headers={"Authorization": "Bearer invalid"}).status_code == 401
        headers = {"Authorization": "Bearer " + keys["operit"], "Origin": "https://example.org"}
        assert http.post(url, headers=headers, json={}).status_code == 403


async def exchange(url, keys):
    async with client(url, keys["chatgpt"]) as one, client(url, keys["operit"]) as two:
        found = {t.name: t for t in (await one.list_tools()).tools}
        assert set(found) == {"memory_write", "memory_get", "memory_search", "memory_history"}
        assert "source" not in found["memory_write"].inputSchema["properties"]
        assert not found["memory_write"].annotations.readOnlyHint
        assert (await call(two, "get", fact_key="demo.tea"))["record"] is None
        first = decision("红茶", "request-01")
        a = await call(one, "write", **first)
        seen = (await call(two, "get", fact_key="demo.tea"))["record"]
        assert seen["source"] == "chatgpt" and seen["content"] == "红茶"
        assert a["saved_id"] == seen["id"]
        b = await call(two, "write", **decision("绿茶", "request-01", a["saved_id"]))
        assert b["current"]["source"] == "operit"
        retry = await call(one, "write", **first)
        assert not retry["created"] and retry["saved_id"] == a["saved_id"]
        assert retry["current"]["id"] == b["saved_id"]
        for args in (decision("乌龙", "request-02", a["saved_id"]),
                     decision("白茶", "request-01")):
            reply = await one.call_tool("memory_write", arguments=args)
            assert reply.isError and "conflict" in reply.content[0].text
        c = await call(one, "write", **decision("红茶", "request-03", b["saved_id"]))
        assert c["saved_id"] > b["saved_id"]
        assert not (await call(two, "search", query="绿茶"))["records"]
        await call(two, "write", fact_key="demo.cake", title="星砂糕",
                   content="雨后在南桥买了桂花口味的糕点。", request_id="request-04", base_id=None)
        result = await call(one, "search", query="下过雨去桥边买的甜食叫什么")
        assert [x["title"] for x in result["records"]] == ["星砂糕"]
        return c["saved_id"]


async def after_restart(url, keys, head):
    async with client(url, keys["operit"]) as two:
        current = (await call(two, "get", fact_key="demo.tea"))["record"]
        assert current["id"] == head and current["content"] == "红茶"
        p = await call(two, "history", fact_key="demo.tea", limit=2)
        q = await call(two, "history", fact_key="demo.tea", before_id=p["next_before_id"])
        assert q["next_before_id"] is None
        rows = p["records"] + q["records"]
        assert [x["content"] for x in rows] == ["红茶", "绿茶", "红茶"]
        assert [x["active_fact"] for x in rows] == [True, False, False]
        assert [x["source"] for x in rows] == ["chatgpt", "operit", "chatgpt"]


def test_two_clients_and_server_restart(home):
    keys = json.loads((home / KEY_FILE).read_text())
    with server(home) as url:
        head = asyncio.run(exchange(url, keys))
    with server(home) as url:
        asyncio.run(after_restart(url, keys, head))


def test_validation(home):
    async def check(url):
        key = json.loads((home / KEY_FILE).read_text())["operit"]
        async with client(url, key) as user:
            for value in ["  ", "x" * 4097, "password=synthetic_value"]:
                reply = await user.call_tool("memory_write", decision(value, "request-00"))
                assert reply.isError
            for args in ({"query": " "}, {"query": "糕点", "limit": 500}):
                assert (await user.call_tool("memory_search", args)).isError
            assert (await call(user, "get", fact_key="demo.tea"))["record"] is None

    with server(home) as url:
        asyncio.run(check(url))


def test_concurrent_clients(home):
    async def race(url):
        keys = json.loads((home / KEY_FILE).read_text())
        async with client(url, keys["chatgpt"]) as a, client(url, keys["operit"]) as b:
            head = (await call(a, "write", **decision("红茶", "first-000")))["saved_id"]
            replies = await asyncio.gather(
                a.call_tool("memory_write", decision("白茶", "next-001", head)),
                b.call_tool("memory_write", decision("绿茶", "next-002", head)),
            )
            assert sum(bool(r.isError) for r in replies) == 1
            assert "conflict" in next(r for r in replies if r.isError).content[0].text
            winner = "operit" if replies[0].isError else "chatgpt"
            versions = (await call(a, "history", fact_key="demo.tea"))["records"]
            assert len(versions) == 2 and versions[0]["source"] == winner
            assert versions[1]["status"] == "superseded"
    with server(home) as url:
        asyncio.run(race(url))


def test_separate_homes(home, tmp_path):
    other = tmp_path / "other"
    initialize(other)
    key1 = json.loads((home / KEY_FILE).read_text())["operit"]
    key2 = json.loads((other / KEY_FILE).read_text())["operit"]

    async def separate(first, second):
        async with client(first, key1) as a, client(second, key2) as b:
            await call(a, "write", **decision("白茶", "first-000"))
            assert (await call(b, "get", fact_key="demo.tea"))["record"] is None
            await call(b, "write", **decision("绿茶", "first-000"))
            assert (await call(a, "get", fact_key="demo.tea"))["record"]["content"] == "白茶"

    with server(home) as first, server(other) as second:
        with httpx.Client(trust_env=False) as http:
            r = http.post(second, json={}, headers={"Authorization": "Bearer " + key1})
            assert r.status_code == 401
        asyncio.run(separate(first, second))
