"""Log capture for tests that must run on Python 3.9, where
unittest's assertNoLogs (3.10+) does not exist."""
import contextlib
import logging


class _Collector(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record)


@contextlib.contextmanager
def captured_logs(logger_name, level):
    """Yield the list of records at or above `level` that `logger_name`
    emits inside the block, kept from propagating like assertLogs does."""
    logger = logging.getLogger(logger_name)
    collector = _Collector()
    collector.setLevel(level)
    saved = (logger.level, logger.propagate)
    logger.addHandler(collector)
    logger.setLevel(level)
    logger.propagate = False
    try:
        yield collector.records
    finally:
        logger.removeHandler(collector)
        logger.level, logger.propagate = saved
