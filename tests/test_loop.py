import json
import tempfile
import unittest
from pathlib import Path

from crew import Limits, check_work, read_files, run
from models import Budget, Ledger, afford, pick_tier

PLAN = json.dumps(
    {
        "tasks": [
            {
                "id": "t1",
                "role": "implement",
                "tier": "strong",
                "prompt": "Add GET /health that returns 200.",
                "acceptance": ["GET /health returns 200"],
                "files": ["app.py"],
            }
        ]
    }
)
CHECK = "GET /health returns 200"
WORK = "def health():\n    return 200\n"


def passing_check():
    return json.dumps({"checks": [{"name": CHECK, "ok": True, "quote": "return 200"}]})


def failing_check():
    return json.dumps({"checks": [{"name": CHECK, "ok": False, "quote": ""}]})


def debug_reply(fix="add the route and return 200"):
    return json.dumps(
        {
            "cause": "no route",
            "fix_request": fix,
            "security": ["health handler has no auth, point at it if this is public"],
        }
    )


class Fake:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, tier, prompt, *, ledger):
        if not self.replies:
            raise AssertionError(f"unexpected call: {tier} {prompt[:80]}")
        self.calls.append((tier, prompt))
        ledger.add(tier, 100)
        return self.replies.pop(0)


class Human:
    def __init__(self, choices):
        self.choices = list(choices)
        self.seen = []

    def __call__(self, packet, allowed):
        self.seen.append((packet, allowed))
        if not self.choices:
            raise AssertionError(f"unexpected gate: {allowed}")
        return self.choices.pop(0)


def drive(replies, choices, limits=None, workspace=None):
    fake = Fake(replies)
    human = Human(choices)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        outcome = run(
            "Add a health check",
            call=fake,
            ask_human=human,
            runs=root / "runs",
            run_id="t",
            workspace=workspace or root,
            limits=limits or Limits(),
        )
        spent = outcome.spent
        status = outcome.status
        reason = outcome.reason
    return fake, human, status, reason, spent


