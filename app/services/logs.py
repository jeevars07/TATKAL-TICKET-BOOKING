"""Read-only access to the log files, for the /logs page."""
import re
from collections import deque
from datetime import datetime

from app import config
from app.errors import NotFoundError, ValidationError

# Only these names can be read. This blocks things like "..\\secret.txt".
LOG_NAME_RE = re.compile(r"^(app\.log(\.[1-9])?|bot_job_\d+\.log)$")
MAX_LINES = 1000


def list_log_files():
    """Newest file first."""
    folder = config.LOG_DIR
    if not folder.is_dir():
        return []
    files = []
    for path in folder.iterdir():
        if path.is_file() and LOG_NAME_RE.match(path.name):
            info = path.stat()
            files.append({
                "name": path.name,
                "size_bytes": info.st_size,
                "modified": datetime.fromtimestamp(info.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                "_mtime": info.st_mtime,
            })
    files.sort(key=lambda f: f["_mtime"], reverse=True)
    for f in files:
        del f["_mtime"]
    return files


def tail(name, lines=200):
    """The last `lines` lines of a log file, as a list of strings."""
    if not isinstance(name, str) or not LOG_NAME_RE.match(name):
        raise ValidationError("That is not a readable log file name.")
    lines = max(1, min(int(lines), MAX_LINES))

    path = config.LOG_DIR / name
    if not path.is_file():
        raise NotFoundError(f"Log file {name} was not found.")

    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        last = deque(handle, maxlen=lines)
    return [line.rstrip("\r\n") for line in last]