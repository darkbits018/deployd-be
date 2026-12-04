from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Cookie, Depends, HTTPException, Response, status
from fastapi.responses import RedirectResponse
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from app.config import settings

router = APIRouter(prefix="/api/auth", tags=["auth"])
COOKIE_NAME = "deployd_session"
_serializer = URLSafeTimedSerializer(settings.session_secret, salt="deployd-auth")


def create_session_token(username: str) -> str:
    return _serializer.dumps({"username": username})


def verify_session_token(token: str | None) -> str | None:
    if not token:
        return None
    try:
        data = _serializer.loads(token, max_age=60 * 60 * 24 * 7)
        return data.get("username")
    except (BadSignature, SignatureExpired):
        return None


def get_current_user(deployd_session: str | None = Cookie(default=None)) -> str:
    username = verify_session_token(deployd_session)
    if not username:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    if username.lower() not in settings.allowed_users_set:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="User not allowlisted")
    return username


@router.get("/github/login")
def github_login():
    if not settings.github_client_id:
        # Local dev fallback when GitHub OAuth app is not configured yet
        user = next(iter(settings.allowed_users_set), "darkbits018")
        resp = RedirectResponse(url=f"{settings.frontend_url}/projects", status_code=302)
        resp.set_cookie(COOKIE_NAME, create_session_token(user), httponly=True, samesite="lax")
        return resp

    params = urlencode(
        {
            "client_id": settings.github_client_id,
            "redirect_uri": settings.github_redirect_uri,
            "scope": "read:user",
        }
    )
    return RedirectResponse(url=f"https://github.com/login/oauth/authorize?{params}", status_code=302)


@router.get("/github/callback")
async def github_callback(code: str):
    if not settings.github_client_id or not settings.github_client_secret:
        raise HTTPException(status_code=500, detail="GitHub OAuth not configured")

    async with httpx.AsyncClient(timeout=15) as client:
        token_res = await client.post(
            "https://github.com/login/oauth/access_token",
            headers={"Accept": "application/json"},
            data={
                "client_id": settings.github_client_id,
                "client_secret": settings.github_client_secret,
                "code": code,
                "redirect_uri": settings.github_redirect_uri,
            },
        )
        token_data = token_res.json()
        access_token = token_data.get("access_token")
        if not access_token:
            raise HTTPException(status_code=400, detail="GitHub OAuth token exchange failed")

        user_res = await client.get(
            "https://api.github.com/user",
            headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
        )
        gh_user = user_res.json()
        username = (gh_user.get("login") or "").lower()

    if username not in settings.allowed_users_set:
        raise HTTPException(status_code=403, detail=f"GitHub user '{username}' is not allowlisted")

    resp = RedirectResponse(url=f"{settings.frontend_url}/projects", status_code=302)
    resp.set_cookie(
        COOKIE_NAME,
        create_session_token(username),
        httponly=True,
        samesite="lax",
        secure=settings.app_env == "production",
    )
    return resp


@router.get("/me")
def me(username: str = Depends(get_current_user)):
    return {"username": username}


@router.post("/logout")
def logout(response: Response):
    response.delete_cookie(COOKIE_NAME)
    return {"ok": True}
