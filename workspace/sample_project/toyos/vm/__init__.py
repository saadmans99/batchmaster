"""Virtual memory. Importing this package registers the `vm` subsystem, the replacement policies and the buddy allocator."""
from . import buddy, replacement  # noqa: F401
from .subsystem import VirtualMemory  # noqa: F401
