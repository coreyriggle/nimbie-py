# Compatibility shim: the driver now lives in the `nimbie` package.
from nimbie.driver import *  # noqa: F401,F403
from nimbie.driver import Nimbie  # noqa: F401
