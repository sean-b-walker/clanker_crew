import os
import unittest

from models import BASES, DEFAULT_MODELS, GO_BASE, Ledger, USER_AGENT, build_request, call, message_text


class GoRequestTest(unittest.TestCase):
    def test_points_at_go_and_names_the_session(self):
        req = build_request({"model": "grok-4.7"}, key="test-key", session="ses_t")
        self.assertEqual(req.full_url, GO_BASE + "/chat/completions")
        self.assertEqual(req.get_header("User-agent"), USER_AGENT)
        self.assertEqual(req.get_header("X-opencode-session"), "ses_t")
        self.assertEqual(req.get_header("Authorization"), "Bearer test-key")
        self.assertEqual(BASES["cheap"], GO_BASE)
        self.assertIn("/inference/go/", GO_BASE)

    def test_cheap_call_uses_the_default_and_list_cost(self):
        seen = {}

        def post(body):
            seen["model"] = body["model"]
            return {
                "choices": [{"message": {"content": "{\"tasks\":[]}"}}],
                "usage": {"total_tokens": 40, "cost": 0, "opencode": {"list_cost": 0.02}},
            }

        ledger = Ledger(1)
        text = call("cheap", "plan this", ledger=ledger, post=post)
        self.assertEqual(seen["model"], DEFAULT_MODELS["cheap"])
        self.assertIn("tasks", text)
        self.assertEqual(ledger.spent, 0.02)

    def test_strips_a_provider_prefix(self):
        seen = {}

        def post(body):
            seen["model"] = body["model"]
            return {"choices": [{"message": {"content": "ok"}}], "usage": {"opencode": {"list_cost": 0}}}

        previous = os.environ.get("CHEAP_MODEL")
        os.environ["CHEAP_MODEL"] = "opencode-go/some-model"
        try:
            call("cheap", "x", ledger=Ledger(1), post=post)
        finally:
            if previous is None:
                os.environ.pop("CHEAP_MODEL", None)
            else:
                os.environ["CHEAP_MODEL"] = previous
        self.assertEqual(seen["model"], "some-model")

    def test_reads_reasoning_when_content_is_empty(self):
        payload = {"choices": [{"message": {"content": "", "reasoning_content": "{\"ok\":true}"}}]}
        self.assertEqual(message_text(payload), "{\"ok\":true}")

    def test_reads_a_responses_shaped_payload(self):
        payload = {"output": [{"content": [{"type": "output_text", "text": "done"}]}]}
        self.assertEqual(message_text(payload), "done")


if __name__ == "__main__":
    unittest.main()
