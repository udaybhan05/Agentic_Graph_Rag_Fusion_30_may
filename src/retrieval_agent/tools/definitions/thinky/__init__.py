"""Catalog-driven tool factory for Thinky Actions skills.

One ``BaseTool`` per ``SkillDescriptor``. The factory is fed by
``core.thinky_actions_catalog`` and is what ``tools/registry/loader.py``
calls during bootstrap to register every skill as a native LangChain
tool. Rebuilding a single tool when its descriptor changes is a
five-line operation on the registry, which the catalog's diff-listener
drives.
"""

from .factory import (
    build_skill_tool,
    register_thinky_actions_tools,
    sync_registry_with_catalog,
)

__all__ = [
    "build_skill_tool",
    "register_thinky_actions_tools",
    "sync_registry_with_catalog",
]
