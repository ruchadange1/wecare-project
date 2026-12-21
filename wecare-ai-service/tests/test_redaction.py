"""Privacy: what leaves the machine must not contain IPs or account names."""
import unittest

from app.redaction import Redactor


class RedactionTests(unittest.TestCase):
    def test_redacts_and_restores(self):
        r = Redactor()
        text = ("Login attempt alert for svc.monitor from 10.226.1.9 using API. "
                "Unable to log in for corp\\snowuser from 10.226.1.9. "
                "Account ops@customer-bank.com from 10.1.2.3")
        red = r.redact(text)
        for secret in ("10.226.1.9", "svc.monitor", "corp\\snowuser", "ops@customer-bank.com", "10.1.2.3"):
            self.assertNotIn(secret, red)
        self.assertEqual(red.count("[IP_1]"), 2)  # same IP -> same placeholder
        self.assertEqual(r.restore(red), text)

    def test_generic_word_user_is_not_redacted(self):
        self.assertIn("for user from", Redactor().redact("Unable to log in for user from 1.2.3.4 using SSH."))

    def test_nested_objects(self):
        r = Redactor()
        out = r.redact_obj({"a": ["from 10.0.0.1"], "n": 5})
        self.assertEqual(out, {"a": ["from [IP_1]"], "n": 5})
