from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx

from halo_dash.config import Backend, load_config
from halo_dash.ollama import OllamaPoller, fetch_ollama_version, find_runners

BLOB = "/var/lib/ollama/blobs/sha256-abc"


def _proc(tmp_path: Path, port: int = 42455) -> Path:
    proc = tmp_path / "proc"
    runner = proc / "100"
    runner.mkdir(parents=True)
    args = ["/usr/lib/ollama/llama-server", "--model", BLOB, "--port", str(port), "--host", "127.0.0.1"]
    (runner / "cmdline").write_bytes("\0".join(args).encode() + b"\0")
    other = proc / "200"
    other.mkdir()
    (other / "cmdline").write_bytes(b"/usr/bin/ollama\0serve\0")
    (proc / "self").mkdir()
    return proc


def test_find_runners_reads_model_and_port(tmp_path: Path):
    assert find_runners(_proc(tmp_path)) == {BLOB: 42455}


def test_ollama_backend_shows_the_loaded_model_and_its_live_request(tmp_path: Path):
    seen: list[tuple[str, str]] = []
    slot = {
        "id": 0,
        "n_ctx": 32768,
        "is_processing": True,
        "id_task": 4,
        "n_prompt_tokens": 1000,
        "n_prompt_tokens_processed": 40,
        "n_prompt_tokens_cache": 960,
        "next_token": [{"n_decoded": 25}],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, str(request.url)))
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": [{"name": "thanatos:latest", "context_length": 32768}]})
        if request.url.path == "/api/show":
            assert json.loads(request.content) == {"model": "thanatos:latest"}
            return httpx.Response(200, json={"modelfile": f"# comment\nFROM {BLOB}\nFROM /other/mmproj\n"})
        if request.url.port == 42455 and request.url.path == "/slots":
            return httpx.Response(200, json=[slot])
        return httpx.Response(404)

    async def run():
        poller = OllamaPoller(_proc(tmp_path))
        backend = Backend("ollama", "http://ollama.example:11434", kind="ollama")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            first = await poller.poll(client, backend)
            await poller.poll(client, backend)
            return first

    rows = asyncio.run(run())
    service, slots = rows[0]
    assert service.name == "ollama"
    assert service.model == "thanatos:latest"
    # 960 cached + 40 read covers the prompt, so this is answering, not reading.
    assert service.state == "generating"
    assert slots[0].output_tokens == 25
    assert service.context_total == 32768
    # The model file is looked up once, not on every poll.
    assert [url for method, url in seen if method == "POST"] == ["http://ollama.example:11434/api/show"]
    # Nothing but reads of status: no generate, chat or pull.
    assert {url.rsplit("/", 1)[-1] for _method, url in seen} == {"ps", "show", "slots"}


def test_ollama_backend_is_idle_with_nothing_loaded_and_down_when_unreachable(tmp_path: Path):
    def idle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"models": []})

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    async def run(handler):
        poller = OllamaPoller(tmp_path)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await poller.poll(client, Backend("ollama", "http://ollama.example:11434", kind="ollama"))

    service, slots = asyncio.run(run(idle))[0]
    assert (service.state, service.model, slots) == ("idle", None, [])
    service, _slots = asyncio.run(run(down))[0]
    assert service.state == "error"


def test_ollama_version_and_config_type(tmp_path: Path, monkeypatch):
    async def run():
        transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"version": "0.40.19"}))
        async with httpx.AsyncClient(transport=transport) as client:
            return await fetch_ollama_version(client, "http://ollama.example:11434/")

    assert asyncio.run(run()) == "Ollama 0.40.19"
    path = tmp_path / "config.yaml"
    path.write_text(
        "backends:\n  - name: ollama\n    type: ollama\n    url: http://127.0.0.1:11434\n"
        "  - name: plain\n    url: http://127.0.0.1:8080\n",
        encoding="utf-8",
    )
    assert [backend.kind for backend in load_config(path).backends] == ["ollama", "llama"]
