"""Корневой роутер, объединяющий все API-группы."""

from fastapi import APIRouter

from agentmesh.api.v1.agents import router as agents_router
from agentmesh.api.v1.audit import router as audit_router
from agentmesh.api.v1.context import router as context_router
from agentmesh.api.v1.permissions import router as permissions_router
from agentmesh.api.v1.tasks import router as tasks_router

api_router = APIRouter(prefix="/api/v1")

api_router.include_router(agents_router)
api_router.include_router(context_router)
api_router.include_router(tasks_router)
api_router.include_router(permissions_router)
api_router.include_router(audit_router)
