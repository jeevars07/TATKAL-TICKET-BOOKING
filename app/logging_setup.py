"""Logging to both the console and logs\\app.log (rotating, max ~1 MB x 3 files)."""
import logging
from logging.handlers import RotatingFileHandler

from app import config


def setup_logging(log_file=None, level=logging.INFO):
    logger = logging.getLogger("tatkal")
    if logger.handlers:  # already configured
        return logger

    log_path = log_file or config.LOG_FILE
    log_path.parent.mkdir(parents=True, exist_ok=True)

    formatter = logging.Formatter("%(asctime)s | %(levelname)-7s | %(name)s | %(message)s")

    file_handler = RotatingFileHandler(
        log_path, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)

    logger.setLevel(level)
    logger.addHandler(file_handler)
    logger.addHandler(console_handler)
    return logger