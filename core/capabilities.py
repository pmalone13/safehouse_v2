"""The 'boxed/sandboxed' capability primitives every Safehouse node
declares for itself in node_config.json. A capability absent from a
node's config is NOT granted -- there is no default-allow, matching
the fails-closed convention the capability model has used in every
prior Safehouse-family instance.
"""
from core.config import NodeConfig

CAPABILITIES = {"store", "internet", "python_exec", "cron", "api_creds", "github_repo"}


def has_capability(config: NodeConfig, name: str) -> bool:
    if name not in CAPABILITIES:
        raise ValueError(f"unknown capability: {name!r} (known: {sorted(CAPABILITIES)})")
    return name in config.capabilities


def require_capability(config: NodeConfig, name: str) -> None:
    if not has_capability(config, name):
        raise PermissionError(f"capability {name!r} is not granted to node {config.node_name!r}")
