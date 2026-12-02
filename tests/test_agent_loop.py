"""Exercise the hand-written agent loop with scripted model turns and no network."""

import json
import unittest
from types import SimpleNamespace

from vaurien_atlas.agents.agent_loop import run_agent, summarize_arguments
from vaurien_atlas.agents.analyst.agent_tools import PaperTools
from vaurien_atlas.agents.analyst.analyst import SECTIONS
from vaurien_atlas.integrations.claude_provider import ClaudeResponseError

try:
    from scripted_model import ScriptedClient, tool_use, turn
except ImportError:  # when run as tests.test_agent_loop
    from tests.scripted_model import ScriptedClient, tool_use, turn

PAGES = ("Stochastic Weight Averaging improves generalization.",
         "We demonstrate that SWA leads to solutions that are wider.")


def analysis(page):
    data = {name: [] for name in SECTIONS}
    data.update(unknowns=[], extraction_limitations=[])
    data["findings"] = [{"text": "SWA finds wider solutions", "origin": "paper_claim",
                         "evidence": [{"page": page, "quote": "SWA leads to solutions"}]}]
    return data


def run(turns, tools=None, **limits):
    client = ScriptedClient(turns)
    tools = tools or PaperTools(PAGES)
    steps = []
    outcome = run_agent(client, model="claude-haiku-5-5", system="rules", user_content="PAPER",
                        tools=tools, on_step=steps.append, **limits)
    return outcome, client, tools, steps


class AgentLoopTests(unittest.TestCase):
    def test_wrong_page_is_corrected_then_submitted(self):
        thinking = SimpleNamespace(type="thinking", thinking="check the page", signature="sig")
        outcome, client, tools, steps = run([
            turn("tool_use", [thinking, tool_use("verify_quote", {"page": 1, "quote": "SWA leads to solutions"}, "t1")]),
            turn("tool_use", [tool_use("submit_analysis", analysis(2), "t2")], usage=(50, 300, 1000, 120)),
        ])
        self.assertEqual((outcome.status, outcome.turns), ("finished", 2))
        self.assertEqual(tools.accepted["findings"][0]["evidence"][0]["page"], 2)
        # Turn 2 resends the assistant turn verbatim (thinking included) and the tool result.
        second = client.requests[1]["messages"]
        self.assertIs(second[1]["content"][0], thinking)
        result = second[2]["content"][0]
        self.assertEqual((result["tool_use_id"], result["is_error"]), ("t1", False))
        self.assertEqual(json.loads(result["content"])["found_on_pages"], [2])
        self.assertEqual(steps[0].tool_calls[0].status, "wrong_page")
        self.assertEqual(steps[1].tool_calls[0].status, "accepted")
        self.assertEqual(outcome.tool_counts(), {"verify_quote": 1, "submit_analysis": 1})

    def test_request_caches_paper_and_uses_strict_tools(self):
        _, client, _, _ = run([turn("tool_use", [tool_use("submit_analysis", analysis(2), "t1")])])
        sent = client.requests[0]
        paper = sent["messages"][0]["content"][0]
        self.assertEqual((paper["text"], paper["cache_control"]), ("PAPER", {"type": "ephemeral"}))
        self.assertEqual(sent["cache_control"], {"type": "ephemeral"})
        self.assertTrue(all(tool["strict"] for tool in sent["tools"]))
        self.assertEqual(sent["thinking"], {"type": "adaptive"})
        # Haiku 5.5 has no server-side fallback, so no beta or fallback fields.
        self.assertNotIn("betas", sent)
        self.assertNotIn("fallbacks", sent)

    def test_usage_and_cost_include_cache_tokens(self):
        outcome, *_ = run([
            turn("tool_use", [tool_use("get_page", {"page": 1}, "t1")], usage=(100, 10, 0, 2000)),
            turn("tool_use", [tool_use("submit_analysis", analysis(2), "t2")], usage=(50, 20, 2000, 30)),
        ])
        self.assertEqual(outcome.usage, {"input_tokens": 150, "output_tokens": 30,
                                         "cache_read_input_tokens": 2000, "cache_creation_input_tokens": 2030})
        # (150 + 2000*0.1 + 2030*1.25) * 0.10 + 30 * 0.50, per million tokens
        self.assertAlmostEqual(outcome.cost_usd, (150 + 200 + 2537.5) * 0.10 / 1e6 + 30 * 0.50 / 1e6)

    def test_parallel_calls_return_in_one_message_and_unknown_tool_is_an_error(self):
        outcome, client, _, _ = run([
            turn("tool_use", [tool_use("get_page", {"page": 2}, "a"), tool_use("delete_everything", {}, "b")]),
            turn("tool_use", [tool_use("submit_analysis", analysis(2), "c")]),
        ])
        self.assertEqual(outcome.status, "finished")
        results = client.requests[1]["messages"][2]["content"]
        self.assertEqual([(r["tool_use_id"], r["is_error"]) for r in results], [("a", False), ("b", True)])

    def test_rejected_submission_returns_problems_to_the_model(self):
        outcome, client, tools, _ = run([
            turn("tool_use", [tool_use("submit_analysis", analysis(1), "t1")]),
            turn("tool_use", [tool_use("submit_analysis", analysis(2), "t2")]),
        ])
        self.assertEqual(outcome.status, "finished")
        rejection = client.requests[1]["messages"][2]["content"][0]
        self.assertTrue(rejection["is_error"])
        self.assertEqual(json.loads(rejection["content"])["problems"][0]["status"], "wrong_page")

    def test_end_turn_without_submission_gets_one_reminder(self):
        text = SimpleNamespace(type="text", text="Here is my analysis...")
        outcome, client, tools, _ = run([turn("end_turn", [text]), turn("end_turn", [text])])
        self.assertEqual(outcome.status, "no_submission")
        self.assertEqual(client.requests[1]["messages"][-1], {"role": "user", "content": tools.reminder})
        self.assertEqual(len(client.requests), 2)

    def test_turn_limit(self):
        turns = [turn("tool_use", [tool_use("get_page", {"page": 1}, f"t{i}")]) for i in range(3)]
        outcome, client, _, _ = run(turns, max_turns=3)
        self.assertEqual((outcome.status, outcome.turns), ("max_turns", 3))

    def test_budget_stops_before_an_expensive_next_turn(self):
        # Each turn costs about $0.06 at Haiku prices; the second would exceed $0.10.
        expensive = (100_000, 100_000, 0, 0)
        turns = [turn("tool_use", [tool_use("get_page", {"page": 1}, f"t{i}")], usage=expensive) for i in range(3)]
        outcome, client, _, _ = run(turns, max_cost_usd=0.10)
        self.assertEqual((outcome.status, len(client.requests)), ("budget_exceeded", 1))

    def test_truncated_or_refused_turns_run_no_tools(self):
        for reason, extra in (("max_tokens", {}),
                              ("refusal", {"stop_details": SimpleNamespace(category="bio", explanation="hidden")})):
            with self.subTest(reason=reason):
                outcome, _, tools, _ = run([turn(reason, [tool_use("submit_analysis", analysis(2), "t1")], **extra)])
                self.assertEqual(outcome.status, reason)
                self.assertIsNone(tools.accepted)
                self.assertNotIn("hidden", outcome.error or "")
        self.assertIn("category=bio", outcome.error)

    def test_api_errors_propagate_as_controlled_errors(self):
        class Failing(ScriptedClient):
            def _stream(self, **request):
                raise TypeError("Could not resolve authentication method")
        with self.assertRaisesRegex(ClaudeResponseError, "ANTHROPIC_API_KEY"):
            run_agent(Failing([]), model="claude-haiku-5-5", system="s", user_content="p", tools=PaperTools(PAGES))

    def test_trace_arguments_are_short(self):
        summary = summarize_arguments({"page": 3, "quote": "x" * 500, "findings": [1, 2]})
        self.assertEqual(summary["page"], 3)
        self.assertTrue(summary["quote"].endswith("...") and len(summary["quote"]) < 210)
        self.assertEqual(summary["findings"], "<list of 2>")

    def test_limits_must_be_positive(self):
        with self.assertRaises(ValueError):
            run([], max_turns=0)


