"""Redaction before any text leaves this machine for an external LLM.

What the v2 data actually contains (verified):
  * internal IPv4 addresses   e.g. login sources, Redfish subscriber URLs
  * login account names        e.g. "Login attempt alert for <user> from ..."
  * DOMAIN\\user accounts       e.g. "<domain>\\<account>"
  * e-mail style accounts      e.g. "<name>@<customer-domain>"

Placeholders are consistent within one investigation ([IP_1] is always the same
address), so the LLM can still reason "repeated failures from [IP_1]". The
mapping never leaves this process; restore() puts real values back into the
final summary so agents see the actual addresses.
"""
import re
from typing import Dict

EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
DOMAIN_USER_RE = re.compile(r"\b[\w.-]+\\[\w.$-]+")
IPV4_RE = re.compile(r"\b(?:25[0-5]|2[0-4]\d|1?\d?\d)(?:\.(?:25[0-5]|2[0-4]\d|1?\d?\d)){3}\b")
# Account names in iDRAC login messages: "... for <user> from <ip> ..."
LOGIN_USER_RE = re.compile(r"(?<=\bfor )(?!user\b)[\w.@\\$-]+(?= from\b)")
# The literal word "user" in "Unable to log in for user from" is not an account.

PLACEHOLDER_RE = re.compile(r"\[(?:IP|EMAIL|USER)_\d+\]")


class Redactor:
    def __init__(self) -> None:
        self._forward: Dict[str, str] = {}
        self._reverse: Dict[str, str] = {}
        self._counters: Dict[str, int] = {}

    def _placeholder(self, kind: str, value: str) -> str:
        if value in self._forward:
            return self._forward[value]
        self._counters[kind] = self._counters.get(kind, 0) + 1
        token = f"[{kind}_{self._counters[kind]}]"
        self._forward[value] = token
        self._reverse[token] = value
        return token

    def redact(self, text):
        if not isinstance(text, str) or not text:
            return text
        text = EMAIL_RE.sub(lambda m: self._placeholder("EMAIL", m.group(0)), text)
        text = DOMAIN_USER_RE.sub(lambda m: self._placeholder("USER", m.group(0)), text)
        text = LOGIN_USER_RE.sub(lambda m: self._placeholder("USER", m.group(0)), text)
        text = IPV4_RE.sub(lambda m: self._placeholder("IP", m.group(0)), text)
        return text

    def redact_obj(self, obj):
        """Redact every string inside nested dicts/lists."""
        if isinstance(obj, str):
            return self.redact(obj)
        if isinstance(obj, list):
            return [self.redact_obj(v) for v in obj]
        if isinstance(obj, dict):
            return {k: self.redact_obj(v) for k, v in obj.items()}
        return obj

    def restore(self, obj):
        """Put real values back (used on the LLM output, locally)."""
        if isinstance(obj, str):
            return PLACEHOLDER_RE.sub(lambda m: self._reverse.get(m.group(0), m.group(0)), obj)
        if isinstance(obj, list):
            return [self.restore(v) for v in obj]
        if isinstance(obj, dict):
            return {k: self.restore(v) for k, v in obj.items()}
        return obj

    @property
    def replaced_count(self) -> int:
        return len(self._forward)


class NoRedaction(Redactor):
    """Used only when REDACT_BEFORE_LLM=false (local model)."""

    def redact(self, text):
        return text
