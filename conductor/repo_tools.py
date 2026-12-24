"""Read-only stdio tools for cloud-originated delegations. Never execute project code."""
from pathlib import Path
import os
import stat
import sys

SUFFIXES = {".py", ".toml", ".html", ".css", ".js", ".md", ".svg", ".cmd", ".ps1", ".txt"}
EXCLUDE = {"node_modules", "build", "dist", "__pycache__", "venv", "bridge.toml",
           "online.toml", "credentials", "secrets", "auth", "token", "password", "private"}


def safe(root, path):
    try:
        parts = path.relative_to(root).parts
        if not parts or any(part.startswith(".") or ":" in part or part.lower() in EXCLUDE
                            or part.endswith(".egg-info") for part in parts):
            return False
        current = root
        for part in parts:
            current /= part
            info = current.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                return False
        return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= 1024*1024
                and path.suffix.lower() in SUFFIXES and path.stem.lower() not in EXCLUDE
                and path.resolve(strict=True).is_relative_to(root))
    except (OSError, ValueError, RuntimeError):
        return False


def catalog(root):
    result = {}
    for directory, dirs, files in os.walk(root, followlinks=False):
        base = Path(directory)
        dirs[:] = [d for d in dirs if not d.startswith(".") and d.lower() not in EXCLUDE
                   and not d.endswith(".egg-info") and not (base/d).is_symlink()
                   and not getattr((base/d).lstat(), "st_file_attributes", 0) & 0x400]
        for name in files:
            path = base/name
            if safe(root, path):
                result[path.relative_to(root).as_posix()] = path
    return result


def read(root, files, name, start=1, count=100):
    path = files.get(name)
    if not path or not safe(root, path) or start < 1 or not 1 <= count <= 250:
        raise ValueError("Choose an exact listed file and a valid line range.")
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    return "\n".join(f"{i+1}: {line}" for i, line in enumerate(lines)
                     if start <= i+1 < start+count)[:24000]


def main():
    from fastmcp import FastMCP
    root = Path(sys.argv[1]).resolve(strict=True)
    files = catalog(root)
    server = FastMCP("repo")

    @server.tool(annotations={"readOnlyHint": True, "openWorldHint": False})
    def list_sources() -> list[str]:
        """List approved text files in the local repository, with exact relative names."""
        return sorted(files)

    @server.tool(annotations={"readOnlyHint": True, "openWorldHint": False})
    def read_source(path: str, start: int = 1, count: int = 100) -> str:
        """Read numbered UTF-8 lines from a listed file, up to 250 lines."""
        return read(root, files, path, start, count)

    @server.tool(annotations={"readOnlyHint": True, "openWorldHint": False})
    def find_source(text: str) -> list[str]:
        """Find a literal string, returning at most 60 file and line matches."""
        if not text.strip() or len(text) > 200:
            raise ValueError("Use a short nonempty literal.")
        matches = []
        for name, path in files.items():
            if not safe(root, path):
                continue
            for i, line in enumerate(path.read_text(encoding="utf-8-sig", errors="replace").splitlines()):
                if text in line:
                    matches.append(f"{name}:{i+1}: {line[:220]}")
                    if len(matches) >= 60:
                        return matches
        return matches

    server.run(transport="stdio", show_banner=False)


if __name__ == "__main__":
    main()
