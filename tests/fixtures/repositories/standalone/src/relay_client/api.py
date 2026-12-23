"""Connect to and send messages through a relay."""


class Client:
    def __init__(self, endpoint: str) -> None:
        self.endpoint = endpoint

    def _send(self, message: str, *, retries: int = 2) -> str:
        return f"{self.endpoint}:{message}:{retries}"

    def stream_messages(self, channel: str, *, limit: int = 100) -> tuple[str, int]:
        return channel, limit

    def _record_metrics(self, duration: float) -> float:
        return duration


def connect(endpoint: str, timeout: float = 5.0) -> Client:
    return Client(endpoint)
