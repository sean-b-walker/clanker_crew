import unittest

from schemas import SchemaError, decision, parse_plan, verdict

GOOD = """
{
  "tasks": [
    {
      "id": "t1",
      "role": "implement",
      "tier": "strong",
      "prompt": "Add GET /health that returns 200 and {\\"ok\\": true}.",
      "acceptance": ["GET /health returns 200"],
      "files": ["app.py"]
    }
  ]
}
"""


class ParsePlanTest(unittest.TestCase):
    def test_accepts_a_task_the_runner_can_route(self):
        plan = parse_plan(GOOD)
        self.assertEqual(plan.tasks[0].id, "t1")
        self.assertEqual(plan.tasks[0].files, ["app.py"])

    def test_accepts_json_wrapped_in_a_fence(self):
        plan = parse_plan("```json\n" + GOOD + "\n```")
        self.assertEqual(len(plan.tasks), 1)

    def test_rejects_prose(self):
        with self.assertRaises(SchemaError):
            parse_plan("You should probably add a health check.")

    def test_rejects_empty_acceptance(self):
        raw = GOOD.replace('["GET /health returns 200"]', "[]")
        with self.assertRaises(SchemaError):
            parse_plan(raw)

    def test_rejects_a_tier_the_table_does_not_have(self):
        with self.assertRaises(SchemaError):
            parse_plan(GOOD.replace("strong", "gpt-9"))


class RecordsTest(unittest.TestCase):
    def test_verdict_passes_only_when_nothing_failed(self):
        self.assertTrue(verdict([]).passed)
        self.assertFalse(verdict(["GET /health returns 200"]).passed)

    def test_decision_rejects_unknown_keys(self):
        self.assertEqual(decision("e").choice, "e")
        with self.assertRaises(SchemaError):
            decision("y")


if __name__ == "__main__":
    unittest.main()
