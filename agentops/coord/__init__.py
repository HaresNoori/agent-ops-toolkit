"""Multi-agent coordination: roles, a claim-before-work lead inbox, one sender per channel."""
from .channels import ChannelRegistry
from .inbox import LeadInbox
from .roles import Agent, Role, RoleError

__all__ = ["Agent", "Role", "RoleError", "LeadInbox", "ChannelRegistry"]
