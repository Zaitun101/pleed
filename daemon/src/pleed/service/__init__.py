"""Background service of the daemon, per operating system."""

from __future__ import annotations

import sys

from pleed.service.base import ServiceError, ServiceManager, ServiceStatus

__all__ = ["ServiceError", "ServiceManager", "ServiceStatus", "get_manager"]


def get_manager() -> ServiceManager:
    """The service manager of this OS. Linux is planned."""
    if sys.platform == "darwin":
        from pleed.service.macos import LaunchdManager

        return LaunchdManager()
    if sys.platform == "win32":
        from pleed.service.windows import TaskSchedulerManager

        return TaskSchedulerManager()
    raise NotImplementedError("planned: Linux")
