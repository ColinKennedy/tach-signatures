"""Register relay worker handlers."""

from collections.abc import Callable


class PluginRegistry:
    def _register(self, handle: Callable[[bytes], None], *, topic: str) -> str:
        return topic or handle.__name__
