"""What the current turn has done, read from its messages."""

from __future__ import annotations

from collections.abc import Sequence

from langchain_core.messages import AnyMessage, HumanMessage, ToolMessage

# What a tool result's artifact records: the list it searched, the specialist
# that answered, or the list a specialist asked to have searched first.
RESEARCHED = "researched"
ANSWERED = "specialist"
NEEDS_RESEARCH = "needs_research"
# The specialist each source list is researched for.
SPECIALISTS = {"news": "expert", "forecasters": "deep_forecaster"}


def get_current_turn(messages: Sequence[AnyMessage]) -> list[AnyMessage]:
    """Return the messages after the last question."""
    for index in range(len(messages) - 1, -1, -1):
        if isinstance(messages[index], HumanMessage):
            return list(messages[index + 1 :])
    return list(messages)


def find_noted(messages: Sequence[AnyMessage], key: str) -> set[str]:
    """Return what this turn's tool results recorded under `key`."""
    return {
        message.artifact[key]
        for message in get_current_turn(messages)
        if isinstance(message, ToolMessage)
        and isinstance(message.artifact, dict)
        and key in message.artifact
    }
