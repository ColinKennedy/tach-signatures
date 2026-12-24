"""Connect to a relay and send messages."""


class Client:
    def _send(self, message: str) -> str:
        return message


def connect(endpoint: str, timeout: float = 5.0) -> Client:
    return Client()
