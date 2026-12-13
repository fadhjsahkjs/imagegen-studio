"""Identify the two credential types used by the single-user service."""

from hmac import compare_digest, digest
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

ActorKind = Literal["user", "agent"]
bearer = HTTPBearer(auto_error=False)
router = APIRouter()
COOKIE = "studio_session"


def session_value(token: str) -> str:
    return digest(token.encode(), b"imagegen-studio/browser-session", "sha256").hex()


def unauthorized() -> HTTPException:
    return HTTPException(401, "需要有效的工作台访问令牌", headers={"WWW-Authenticate": "Bearer"})


def require_actor(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> ActorKind:
    settings = request.app.state.settings
    if credentials is not None:
        supplied = credentials.credentials.encode("utf-8")
        if settings.user_token and compare_digest(supplied, settings.user_token.encode("utf-8")):
            return "user"
        if settings.agent_token and compare_digest(supplied, settings.agent_token.encode("utf-8")):
            return "agent"
    elif settings.user_token and compare_digest(
        request.cookies.get(COOKIE, "").encode(), session_value(settings.user_token).encode()
    ):
        return "user"
    raise unauthorized()


def require_user(actor: Annotated[ActorKind, Depends(require_actor)]) -> ActorKind:
    if actor != "user":
        raise HTTPException(403, "此操作需要用户令牌")
    return actor


class SessionInput(BaseModel):
    token: str


class Contributor(BaseModel):
    """A display credit only. Authenticated actor kind still controls permissions."""
    author: str | None = None
    agent_model: str | None = None

    def credit(self, actor: ActorKind) -> tuple[str, str | None]:
        if actor == "user":
            return "user", None
        name = " ".join((self.author or "").split())[:64]
        if name.casefold() in {"user", "用户"}:
            name = ""
        return name or "agent", " ".join((self.agent_model or "").split())[:100] or None


@router.post("/auth/session")
def login(data: SessionInput, request: Request, response: Response):
    token = request.app.state.settings.user_token
    if not token or not compare_digest(data.token.encode(), token.encode()):
        raise unauthorized()
    response.set_cookie(
        COOKIE, session_value(token), httponly=True, samesite="lax",
        secure=request.url.scheme == "https",
    )
    return {"ok": True, "actor_kind": "user"}


@router.delete("/auth/session")
def logout(request: Request, response: Response):
    response.delete_cookie(
        COOKIE, httponly=True, samesite="lax", secure=request.url.scheme == "https"
    )
    return {"ok": True}
