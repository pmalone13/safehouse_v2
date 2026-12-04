"""Socket-based logging client -- every process gets its own named
logger via get_logger(), shipping records over TCP to logging_server.py
(the one process that writes to disk/db). Same convention proven in
bayhouse: if the log server isn't up, Python's own SocketHandler
silently drops records rather than erroring -- check the log server is
actually running first when "nothing is in the logs."
"""
import logging
import logging.handlers


def get_logger(name: str, host: str = "127.0.0.1", port: int = 9020) -> logging.Logger:
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.handlers.SocketHandler(host, port)
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
    return logger
