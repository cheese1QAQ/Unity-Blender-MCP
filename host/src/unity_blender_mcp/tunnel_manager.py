"""Unified tunnel controller switching cleanly between local, cloudflare, and relay modes."""

from __future__ import annotations

from .cloudflared import CloudflaredManager
from .config import ConfigManager
from .state import RuntimeState
from .tunnel_client import RelayTunnelClient


class TunnelManager:
    def __init__(self, config_manager: ConfigManager, state: RuntimeState) -> None:
        self._config_manager = config_manager
        self._state = state
        self._relay = RelayTunnelClient(config_manager.get, state)
        self._cloudflare = CloudflaredManager(config_manager.get, state)
        self._active_mode: str = "local"

    async def start(self) -> None:
        cfg = self._config_manager.get()
        mode = cfg.tunnel.mode
        self._active_mode = mode
        if mode == "relay":
            await self._relay.start()
        elif mode == "cloudflare":
            await self._cloudflare.start()
        else:
            self._state.update_tunnel(
                mode="local",
                state="disabled",
                public_url=cfg.local_mcp_url(),
                clear_rtt=True,
                last_error="",
            )

    async def stop(self) -> None:
        await self._relay.stop()
        await self._cloudflare.stop()

    async def restart(self) -> None:
        await self.stop()
        await self.start()
