"""验证选测不漏文件、失败不被摘要隐藏；不启动业务服务。"""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

SPEC = importlib.util.spec_from_file_location(
    "test_runner", Path(__file__).resolve().parents[1] / "scripts/run_tests.py")
runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runner)


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    (tmp_path / "tests").mkdir()
    for name in ("test_live.py", "test_inactive.py"):
        (tmp_path / "tests" / name).touch()
    manifest = {"groups": {"qq": ["tests/test_live.py"]},
                "excluded": {"tests/test_inactive.py": "未投产"}}
    path = tmp_path / "tests/suites.json"
    path.write_text(json.dumps(manifest))
    monkeypatch.setattr(runner, "ROOT", tmp_path)
    monkeypatch.setattr(runner, "MANIFEST", path)
    return tmp_path, manifest


def test_production_excludes_inactive_and_deduplicates(workspace):
    _, manifest = workspace
    assert runner.select(manifest, ["production", "qq"],
                         ["tests/test_live.py::test_one"]) == ["tests/test_live.py"]
    with pytest.raises(ValueError, match="不属于生产"):
        runner.select(manifest, [], ["tests/test_inactive.py"])


def test_unclassified_new_test_requires_scope_decision(workspace):
    root, manifest = workspace
    (root / "tests/test_new.py").touch()
    with pytest.raises(ValueError, match="清单未同步"):
        runner.select(manifest, ["production"], [])


def test_unknown_group_is_not_success(workspace):
    with pytest.raises(ValueError, match="未知分组"):
        runner.select(workspace[1], ["typo"], [])


def test_refuses_dotenv_before_starting_pytest(workspace, monkeypatch):
    (workspace[0] / ".env.prod").touch()
    monkeypatch.setattr(runner.sys, "argv", ["runner", "--group", "qq"])
    with pytest.raises(SystemExit) as error:
        runner.main()
    assert error.value.code == 2


@pytest.mark.parametrize("code", [1, 2, 5])
def test_failures_collection_errors_and_empty_selection_fail(workspace, monkeypatch, capsys, code):
    monkeypatch.setattr(runner.sys, "argv", ["runner", "--group", "qq"])
    monkeypatch.setenv("SOTHIS_QQ_APP_SECRET", "synthetic-inherited-value")
    monkeypatch.setenv("PYTEST_ADDOPTS", "--lf")

    def run(command, **kwargs):
        assert "SOTHIS_QQ_APP_SECRET" not in kwargs["env"]
        assert "PYTEST_ADDOPTS" not in kwargs["env"]
        assert Path(kwargs["env"]["SOTHIS_ENV_FILE"]).read_text() == ""
        assert kwargs["env"]["HOME"] != str(Path.home())
        return SimpleNamespace(returncode=code, stdout="failure detail\n")

    monkeypatch.setattr(runner.subprocess, "run", run)
    assert runner.main() == 1
    assert "failure detail" in capsys.readouterr().out
    report = next((workspace[0] / ".cache/test-runs").glob("*/summary.json"))
    assert json.loads(report.read_text(encoding="utf-8"))["results"][0]["exit_code"] == code


@pytest.mark.parametrize("combine_code", [0, 1])
def test_coverage_collects_subprocesses_and_propagates_report_failure(workspace, monkeypatch, combine_code):
    monkeypatch.setattr(runner.sys, "argv", ["runner", "--group", "qq", "--coverage"])
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        assert kwargs['env']['COVERAGE_RCFILE'] == str(workspace[0] / '.coveragerc')
        assert Path(kwargs['env']['COVERAGE_FILE']).parent.is_dir()
        if 'combine' in command:
            assert '--keep' in command
            return SimpleNamespace(returncode=combine_code, stdout='combine result\n')
        if 'json' in command:
            Path(command[-1]).write_text(json.dumps({'totals': {'percent_covered': 50.0}}))
        return SimpleNamespace(returncode=0, stdout='1 passed in 0.01s\n')

    monkeypatch.setattr(runner.subprocess, 'run', run)
    assert runner.main() == combine_code
    assert commands[0][1:6] == ['-m', 'coverage', 'run', '-m', 'pytest']
    assert len(commands) == (3 if combine_code == 0 else 2)
