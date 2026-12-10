from app.deployer import _deployment_run_branch
from app.deployment_models import BackendInput, DeploymentInput, FrontendInput
from app.deployment_planner import build_deployment_plan


def test_project_deploy_records_configured_backend_branch_when_no_override():
    deployment_plan = build_deployment_plan(
        "tracerag",
        DeploymentInput(
            deployment_mode="systemd",
            frontend=FrontendInput(
                repo="https://github.com/acme/frontend.git",
                branch="feature/frontend-ui",
                domain="app.example.com",
            ),
            backend=BackendInput(
                repo="https://github.com/acme/backend.git",
                branch="feature/qdrant-vector-db",
                domain="api.example.com",
            ),
        ),
    )

    assert _deployment_run_branch(deployment_plan, None) == "feature/qdrant-vector-db"
    assert _deployment_run_branch(deployment_plan, "main") == "main"
