"""Filesystem-backed source provider."""

from pathlib import Path

from ..text_encoding import decode_text_bytes

# Directories that never hold first-party analyzable input.
_SKIP_DIRECTORIES = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".codegraph",
        ".codeevolution",
        "node_modules",
        "bower_components",
        "__pycache__",
        ".venv",
        "venv",
        ".idea",
        ".vscode",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
    }
)


class SourceFile:
    """Path-only stand-in matching ``SnapshotSourceInventory`` entries."""

    __slots__ = ("path",)

    def __init__(self, path: str):
        self.path = path

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"SourceFile({self.path!r})"


class FileSystemSourceProvider:
    def __init__(self, root: str | Path, max_files: int = 20000):
        self.root = Path(root).resolve()
        self.max_files = max_files
        self._listing: list[SourceFile] | None = None

    def _resolve(self, path: str) -> Path | None:
        candidate = (self.root / path).resolve()
        try:
            candidate.relative_to(self.root)
        except ValueError:
            return None
        return candidate

    def list_files(self, categories=None, globs=None) -> list[SourceFile]:
        """Enumerate analyzable files so config-aware extractors can read them.

        The CodeGraph ``files`` table only knows parsed languages, so a caller
        limited to it can never see ``pyproject.toml`` or ``.env``. Walk the
        checkout once (cached), skip dependency/print-cache directories and
        symlinks that leave the root, and apply the optional glob filter.
        """
        if self._listing is None:
            self._listing = self._walk()
        entries = self._listing
        patterns = tuple(globs or ())
        if patterns:
            import fnmatch

            entries = [
                entry
                for entry in entries
                if any(
                    fnmatch.fnmatchcase(entry.path, pattern)
                    or (pattern.startswith("**/") and fnmatch.fnmatchcase(entry.path, pattern[3:]))
                    for pattern in patterns
                )
            ]
        return list(entries)

    def _walk(self) -> list[SourceFile]:
        found: list[SourceFile] = []
        stack: list[Path] = [self.root]
        while stack:
            directory = stack.pop()
            try:
                children = sorted(directory.iterdir())
            except OSError:
                continue
            for child in children:
                if child.is_symlink():
                    continue
                if child.is_dir():
                    if child.name in _SKIP_DIRECTORIES:
                        continue
                    stack.append(child)
                    continue
                if not child.is_file():
                    continue
                try:
                    relative = child.relative_to(self.root).as_posix()
                except ValueError:
                    continue
                found.append(SourceFile(relative))
                if len(found) >= self.max_files:
                    return found
        found.sort(key=lambda entry: entry.path)
        return found

    def read_bytes(self, path: str) -> bytes | None:
        candidate = self._resolve(path)
        if candidate is None or not candidate.is_file():
            return None
        try:
            return candidate.read_bytes()
        except OSError:
            return None

    def read_text(self, path: str) -> str | None:
        """Strict UTF-8 read: an undecodable file is reported as unreadable.

        Tolerant decoding belongs to the config/inventory readers, which know
        the file is documented text; silently substituting ``\ufffd`` here
        would corrupt source snippets.
        """
        candidate = self._resolve(path)
        if candidate is None:
            return None
        try:
            return candidate.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return None

    def read_text_tolerant(self, path: str) -> str | None:
        raw = self.read_bytes(path)
        if raw is None:
            return None
        try:
            return decode_text_bytes(raw)[0]
        except (OSError, UnicodeError):
            return None

    def snippet(self, path: str, start: int, end: int) -> str | None:
        if start < 1 or end < start:
            return None
        source = self.read_text(path)
        if source is None:
            return None
        lines = source.splitlines()
        if start > len(lines):
            return None
        return "\n".join(lines[start - 1 : min(end, len(lines))])
