"""ManuSift Layer 3 thin MCP protocol shell (zero heavy imports).

Lazy PEP 562 exports keep ``import manusift_mcp`` under the <250ms cold-boot
budget and avoid eagerly importing optional HTTP transport dependencies
(such as ``uvicorn``) until ``create_mcp_server`` is invoked.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

__version__ = "0.4.0"

if TYPE_CHECKING:
    from .context import ManuSiftContext
    from .server import create_mcp_server

__all__ = [
    "ManuSiftContext",
    "__version__",
    "create_mcp_server",
]


def __getattr__(name: str) -> Any:
    if name == "ManuSiftContext":
        from .context import ManuSiftContext

        return ManuSiftContext
    if name == "create_mcp_server":
        from .server import create_mcp_server

        return create_mcp_server
    raise AttributeError(f"module 'manusift_mcp' has no attribute {name!r}")
