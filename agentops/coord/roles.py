"""Role split for agent teams.

FINDER  sources candidates and appends them to the inbox. Cannot claim, draft or send.
WORKER  claims a row, qualifies it, drafts, and (if it is the channel's sender) sends.
SYSTEM  owns the rules: assigns channel senders, reconciles stale claims, runs audits.
        It never does a worker's job.

Separating these stops the common failure where every agent does everything and
two of them email the same person.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class Role(str, Enum):
    FINDER = "finder"
    WORKER = "worker"
    SYSTEM = "system"


class RoleError(PermissionError):
    pass


@dataclass(frozen=True)
class Agent:
    name: str
    role: Role

    def require(self, *roles: Role) -> None:
        if self.role not in roles:
            allowed = "/".join(r.value for r in roles)
            raise RoleError(f"{self.name} ({self.role.value}) may not do this; needs {allowed}")
