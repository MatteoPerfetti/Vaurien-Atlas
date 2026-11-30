"""A scripted stand-in for the Anthropic client, shared by the agent tests.

It returns pre-written assistant turns in order, shaped like the SDK's final
message, and snapshots every request. It tests the loop's mechanics, not the
quality of a real model.
"""

from types import SimpleNamespace

USAGE_FIELDS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")


def tool_use(name, tool_input, block_id):
    return SimpleNamespace(type="tool_use", id=block_id, name=name, input=tool_input)


def turn(stop_reason, blocks, usage=(1000, 200, 0, 0), **extra):
    """A scripted assistant message with usage (input, output, cache read, cache write)."""
    return SimpleNamespace(stop_reason=stop_reason, content=blocks, model="claude-haiku-5-5",
                           usage=SimpleNamespace(**dict(zip(USAGE_FIELDS, usage))), **extra)


class _Stream:
    def __init__(self, message):
        self.message = message

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get_final_message(self):
        return self.message


class ScriptedClient:
    """Mimic `client.beta.messages.stream(...)`; fails loudly if the script runs out."""

    def __init__(self, turns):
        self.turns = list(turns)
        self.requests = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self._stream))

    def _stream(self, **request):
        # The loop keeps appending to its messages list, so snapshot it now.
        self.requests.append({**request, "messages": list(request["messages"])})
        if not self.turns:
            raise AssertionError("the scripted model ran out of turns")
        return _Stream(self.turns.pop(0))
