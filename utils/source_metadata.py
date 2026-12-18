"""File revisions shared by Gas Usage and Heater Life caches."""

from pathlib import Path


def source_stamp(path: Path) -> tuple[str, int, int, int] | None:
    """A metadata read error prevents cache reuse for this file."""
    try:
        stat = path.stat()
        return (str(path.resolve()), stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    except OSError:
        return None
