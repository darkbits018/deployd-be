from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_env: str = "development"
    frontend_url: str = "http://localhost:5173"
    session_secret: str = "dev-session-secret-change-in-prod"
    webhook_secret: str = "dev-webhook-secret-change-in-prod"
    database_path: str = "deployd.db"

    github_client_id: str = ""
    github_client_secret: str = ""
    github_redirect_uri: str = "http://127.0.0.1:8000/api/auth/github/callback"
    allowed_github_users: str = "darkbits018"
    compose_proxy_network: str = "npm_proxy"
    deploy_root: str = "/opt/apps"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @property
    def allowed_users_set(self) -> set[str]:
        return {u.strip().lower() for u in self.allowed_github_users.split(",") if u.strip()}


settings = Settings()
