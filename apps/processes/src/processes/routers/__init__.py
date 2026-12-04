"""Routers for the processes API."""

from processes.routers.internal import router as internal_router
from processes.routers.processes import router as processes_router
from processes.routers.pt_network import router as pt_network_router
from processes.routers.refresh import router as refresh_router
from processes.routers.workflows import router as workflows_router

__all__ = [
    "internal_router",
    "processes_router",
    "pt_network_router",
    "refresh_router",
    "workflows_router",
]
