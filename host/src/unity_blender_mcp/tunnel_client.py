"""Outbound WSS reverse-tunnel client connecting Windows Host to Self-Hosted Relay Server."""

from __future__ import annotations

import asyncio
import base64
import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx
import websockets

from .config import AppConfig
from .state import RuntimeState

_BACKOFF_SCHEDULE = (1.0, 2.0, 5.0, 15.0)
_HOP_BY_HOP_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "host",
        "content-length",
    }
)
_CHUNK_SIZE = 256 * 1024  # 256 KiB binary chunk -> ~341 KiB base64 JSON frame


@dataclass
class _PendingRequest:
    req_id: str
    method: str
    path: str
    query: str
    headers: dict[str, str]
    body_parts: list[bytes] = field(default_factory=list)


class RelayTunnelClient:
    """Maintains an outbound WSS connection to the public Relay and multiplexes local MCP HTTP calls."""

    def __init__(
        self,
        get_config: Callable[[], AppConfig],
        state: RuntimeState,
    ) -> None:
        self._get_config = get_config
        self._state = state
        self._stop_event = asyncio.Event()
        self._runner_task: asyncio.Task[None] | None = None
        self._send_lock = asyncio.Lock()
        self._inflight_tasks: dict[str, asyncio.Task[None]] = {}
        self._pending_reqs: dict[str, _PendingRequest] = {}
        self._reconnect_count = 0
        self._last_pong_mono: float = 0.0
        self._handshake_verified: bool = False

    async def start(self) -> None:
        if self._runner_task is not None and not self._runner_task.done():
            return
        self._stop_event.clear()
        self._runner_task = asyncio.create_task(self._run_loop(), name="relay-tunnel-client")

    async def stop(self) -> None:
        self._stop_event.set()
        for task in list(self._inflight_tasks.values()):
            task.cancel()
        self._inflight_tasks.clear()
        self._pending_reqs.clear()
        if self._runner_task is not None:
            self._runner_task.cancel()
            try:
                await self._runner_task
            except asyncio.CancelledError:
                pass
            self._runner_task = None
        self._state.update_tunnel(state="disconnected", clear_rtt=True)

    async def _send_json(self, ws: Any, payload: dict[str, Any]) -> None:
        data = json.dumps(payload, separators=(",", ":"))
        async with self._send_lock:
            await ws.send(data)

    async def _run_loop(self) -> None:
        attempt = 0
        while not self._stop_event.is_set():
            cfg = self._get_config()
            ws_url = cfg.tunnel.relay.ws_url.strip()
            if not ws_url:
                self._state.update_tunnel(
                    mode="relay",
                    state="error",
                    last_error="tunnel.relay.ws_url is empty",
                    clear_rtt=True,
                )
                await asyncio.sleep(3.0)
                continue

            public_url = cfg.tunnel.relay.public_url.strip()
            self._state.update_tunnel(
                mode="relay",
                state="connecting",
                public_url=public_url,
                reconnect_count=self._reconnect_count,
                last_error="",
            )

            headers = {
                "X-Host-Token": cfg.tunnel.relay.host_token,
                "X-Host-Id": cfg.tunnel.relay.host_id or "win-host",
            }
            try:
                async with websockets.connect(
                    ws_url,
                    additional_headers=headers,
                    max_size=8 * 1024 * 1024,
                    ping_interval=None,
                    open_timeout=15.0,
                    close_timeout=5.0,
                ) as ws:
                    attempt = 0
                    self._handshake_verified = False
                    self._last_pong_mono = time.monotonic()
                    # Stay in 'connecting' until first real pong confirms live bidirectional tunnel!
                    self._state.update_tunnel(
                        mode="relay",
                        state="connecting",
                        public_url=public_url,
                        last_error="",
                    )
                    hb_task = asyncio.create_task(
                        self._heartbeat_loop(ws, cfg.tunnel.relay.heartbeat_sec),
                        name="relay-heartbeat",
                    )
                    try:
                        await self._recv_loop(ws)
                    finally:
                        hb_task.cancel()
                        try:
                            await hb_task
                        except asyncio.CancelledError:
                            pass
                        for t in list(self._inflight_tasks.values()):
                            t.cancel()
                        self._inflight_tasks.clear()
                        self._pending_reqs.clear()

            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._reconnect_count += 1
                backoff = _BACKOFF_SCHEDULE[min(attempt, len(_BACKOFF_SCHEDULE) - 1)]
                attempt += 1
                self._state.update_tunnel(
                    mode="relay",
                    state="disconnected",
                    reconnect_count=self._reconnect_count,
                    clear_rtt=True,
                    last_error=f"{type(exc).__name__}: {exc} (retry in {backoff:.0f}s)",
                )
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    pass

    async def _heartbeat_loop(self, ws: Any, interval_sec: float) -> None:
        interval = max(5.0, float(interval_sec))
        max_silence = max(20.0, interval * 2.5)
        while not self._stop_event.is_set():
            ts_ms = int(time.time() * 1000)
            await self._send_json(ws, {"type": "ping", "ts_ms": ts_ms})
            # Wait briefly on first handshake, then check liveness every interval
            wait_step = 4.0 if not self._handshake_verified else interval
            await asyncio.sleep(wait_step)
            silence = time.monotonic() - self._last_pong_mono
            if (not self._handshake_verified and silence > 10.0) or silence > max_silence:
                self._state.update_tunnel(
                    mode="relay",
                    state="disconnected",
                    clear_rtt=True,
                    last_error=f"Heartbeat pong timeout ({silence:.0f}s), reconnecting...",
                )
                try:
                    await ws.close()
                except Exception:
                    pass
                return

    async def _recv_loop(self, ws: Any) -> None:
        async for raw in ws:
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8", errors="replace")
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue

            mtype = msg.get("type")
            if mtype == "ping":
                await self._send_json(ws, {"type": "pong", "ts_ms": msg.get("ts_ms", 0)})
                self._last_pong_mono = time.monotonic()
                self._state.update_tunnel(last_heartbeat_ts=time.time())
            elif mtype == "pong":
                sent_ms = msg.get("ts_ms")
                now_ms = int(time.time() * 1000)
                rtt = max(0.0, float(now_ms - int(sent_ms))) if sent_ms else None
                self._last_pong_mono = time.monotonic()
                self._handshake_verified = True
                self._state.update_tunnel(
                    mode="relay",
                    state="connected",
                    rtt_ms=rtt,
                    last_heartbeat_ts=time.time(),
                    last_error="",
                )
            elif mtype == "req_start":
                req_id = str(msg["req_id"])
                self._pending_reqs[req_id] = _PendingRequest(
                    req_id=req_id,
                    method=str(msg.get("method", "POST")),
                    path=str(msg.get("path", "/mcp")),
                    query=str(msg.get("query", "")),
                    headers={str(k): str(v) for k, v in (msg.get("headers") or {}).items()},
                )
            elif mtype == "req_chunk":
                req_id = str(msg.get("req_id", ""))
                pending = self._pending_reqs.get(req_id)
                if pending is not None and msg.get("data_b64"):
                    pending.body_parts.append(base64.b64decode(msg["data_b64"]))
            elif mtype == "req_end":
                req_id = str(msg.get("req_id", ""))
                pending = self._pending_reqs.pop(req_id, None)
                if pending is not None:
                    task = asyncio.create_task(
                        self._forward_to_local(ws, pending),
                        name=f"relay-req-{req_id[:8]}",
                    )
                    self._inflight_tasks[req_id] = task
                    task.add_done_callback(lambda _t, rid=req_id: self._inflight_tasks.pop(rid, None))
            elif mtype == "req_cancel":
                req_id = str(msg.get("req_id", ""))
                self._pending_reqs.pop(req_id, None)
                task = self._inflight_tasks.pop(req_id, None)
                if task is not None:
                    task.cancel()

    async def _forward_to_local(self, ws: Any, req: _PendingRequest) -> None:
        cfg = self._get_config()
        base = f"http://{cfg.server.host}:{cfg.server.port}"
        path = req.path if req.path.startswith("/") else f"/{req.path}"
        url = f"{base}{path}"
        if req.query:
            url = f"{url}?{req.query}"

        fwd_headers = {
            k: v for k, v in req.headers.items() if k.lower() not in _HOP_BY_HOP_HEADERS
        }
        body = b"".join(req.body_parts)

        try:
            timeout = httpx.Timeout(connect=10.0, read=None, write=60.0, pool=10.0)
            async with httpx.AsyncClient(timeout=timeout) as client:
                async with client.stream(
                    req.method,
                    url,
                    headers=fwd_headers,
                    content=body if body else None,
                ) as resp:
                    resp_headers = {
                        k: v
                        for k, v in resp.headers.items()
                        if k.lower() not in _HOP_BY_HOP_HEADERS
                    }
                    await self._send_json(
                        ws,
                        {
                            "type": "res_start",
                            "req_id": req.req_id,
                            "status": resp.status_code,
                            "headers": resp_headers,
                        },
                    )

                    is_sse = "text/event-stream" in resp.headers.get("content-type", "").lower()
                    chunk_sz = None if is_sse else _CHUNK_SIZE
                    async for chunk in resp.aiter_bytes(chunk_size=chunk_sz):
                        if not chunk:
                            continue
                        # Split oversized chunks cleanly so each WS frame stays well under max_size
                        for offset in range(0, len(chunk), _CHUNK_SIZE):
                            part = chunk[offset : offset + _CHUNK_SIZE]
                            await self._send_json(
                                ws,
                                {
                                    "type": "res_chunk",
                                    "req_id": req.req_id,
                                    "data_b64": base64.b64encode(part).decode("ascii"),
                                },
                            )

                    await self._send_json(ws, {"type": "res_end", "req_id": req.req_id})
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            try:
                await self._send_json(
                    ws,
                    {
                        "type": "res_error",
                        "req_id": req.req_id,
                        "status": 502,
                        "error": f"Local host forward failed: {type(exc).__name__}: {exc}",
                    },
                )
            except Exception:
                pass
