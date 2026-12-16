"""Mass storage. Importing this package registers the `disk` subsystem, `diskio`, and the scheduling policies."""
from . import policies, raid  # noqa: F401
from .subsystem import Disk  # noqa: F401
