from app.deployment_models import BackendInput, DeploymentInput, FrontendInput
from app.deployment_planner import build_deployment_plan, render_compose_file, render_proxy_preview, render_systemd_units


def deployment(mode: str) -> DeploymentInput:
    return DeploymentInput(
        deployment_mode=mode,
        frontend=FrontendInput(
            repo="https://github.com/acme/store-fe.git",
            branch="main",
            domain="shop.example.com",
            build_command="npm run build",
            output_dir="dist",
        ),
        backend=BackendInput(
            repo="https://github.com/acme/store-be.git",
            branch="main",
            domain="api.shop.example.com",
            port=8010,
            health_path="/api/health",
        ),
        environment={"DATABASE_URL": "postgresql://secret"},
    )


def test_compose_plan_has_frontend_backend_network_and_healthcheck():
    plan = build_deployment_plan("storefront", deployment("compose"))
    compose = render_compose_file(plan)

    assert plan.mode == "compose"
    assert "frontend:" in compose
    assert "backend:" in compose
    assert "networks:" in compose
    assert "api.shop.example.com" not in compose
    assert "postgresql://secret" not in compose
    assert "healthcheck:" in compose


def test_systemd_plan_generates_backend_unit_and_proxy_preview_without_secrets():
    plan = build_deployment_plan("storefront", deployment("systemd"))
    units = render_systemd_units(plan)
    proxy = render_proxy_preview(plan)

    assert plan.mode == "systemd"
    assert "storefront-backend.service" in units
    assert "WorkingDirectory=/opt/apps/storefront/backend" in units["storefront-backend.service"]
    assert proxy["targets"] == [
        {"domain": "shop.example.com", "target": "127.0.0.1:8080"},
        {"domain": "api.shop.example.com", "target": "127.0.0.1:8010"},
    ]
    assert "postgresql://secret" not in str(proxy)
