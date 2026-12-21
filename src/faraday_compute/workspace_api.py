"""Company directory and independent operator applications on a single installation."""

import asyncio
import re
from contextlib import AsyncExitStack
from dataclasses import replace

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

from .db import workspace_schema
from .workspaces import AccessChange, Invitation, NewWorkspace


def workspace_router(directory):
    router = APIRouter(prefix="/v1/workspaces", tags=["Workspaces"])

    def actor(request):
        return request.state.principal["email"]

    @router.get("")
    def list_workspaces(request: Request):
        return directory.listing(actor(request))

    @router.post("", status_code=201)
    def create_workspace(request: Request, body: NewWorkspace):
        return directory.create(actor(request), body.name)

    @router.get("/{space}/members")
    def list_members(request: Request, space: str):
        return directory.members(space, actor(request))

    @router.post("/{space}/invitations", status_code=201)
    def invite(request: Request, space: str, body: Invitation):
        return directory.invite(space, actor(request), body)

    @router.post("/{space}/invitations/{identifier}/accept")
    def accept(request: Request, space: str, identifier: str):
        return directory.accept(space, actor(request), identifier)

    @router.patch("/{space}/members/{identifier}")
    def change_role(request: Request, space: str, identifier: str, body: AccessChange):
        return directory.change(space, actor(request), identifier, body.role)

    @router.delete("/{space}/members/{identifier}")
    def remove_member(request: Request, space: str, identifier: str):
        return directory.change(space, actor(request), identifier, None)

    return router


class WorkspaceApps:
    """Mount /w/{id}/v1/... with no shared active-workspace pointer or default fallback."""

    def __init__(self, directory, factory, draining, *, placement=None):
        self.placement = placement
        self.directory = directory
        self.factory = factory
        self.draining = draining
        self.apps = {}
        self.lock = asyncio.Lock()
        self.stack = None

    async def __aenter__(self):
        self.stack = AsyncExitStack()
        try:
            # Restart retention and mark interrupted comparisons even before the first visit.
            spaces = await run_in_threadpool(self.directory.ids)
            if self.placement and self.placement[1].tenant not in spaces:
                raise RuntimeError("Customer compute points to an unknown workspace")
            for space in spaces:
                await self.open(space)
        except BaseException:
            await self.__aexit__(None, None, None)
            raise
        return self

    async def __aexit__(self, *args):
        await self.stack.aclose()
        self.apps.clear()
        self.stack = None

    async def open(self, space):
        if space in self.apps:
            return self.apps[space]
        async with self.lock:
            if space in self.apps:
                return self.apps[space]
            if space not in await run_in_threadpool(self.directory.ids):
                return None
            root = self.directory.settings
            directory = root.data_dir / "workspaces" / space
            if directory.parent.is_symlink() or directory.is_symlink():
                raise RuntimeError("Workspace storage must use a dedicated directory")
            settings = replace(
                root,
                data_dir=directory,
                database_schema=workspace_schema(space),
                tenant=space,
                context="",
                managed_profile=None,
                apply_enabled=False,
                network_policy_verified=False,
            )
            options = {}
            if self.placement and self.placement[1].tenant == space:
                options["_placement"] = self.placement
            child = await run_in_threadpool(
                self.factory,
                settings,
                _directory=self.directory,
                _draining=self.draining,
                **options,
            )
            if self.stack is not None:
                await self.stack.enter_async_context(child.router.lifespan_context(child))
            self.apps[space] = child
            return child

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await send({"type": "websocket.close"})
        match = re.fullmatch(r"/w/(ws-[0-9a-f]{16})(/v1/.*)", scope["path"])
        app = await self.open(match[1]) if match else None
        if app is None:
            return await JSONResponse(
                {"detail": "Workspace not found"},
                status_code=404,
                headers={"Cache-Control": "no-store"},
            )(scope, receive, send)
        # Auth, body limits and credential scopes must see precisely the canonical API path.
        nested = dict(
            scope,
            path=match[2],
            raw_path=match[2].encode(),
            root_path="",
            app_root_path="",
            path_params={},
        )
        await app(nested, receive, send)
