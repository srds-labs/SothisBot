from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_editor_keeps_maibot_socket_visible_and_temp_files_private():
    unit = (ROOT / "deploy" / "sothis-output-editor.service").read_text(encoding="utf-8")
    lines = set(unit.splitlines())
    assert "PrivateTmp=false" in lines
    assert "PrivateTmp=true" not in lines
    assert "RuntimeDirectory=sothis-output-editor" in lines
    assert "RuntimeDirectoryMode=0700" in lines
    assert "Environment=TMPDIR=%t/sothis-output-editor" in lines
    assert "UMask=0077" in lines
    assert "NoNewPrivileges=true" in lines


def test_workflow_deploys_main_push_over_ssh():
    workflow = (ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")

    assert "branches:" in workflow
    assert "      - main" in workflow
    assert "appleboy/ssh-action@v1.2.0" in workflow
    assert "SERVER_HOST" in workflow
    assert "SERVER_USER" in workflow
    assert "SERVER_SSH_KEY" in workflow
    assert "SERVER_PORT" in workflow
    assert "script_stop: true" in workflow
    assert 'bash "$HOME/sothis-bot/update.sh"' in workflow


def test_update_script_syncs_code_dependencies_and_bot_service():
    script = (ROOT / "update.sh").read_text(encoding="utf-8")

    assert script.startswith("#!/usr/bin/env bash")
    assert "set -Eeuo pipefail" in script
    assert 'export PATH="$HOME/.local/bin:$PATH"' in script
    assert "SOTHIS_BOT_DIR:-$HOME/sothis-bot" in script
    assert "git fetch origin main" in script
    assert "git merge --ff-only origin/main" in script
    assert "git reset --hard" not in script
    assert "git clean" not in script
    assert "uv sync --no-dev" in script
    assert "sudo systemctl restart sothis-bot.service" in script


def test_deployment_guide_documents_required_secrets():
    readme = (ROOT / "docs" / "sothis-runtime-migration.md").read_text(encoding="utf-8")

    for name in ("SERVER_HOST", "SERVER_USER", "SERVER_SSH_KEY", "SERVER_PORT"):
        assert name in readme
    assert "sothis-bot.service" in readme
    assert "update.sh" in readme