class LoopTest(unittest.TestCase):
    def test_pass_approves_without_a_debugger(self):
        fake, human, status, reason, _ = drive([PLAN, WORK, passing_check()], ["a"])
        self.assertEqual(status, "approved")
        self.assertEqual(reason, "human approved")
        self.assertEqual(len(fake.calls), 3)
        self.assertIn("Do this task", fake.calls[1][1])
        self.assertNotIn("Diagnose the failure", "\n".join(prompt for _, prompt in fake.calls))
        self.assertEqual(human.seen[0][1], "apq")

    def test_fail_goes_to_the_debugger_then_the_human(self):
        fake, human, status, _, _ = drive(
            [PLAN, "no route here", failing_check(), debug_reply()],
            ["q"],
        )
        self.assertEqual(status, "aborted")
        self.assertIn("Diagnose the failure", fake.calls[3][1])
        self.assertIn(CHECK, fake.calls[3][1])
        self.assertIn("no route here", fake.calls[3][1])
        self.assertIn("fix: add the route and return 200", human.seen[0][0])
        self.assertIn("security:", human.seen[0][0])
        self.assertEqual(human.seen[0][1], "aepq")

    def test_e_skips_the_planner(self):
        fake, human, status, _, _ = drive(
            [PLAN, "no route here", failing_check(), debug_reply(), "still no route", failing_check(), debug_reply()],
            ["e", "q"],
        )
        self.assertEqual(status, "aborted")
        self.assertIn("You split one request", fake.calls[0][1])
        self.assertIn("Do this task", fake.calls[4][1])
        self.assertIn("add the route and return 200", fake.calls[4][1])
        self.assertNotIn("You split one request", fake.calls[4][1])
        self.assertEqual(human.seen[1][1], "aq")

    def test_p_replans_with_the_fix_request(self):
        fake, human, status, _, _ = drive(
            [
                PLAN,
                "no route here",
                failing_check(),
                debug_reply("name the missing route"),
                PLAN,
                WORK,
                passing_check(),
            ],
            ["p", "a"],
        )
        self.assertEqual(status, "approved")
        self.assertIn("You split one request", fake.calls[4][1])
        self.assertIn("name the missing route", fake.calls[4][1])
        self.assertEqual(human.seen[0][1], "aepq")

    def test_same_failure_twice_closes_retry(self):
        _, human, _, _, _ = drive(
            [PLAN, "no route here", failing_check(), debug_reply(), "no route here", failing_check(), debug_reply()],
            ["e", "q"],
        )
        self.assertIn("same failure", human.seen[1][0])
        self.assertNotIn("e", human.seen[1][1])
        self.assertNotIn("p", human.seen[1][1])

    def test_zero_budget_calls_no_model(self):
        fake, human, status, reason, _ = drive([PLAN], [], limits=Limits(max_usd=0))
        self.assertEqual(fake.calls, [])
        self.assertEqual(human.seen, [])
        self.assertEqual(status, "stopped")
        self.assertEqual(reason, "budget")

    def test_cycle_cap_stops_a_replan(self):
        fake, _, status, reason, _ = drive(
            [PLAN, "no route here", failing_check(), debug_reply()],
            ["p"],
            limits=Limits(max_cycles=1),
        )
        self.assertEqual(status, "stopped")
        self.assertEqual(reason, "cycle cap")
        self.assertEqual(sum(1 for _, prompt in fake.calls if "You split one request" in prompt), 1)

    def test_quote_must_appear_in_the_work(self):
        fake = Fake(
            [json.dumps({"checks": [{"name": CHECK, "ok": True, "quote": "definitely here"}]})]
        )
        ledger = Ledger(1)
        from schemas import parse_plan

        task = parse_plan(PLAN).tasks[0]
        failed = check_work(task, "nothing of the sort", fake, ledger)
        self.assertEqual(failed, [CHECK])

    def test_empty_work_skips_the_verifier_model(self):
        fake = Fake([])
        from schemas import parse_plan

        task = parse_plan(PLAN).tasks[0]
        failed = check_work(task, "  ", fake, Ledger(1))
        self.assertEqual(failed, [CHECK])
        self.assertEqual(fake.calls, [])

    def test_too_many_tasks_stops_before_the_executor(self):
        tasks = []
        for i in range(3):
            tasks.append(
                {
                    "id": f"t{i}",
                    "role": "implement",
                    "tier": "strong",
                    "prompt": "do a thing",
                    "acceptance": ["it happened"],
                    "files": [],
                }
            )
        fake, _, status, reason, _ = drive(
            [json.dumps({"tasks": tasks}), json.dumps({"tasks": tasks})],
            [],
            limits=Limits(max_tasks=2),
        )
        self.assertEqual(status, "stopped")
        self.assertIn("over the cap", reason)
        self.assertEqual(len(fake.calls), 2)
        self.assertTrue(all("You split one request" in prompt for _, prompt in fake.calls))


class TierTest(unittest.TestCase):
    def test_suggestion_can_downgrade_and_cannot_upgrade(self):
        self.assertEqual(pick_tier("executor", "cheap"), "cheap")
        self.assertEqual(pick_tier("executor", "strong"), "strong")
        self.assertEqual(pick_tier("verifier", "strong"), "cheap")

    def test_tight_budget_downgrades_executor_to_cheap(self):
        ledger = Ledger(0.001)
        tier = afford("executor", "strong", "x" * 4000, ledger)
        self.assertEqual(tier, "cheap")
        with self.assertRaises(Budget):
            afford("executor", "strong", "x" * 4000, Ledger(0))


class FilesTest(unittest.TestCase):
    def test_refuses_escape_and_secret_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text("API_KEY=canary-do-not-leak")
            text = read_files(root, ["../secret.txt", ".env", ".aws/credentials"])
        self.assertIn("outside the workspace", text)
        self.assertIn("secret file", text)
        self.assertNotIn("canary-do-not-leak", text)


if __name__ == "__main__":
    unittest.main()
