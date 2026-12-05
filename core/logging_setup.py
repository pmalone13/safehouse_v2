"""Socket-based logging client -- every process gets its own named
logger via get_logger(), shipping records over TCP to logging_server.py
(the one process that writes to disk/db). Same convention proven in
bayhouse: if the log server isn't up, Python's own SocketHandler
silently drops records rather than erroring -- check the log server is
actually running first when "nothing is in the logs."

**Real bug fixed 2026-12-04**: get_logger() used to default to a
hardcoded 127.0.0.1:9020 regardless of node_config.json's own
log_server_host/log_server_port -- harmless with exactly one node per
machine (bayhouse's own convention, which this was ported from), but a
real cross-contamination bug the moment two nodes run on the SAME
machine: a test node's entire log stream silently landed in
bayhouse's own production logs.db on port 9020, confirmed live (11
leaked rows + 4 stray log files) the first time this was actually
exercised. get_logger() now resolves the target from this node's own
config by default, falling back to the old hardcoded default only if
no config exists yet at all (e.g. a bare unconfigured checkout)."""
import logging
import logging.handlers

_cached_target: tuple[str, int] | None = None


def _resolve_target() -> tuple[str, int]:
    global _cached_target
    if _cached_target is not None:
        return _cached_target
    try:
        from core.config import load_config
        config = load_config()
        _cached_target = (config.log_server_host, config.log_server_port)
    except FileNotFoundError:
        _cached_target = ("127.0.0.1", 9020)
    return _cached_target


def get_logger(name: str, host: str | None = None, port: int | None = None) -> logging.Logger:
    logger = logging.getLogger(name)
    if not logger.handlers:
        if host is None or port is None:
            resolved_host, resolved_port = _resolve_target()
            host = host or resolved_host
            port = port or resolved_port
        handler = logging.handlers.SocketHandler(host, port)
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
    return logger
