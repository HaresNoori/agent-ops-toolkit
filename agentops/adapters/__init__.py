"""Adapters that put the approval gate in front of existing agent stacks.

  mcp_gateway  any stdio MCP server, gated per tool (stdlib only)
  langgraph_gate  a LangGraph propose -> human review (interrupt) -> execute pattern
"""
