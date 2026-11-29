"""Station outputs under a run's artifacts/ dir are listed and previewed read-only."""
import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import routes, run_service  # noqa: E402

WF, RUN = "feature-delivery", "20261001-0900"


def _repo(tmp_path: Path) -> dict:
    repo = tmp_path / "content"
    (repo / "packs").mkdir(parents=True)
    (repo / "apm.yml").write_text("name: example\n")
    run_dir = repo / "outputs" / "runs" / WF / RUN
    (run_dir / "artifacts" / "design").mkdir(parents=True)
    (run_dir / "workflow-state.yml").write_text(f"workflow: {WF}\nstations:\n  - id: design\n    status: done\n")
    (run_dir / "artifacts" / "design" / "summary.md").write_text("# Design\nAll good.\n")
    (run_dir / "artifacts" / "plan.json").write_text(json.dumps({"steps": 3}))
    (run_dir / "artifacts" / "diagram.png").write_bytes(b"\x89PNG\r\n")
    return {"repo_root": str(repo)}


def test_run_detail_lists_text_outputs_and_reads_them(tmp_path, monkeypatch):
    cfg = _repo(tmp_path)
    assert [a["name"] for a in run_service.get_run(WF, RUN, cfg)["artifacts"]] == ["design/summary.md", "plan.json"]
    art = run_service.read_artifact(WF, RUN, "design/summary.md", cfg)
    assert art == {"name": "design/summary.md", "size": 19, "truncated": False, "text": "# Design\nAll good.\n"}
    assert all(run_service.read_artifact(WF, RUN, n, cfg) is None for n in ("diagram.png", "nope.md", ""))
    monkeypatch.setattr(run_service, "ARTIFACT_MAX_BYTES", 8)
    art = run_service.read_artifact(WF, RUN, "design/summary.md", cfg)
    assert art["truncated"] and art["text"] == "# Design" and art["size"] == 19


def test_artifact_route(tmp_path):
    ctx = SimpleNamespace(config=_repo(tmp_path))

    def call(**query):
        res = asyncio.run(routes.handle_run_artifact(SimpleNamespace(query=query), ctx))
        return (res["status"], res["body"]) if isinstance(res, dict) else (res.status, json.loads(res.text))

    status, body = call(workflow=WF, run=RUN, name="plan.json")
    assert status == 200 and json.loads(body["text"]) == {"steps": 3}
    assert call(workflow=WF, run=RUN)[0] == 400
    assert call(workflow=WF, run=RUN, name="diagram.png")[0] == 404
