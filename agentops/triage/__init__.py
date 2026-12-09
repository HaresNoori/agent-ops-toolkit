"""Inbox triage: an offline, rule-based reader for exported e-mail.

Reads a folder of .eml files, an .mbox file or a JSON file and writes a table of ACTIONABLE and NOISE messages, each
with the rule that fired, an owner, the sentence carrying the ask and a deadline. No model, no network, no sending.
Nothing is imported here. Run it with `python -m agentops.triage`.
"""
