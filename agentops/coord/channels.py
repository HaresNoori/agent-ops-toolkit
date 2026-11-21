"""One accountable sender per channel.

The system agent registers exactly one sender per outbound channel (email,
social DMs, ...). Any other agent that tries to send on that channel is refused.
With a single writer per channel, the sent-ledger check-then-send is race-free
without distributed locking.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from .roles import Agent, Role, RoleError


class ChannelRegistry:
    def __init__(self, path: str | Path):
        self.path = Path(path)

    def _read(self) -> dict:
        return json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}

    def assign(self, actor: Agent, channel: str, sender: str, replace: bool = False) -> None:
        actor.require(Role.SYSTEM)
        reg = self._read()
        if reg.get(channel) not in (None, sender) and not replace:
            raise RoleError(f"channel '{channel}' already has sender '{reg[channel]}'; reassign explicitly")
        reg[channel] = sender
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(reg, sort_keys=True, indent=1), encoding="utf-8", newline="\n")
        os.replace(tmp, self.path)  # atomic swap

    def sender(self, channel: str) -> str | None:
        return self._read().get(channel)

    def require_sender(self, agent_name: str, channel: str) -> None:
        owner = self.sender(channel)
        if owner is None:
            raise RoleError(f"channel '{channel}' has no registered sender; nobody may send")
        if owner != agent_name:
            raise RoleError(f"{agent_name} is not the sender for '{channel}' (sender is {owner})")
