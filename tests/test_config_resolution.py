"""Fresh installs have no publisher-specific repo; users choose their own."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from backend import paths, routes


def test_fresh_install_has_no_personal_repo():
    cfg = routes._config(SimpleNamespace(config={}))
    assert not cfg.get("repo_root")
    assert not routes._config(SimpleNamespace(config=None)).get("repo_root")


def test_nested_user_config_is_preserved(tmp_path):
    repo = tmp_path / "colleague project"
    repo.mkdir()
    (repo / "apm.yml").write_text("name: example\n")
    (repo / "packs").mkdir()
    cfg = routes._config(SimpleNamespace(config={"config": {"repo_root": str(repo)}}))
    assert paths.resolve_repo_root(cfg) == repo.resolve()


def test_environment_can_select_the_users_content_repo(tmp_path, monkeypatch):
    repo = tmp_path / "team-content"
    repo.mkdir()
    (repo / "apm.yml").write_text("name: example\n")
    (repo / "packs").mkdir()
    monkeypatch.setenv("BACKBONE_REPO_ROOT", str(repo))
    assert paths.resolve_repo_root(routes._config(SimpleNamespace(config={}))) == repo.resolve()
