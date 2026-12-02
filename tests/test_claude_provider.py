"""Check the Claude adapter with a fake Anthropic client and no network access."""

import unittest
from types import SimpleNamespace

from vaurien_atlas.integrations.claude_provider import (DEFAULT_MODEL, FALLBACK_BETA, SETTINGS, ClaudeClient,
                                           ClaudeResponseError, request_settings)

SCHEMA = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}


class FakeStream:
    """Simulate `client.beta.messages.stream(...)` returning one final message."""
    def __init__(self, message):
        self.message = message

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get_final_message(self):
        return self.message


def message(stop_reason="end_turn", content=None, **extra):
    """Build a final message shaped like the SDK's, with optional overrides."""
    usage = SimpleNamespace(input_tokens=100, output_tokens=40, cache_read_input_tokens=0,
                            cache_creation_input_tokens=0)
    blocks = content if content is not None else [
        SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text='{"a":'),
        SimpleNamespace(type="text", text=" 1}")]
    return SimpleNamespace(stop_reason=stop_reason, content=blocks, usage=usage, model="claude-opus-5-5", **extra)


def fake_client(reply, requests):
    """Record request parameters and return the given message or raise an error."""
    def stream(**kwargs):
        requests.append(kwargs)
        if isinstance(reply, Exception):
            raise reply
        return FakeStream(reply)
    return SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(stream=stream)))


def call(client, model="claude-opus-5-5"):
    return ClaudeClient(client).responses.create(model=model, instructions="rules", input="paper",
        max_output_tokens=32_000, store=False, text={"format": {"type": "json_schema", "schema": SCHEMA}})


class ClaudeAdapterTests(unittest.TestCase):
    def test_request_shape_text_and_usage(self):
        requests = []
        result = call(fake_client(message(), requests))
        sent = requests[0]
        # Instructions go to the system prompt; paper text only as user content.
        self.assertEqual(sent["system"], "rules")
        self.assertEqual(sent["messages"], [{"role": "user", "content": "paper"}])
        self.assertEqual(sent["max_tokens"], 32_000)
        self.assertEqual(sent["thinking"], {"type": "adaptive"})
        self.assertEqual(sent["output_config"], {"effort": SETTINGS["effort"],
                                                 "format": {"type": "json_schema", "schema": SCHEMA}})
        self.assertEqual((sent["fallbacks"], sent["betas"]), ("default", [FALLBACK_BETA]))
        # Thinking blocks are skipped and text blocks are joined.
        self.assertEqual((result.status, result.output_text, result.model), ("completed", '{"a": 1}', "claude-opus-5-5"))
        self.assertEqual((result.usage.input_tokens, result.usage.output_tokens), (100, 40))

    def test_haiku_default_sends_no_fallback_parameters(self):
        # Haiku 5.5 has no server-side fallback; sending a fallback list would be rejected.
        self.assertEqual(DEFAULT_MODEL, "claude-haiku-5-5")
        requests = []
        call(fake_client(message(), requests), model=DEFAULT_MODEL)
        self.assertNotIn("fallbacks", requests[0])
        self.assertNotIn("betas", requests[0])
        self.assertNotIn("fallbacks", request_settings(DEFAULT_MODEL))

    def test_refusal_reports_only_the_category(self):
        details = SimpleNamespace(category="bio", explanation="private explanation")
        with self.assertRaisesRegex(ClaudeResponseError, r"category=bio") as error:
            call(fake_client(message("refusal", content=[], stop_details=details), []))
        self.assertNotIn("private explanation", str(error.exception))

    def test_truncated_or_unexpected_stop_is_an_error(self):
        for reason in ("max_tokens", "pause_turn"):
            with self.subTest(reason=reason), self.assertRaises(ClaudeResponseError):
                call(fake_client(message(reason), []))

    def test_network_error_while_streaming_is_controlled(self):
        # Seen live: httpx's ReadError escaped the SDK in the middle of a streamed answer.
        read_error = type("ReadError", (Exception,), {"__module__": "httpx2._exceptions"})("socket closed")
        with self.assertRaisesRegex(ClaudeResponseError, "connection interrupted"):
            call(fake_client(read_error, []))

    def test_missing_credentials_get_a_clear_message(self):
        sdk_error = TypeError("Could not resolve authentication method. Expected one of api_key ...")
        with self.assertRaisesRegex(ClaudeResponseError, "ANTHROPIC_API_KEY"):
            call(fake_client(sdk_error, []))
