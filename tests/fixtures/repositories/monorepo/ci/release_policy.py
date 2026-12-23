"""Read release decisions from a local replica of the release service."""

import json
import sys
from pathlib import Path


def main() -> None:
    request = json.load(sys.stdin)
    registry = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    package = request["head_manifest"]
    revision = request["head"]["commit"]
    release = registry.get(package, {}).get(revision)
    if release is None:
        decision = {"status": "unknown", "message": "Release decision pending"}
    elif release["bump"] in ("major", request["suggested_bump"]):
        decision = {
            "status": "satisfied",
            "message": "Breaking release approved by the release service",
            "base_version": release["published_version"],
        }
    else:
        decision = {"status": "insufficient", "message": "Release service approved a smaller bump"}
    print(json.dumps(decision))


if __name__ == "__main__":
    main()
