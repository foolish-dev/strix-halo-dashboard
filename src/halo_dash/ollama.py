"""Ollama as a backend.

Ollama starts one llama-server per loaded model, on a port it picks itself and
without --metrics. Its own API says which models are loaded (/api/ps) and which
file each one was built from (/api/show); the process list says which port
serves that file. The slots of that llama-server then show the live request.
Everything here only reads: it never loads, unloads or keeps a model alive.
"""

from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path

import httpx

from halo_dash.config import Backend
from halo_dash.llama import (
    ServiceView,
    SlotView,
    _down,
    _get,
    _slots_from_response,
    parse_slots,
    service_from_parts,
)

_FROM = re.compile(r"^FROM\s+(\S+)", re.MULTILINE)


def find_runners(proc_root: Path) -> dict[str, int]:
    """Map each model file a running llama-server serves to its port."""
    runners: dict[str, int] = {}
    try:
        entries = [entry for entry in proc_root.iterdir() if entry.name.isdigit()]
    except OSError:
        return runners
    for entry in entries:
        try:
            raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        args = raw.decode("utf-8", errors="replace").split("\0")
        if not args or not args[0].endswith("llama-server"):
            continue
        model = _arg(args, "--model") or _arg(args, "-m")
        port = _arg(args, "--port")
        if model and port and port.isdigit():
            runners[model] = int(port)
    return runners


def _arg(args: list[str], flag: str) -> str | None:
    for index, value in enumerate(args[:-1]):
        if value == flag:
            return args[index + 1]
    return None


class OllamaPoller:
    def __init__(self, proc_root: Path = Path("/proc")):
        self.proc_root = proc_root
        self._files: dict[str, str | None] = {}
        self._runners: dict[str, int] = {}
        self._loaded: tuple[str, ...] = ()
        self._decoded: dict[tuple[str, int, int | None], tuple[int, float, float | None]] = {}

    async def poll(self, client: httpx.AsyncClient, backend: Backend) -> list[tuple[ServiceView, list[SlotView]]]:
        base = backend.url.rstrip("/")
        ps = await _get(client, f"{base}/api/ps")
        if isinstance(ps, Exception):
            return [(_down(backend, f"llama_unreachable|{ps.__class__.__name__}"), [])]
        if not isinstance(ps, httpx.Response) or ps.status_code >= 400:
            code = ps.status_code if isinstance(ps, httpx.Response) else 0
            return [(_down(backend, f"llama_health|{code}"), [])]
        models = _loaded_models(ps)
        if not models:
            self._loaded = ()
            self._decoded.clear()
            return [(service_from_parts(backend, [], {}, None, None), [])]

        names = tuple(sorted(name for name, _ctx in models))
        rescan = names != self._loaded
        self._loaded = names
        rows = list(await asyncio.gather(*(self._one(client, backend, base, name, ctx, rescan) for name, ctx in models)))
        if len(rows) > 1:
            for service, _slots in rows:
                service.name = service.model or service.name
        return rows

    async def _one(
        self,
        client: httpx.AsyncClient,
        backend: Backend,
        base: str,
        name: str,
        context: int,
        rescan: bool,
    ) -> tuple[ServiceView, list[SlotView]]:
        if name not in self._files:
            self._files[name] = await _model_file(client, base, name)
        path = self._files[name]
        if rescan or (path and path not in self._runners):
            self._runners = await asyncio.to_thread(find_runners, self.proc_root)
        port = self._runners.get(path) if path else None
        slots: list[SlotView] = []
        error = None
        if port is not None:
            response = await _get(client, f"http://127.0.0.1:{port}/slots")
            if isinstance(response, Exception):
                # The runner went away; look for its replacement next time.
                self._runners.pop(path, None)
            else:
                slots, error = _ollama_slots(response)
                self._rates(name, slots)
        service = service_from_parts(backend, slots, {}, name, error)
        if not service.context_total:
            service.context_total = context
        return service, slots

    def _rates(self, name: str, slots: list[SlotView]) -> None:
        """Ollama's runner reports no speed, so derive it from the token count."""
        now = time.monotonic()
        seen = set()
        for slot in slots:
            key = (name, slot.slot_id, slot.task_id)
            seen.add(key)
            if slot.status != "generating":
                self._decoded.pop(key, None)
                continue
            previous = self._decoded.get(key)
            rate = previous[2] if previous else None
            if previous and now > previous[1] and slot.output_tokens > previous[0]:
                rate = round((slot.output_tokens - previous[0]) / (now - previous[1]), 2)
            if previous is None or slot.output_tokens != previous[0]:
                self._decoded[key] = (slot.output_tokens, now, rate)
            if slot.tps is None:
                slot.tps = rate
        for key in [key for key in self._decoded if key[0] == name and key not in seen]:
            del self._decoded[key]


def _loaded_models(response: httpx.Response) -> list[tuple[str, int]]:
    try:
        payload = response.json()
    except ValueError:
        return []
    rows = payload.get("models") if isinstance(payload, dict) else None
    models: list[tuple[str, int]] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        name = str(row.get("name") or row.get("model") or "")
        if name:
            models.append((name, int(row.get("context_length") or 0)))
    return models


async def _model_file(client: httpx.AsyncClient, base: str, name: str) -> str | None:
    try:
        response = await client.post(f"{base}/api/show", json={"model": name})
    except httpx.HTTPError:
        return None
    if response.status_code >= 400:
        return None
    try:
        modelfile = response.json().get("modelfile")
    except (ValueError, AttributeError):
        return None
    match = _FROM.search(modelfile) if isinstance(modelfile, str) else None
    return match.group(1) if match else None


def _ollama_slots(response: httpx.Response) -> tuple[list[SlotView], str | None]:
    if response.status_code >= 400:
        return _slots_from_response(response)
    try:
        payload = response.json()
    except ValueError:
        return [], "slots_json"
    rows = payload if isinstance(payload, list) else []
    for row in rows:
        # Tokens reused from the cache count as read, or a request that reuses
        # most of its prompt would look stuck reading while it is answering.
        if isinstance(row, dict) and row.get("n_prompt_tokens_cache"):
            row["n_prompt_tokens_processed"] = int(row.get("n_prompt_tokens_processed") or 0) + int(
                row["n_prompt_tokens_cache"]
            )
    return parse_slots(rows), None


async def fetch_ollama_version(client: httpx.AsyncClient, base: str) -> str | None:
    response = await _get(client, f"{base.rstrip('/')}/api/version")
    if not isinstance(response, httpx.Response) or response.status_code >= 400:
        return None
    try:
        version = response.json().get("version")
    except (ValueError, AttributeError):
        return None
    return f"Ollama {version}" if isinstance(version, str) and version else None

