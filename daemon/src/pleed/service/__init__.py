"""Background service of the daemon, per operating system."""

from __future__ import annotations

import sys

from pleed.service.base import ServiceError, ServiceManager, ServiceStatus

__all__ = ["ServiceError", "ServiceManager", "ServiceStatus", "get_manager"]


def get_manager() -> ServiceManager:
    """The service manager of this OS: launchd on macOS, Task Scheduler on Windows."""
    if sys.platform == "darwin":
        from pleed.service.macos import LaunchdManager

        return LaunchdManager()
    if sys.platform == "win32":
        from pleed.service.windows import TaskSchedulerManager

        return TaskSchedulerManager()
    raise NotImplementedError("the background service runs on macOS and Windows only")
