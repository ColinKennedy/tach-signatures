"""Read committed trees and the working tree without checking out either revision."""

import os
import subprocess
from pathlib import Path


class CheckError(Exception):
    """Input or environment prevented a check."""


def _run_git(
    directory: Path, args: tuple[str, ...], data: bytes | None
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "-C", str(directory), *args], input=data, capture_output=True, check=False
    )


def _checked_output(result: subprocess.CompletedProcess[bytes]) -> bytes:
    if result.returncode:
        raise CheckError(result.stderr.decode(errors="replace").strip())

    return result.stdout


def _git(directory: Path, *args: str, data: bytes | None = None) -> bytes:
    return _checked_output(_run_git(directory, args, data))


class Snapshot:
    """The regular files of one commit or of the working tree."""

    def __init__(self, root: Path, ref: str, commit: str | None):
        """List the files at a commit, or in the working tree when there is none."""
        self.root = root
        self.ref = ref
        self.commit = commit
        self._cache: dict[str, bytes] = {}

        if commit is None:
            files = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
            self.files = {
                name: ""
                for entry in files.split(b"\0")
                if entry
                if (name := os.fsdecode(entry)) and self._working_file(name)
            }
        else:
            self.files = {}

            for entry in _git(root, "ls-tree", "-rz", commit).split(b"\0"):
                if entry:
                    metadata, raw_name = entry.split(b"\t", 1)
                    mode, kind, oid = metadata.split()

                    if kind == b"blob" and mode in {b"100644", b"100755"}:
                        self.files[os.fsdecode(raw_name)] = oid.decode("ascii")

    def _working_file(self, name: str) -> bool:
        file = self.root / name

        # Committed snapshots omit symlinks. Apply the same rule to the worktree,
        # including tracked directories replaced by a symlink.
        return (
            file.is_file()
            and file.resolve().is_relative_to(self.root)
            and not any(
                path.is_symlink()
                for path in (file, *file.parents)
                if path != self.root and path.is_relative_to(self.root)
            )
        )

    def load(self, names: list[str]) -> None:
        """Read the contents of several files into the cache."""
        pending = list({name: None for name in names if name not in self._cache})

        if not pending:
            return

        if self.commit is None:
            for name in pending:
                self._cache[name] = (self.root / name).read_bytes()

            return

        self._load_blobs(pending)

    def _load_blobs(self, pending: list[str]) -> None:
        for start in range(0, len(pending), 256):
            batch = pending[start : start + 256]
            request = "".join(self.files[name] + "\n" for name in batch)
            output = _git(self.root, "cat-file", "--batch", data=request.encode("ascii"))
            offset = 0

            for name in batch:
                header_end = output.find(b"\n", offset)
                fields = output[offset:header_end].split()

                if len(fields) != 3 or fields[1] != b"blob":
                    raise CheckError(f"{self.ref}:{name}: Git did not return a blob")

                begin = header_end + 1
                end = begin + int(fields[2])
                self._cache[name] = output[begin:end]
                offset = end + 1

    def read(self, name: str) -> bytes:
        """Return the contents of one file."""
        self.load([name])

        return self._cache[name]


def repository(directory: Path) -> Path:
    """Find the root of the repository that holds a directory."""
    result = _git(directory, "rev-parse", "--show-toplevel")

    return Path(os.fsdecode(result.rstrip(b"\r\n"))).resolve()


def snapshot(root: Path, ref: str) -> Snapshot:
    """Open the files at a Git ref, or ``WORKTREE``."""
    if ref == "WORKTREE":
        return Snapshot(root, ref, None)

    commit = _git(root, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")

    return Snapshot(root, ref, commit.strip().decode("ascii"))
