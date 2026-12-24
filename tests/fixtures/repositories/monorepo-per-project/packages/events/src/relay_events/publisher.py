"""Publish events to relay topics."""


def publish_event(topic: str, payload: bytes) -> int:
    return len(topic) + len(payload)