class RealSdkRequestTests(unittest.TestCase):
    """Send the loop's first request through the real SDK to an in-memory transport."""

    def test_request_body_and_controlled_http_error(self):
        try:
            import anthropic
            import httpx2 as httpx
        except ImportError:
            self.skipTest("anthropic SDK with httpx2 not installed")
        captured = []

        def handler(request):
            captured.append((request.headers.get("anthropic-beta"), json.loads(request.content)))
            return httpx.Response(400, json={"type": "error", "error": {
                "type": "invalid_request_error", "message": "echo of PAPER text"}})

        client = anthropic.Anthropic(api_key="test", max_retries=0,
                                     http_client=httpx.Client(transport=httpx.MockTransport(handler)))
        with self.assertRaises(ClaudeResponseError) as error:
            run_agent(client, model="claude-haiku-5-5", system="rules", user_content="PAPER",
                      tools=PaperTools(PAGES))
        self.assertNotIn("PAPER", str(error.exception))
        beta, body = captured[0]
        self.assertIsNone(beta)
        self.assertEqual(body["cache_control"], {"type": "ephemeral"})
        self.assertEqual(body["messages"][0]["content"][0]["cache_control"], {"type": "ephemeral"})
        self.assertEqual([t["name"] for t in body["tools"]],
                         ["get_page", "search_text", "verify_quote", "submit_analysis"])
        self.assertTrue(body["stream"])
        self.assertEqual(body["output_config"], {"effort": "high"})


if __name__ == "__main__":
    unittest.main()
