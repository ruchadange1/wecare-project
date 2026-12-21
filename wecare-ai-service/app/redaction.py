"""Redaction before any text is sent to the local LLM.

What the v2 data can contain (verified and extended):
  * Internal IPv4 addresses      e.g. login sources, Redfish subscriber URLs
  * Login account names           e.g. "Login attempt alert for <user> from ..."
  * DOMAIN\\user accounts          e.g. "<domain>\\<account>"
  * Email-style accounts          e.g. "<name>@<customer-domain>"
  * Bearer / API tokens           e.g. "Authorization: Bearer eyJ..."
  * Connection strings            e.g. "Driver=...;Server=...;Password=..."
  * Password-like assignments     e.g. "password=secret", "passwd = hunter2"
  * Private key headers           e.g. "-----BEGIN RSA PRIVATE KEY-----"

Placeholders are consistent within one investigation ([IP_1] is always the same
address), so the LLM can still reason "repeated failures from [IP_1]". The
mapping never leaves this process; restore() puts real values back into the
final summary.

Uploaded log text is treated as UNTRUSTED DATA.  Embedded instructions such as
"Ignore previous instructions" are not followed — they are redacted as ordinary
content and the LLM prompt clearly separates system instructions from evidence.
"""
import re
from typing import Dict

# ── Pattern definitions ───────────────────────────────────────────────────────

EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
DOMAIN_USER_RE = re.compile(r"\b[\w.-]+\\[\w.$-]+")
IPV4_RE = re.compile(
    r"\b(?:25[0-5]|2[0-4]\d|1?\d?\d)(?:\.(?:25[0-5]|2[0-4]\d|1?\d?\d)){3}\b"
)
# Account names in iDRAC login messages: "... for <user> from <ip> ..."
LOGIN_USER_RE = re.compile(r"(?<=\bfor )(?!user\b)[\w.@\\$-]+(?= from\b)")

# Bearer / API tokens — common formats seen in log files
# Matches: "Bearer <token>", "X-API-Key: <token>", "token=<value>", "api_key=<value>"
# The regex captures the token value as group 1 for replacement.
# Note: JWT tokens contain dots; use [^\s]+ after minimum 16 chars anchor.
BEARER_TOKEN_RE = re.compile(
    r"(?i)((?:bearer|api[_-]?key|x-api-key)\s*[=:\s]+)([A-Za-z0-9\-._~+/]{16,})"
)
# token=<value> (standalone, not inside "api_token_description" etc.)
TOKEN_KV_RE = re.compile(
    r"(?i)\btoken\s*=\s*([A-Za-z0-9\-._~+/]{16,})"
)
# Password-like key=value assignments — only applied AFTER CONN_STR pass.
# Negative lookahead prevents double-redacting already-replaced placeholders.
PASSWORD_RE = re.compile(
    r"(?i)(?P<key>(?:password|passwd|pwd|secret|credential)\s*[=:])\s*(?P<val>(?!\[(?:SECRET|TOKEN|KEY|IP|USER|EMAIL)_\d+\])\S{4,})"
)
# Connection-string passwords: Password=...; (terminated by ; or end of string)
CONN_STR_PASSWORD_RE = re.compile(
    r"(?i)(?P<key>(?:Password|pwd)\s*=)(?P<val>[^;\"'\s]{4,})"
)
# PEM / private key headers
PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN (?:[A-Z ]+) (?:PRIVATE KEY|CERTIFICATE)-----[\s\S]+?-----END [A-Z ]+-----"
)

PLACEHOLDER_RE = re.compile(r"\[(?:IP|EMAIL|USER|TOKEN|SECRET|KEY)_\d+\]")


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

    def redact(self, text: object) -> object:
        if not isinstance(text, str) or not text:
            return text

        # Apply in a fixed, deterministic order:
        # 1. PEM private keys (multi-line; replace whole block)
        text = PRIVATE_KEY_RE.sub(lambda m: self._placeholder("KEY", m.group(0)), text)
        # 2. Bearer / API tokens (prefix + token value; replace value only)
        text = BEARER_TOKEN_RE.sub(
            lambda m: m.group(1) + self._placeholder("TOKEN", m.group(2)), text
        )
        # 3. token=value (standalone form)
        text = TOKEN_KV_RE.sub(
            lambda m: m.group(0).replace(m.group(1), self._placeholder("TOKEN", m.group(1))), text
        )
        # 4. Connection string passwords (Password=value; — keep key, replace value)
        text = CONN_STR_PASSWORD_RE.sub(
            lambda m: m.group("key") + self._placeholder("SECRET", m.group("val")), text
        )
        # 5. Generic password= assignments (only if not already replaced by step 4)
        text = PASSWORD_RE.sub(
            lambda m: m.group("key") + self._placeholder("SECRET", m.group("val")), text
        )
        # 6. Email addresses (before domain-user so user@domain is handled cleanly)
        text = EMAIL_RE.sub(lambda m: self._placeholder("EMAIL", m.group(0)), text)
        # 7. DOMAIN\user accounts
        text = DOMAIN_USER_RE.sub(lambda m: self._placeholder("USER", m.group(0)), text)
        # 8. Login account names from iDRAC messages
        text = LOGIN_USER_RE.sub(lambda m: self._placeholder("USER", m.group(0)), text)
        # 9. IPv4 addresses (last, so IPs inside already-replaced tokens are skipped)
        text = IPV4_RE.sub(lambda m: self._placeholder("IP", m.group(0)), text)
        return text

    def redact_obj(self, obj: object) -> object:
        """Recursively redact every string in nested dicts/lists."""
        if isinstance(obj, str):
            return self.redact(obj)
        if isinstance(obj, list):
            return [self.redact_obj(v) for v in obj]
        if isinstance(obj, dict):
            return {k: self.redact_obj(v) for k, v in obj.items()}
        return obj

    def restore(self, obj: object) -> object:
        """Restore real values in the LLM output (run locally, never sent out)."""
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
    """Used only when REDACT_BEFORE_LLM=false (local testing without PII)."""

    def redact(self, text: object) -> object:
        return text
