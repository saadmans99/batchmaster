"""Main memory. Importing this package registers the `memory` subsystem and its instructions."""
from . import allocators, paging, segmentation  # noqa: F401
from .subsystem import Memory, mem_of  # noqa: F401
