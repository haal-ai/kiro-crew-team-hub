"""Read-only workflow run-state reader.

Scans ``outputs/runs/<workflow>/<run>/`` for ``workflow-state.yml`` (falling back
to the legacy ``workflow-state.md``) and the co-located ``audit-trace.jsonl``, and
returns a display-ready summary.

STRICTLY READ-ONLY: this module only reads files. It never writes state, never
runs the engine, never imports it. Dispatching a *new* run is the engine's job —
the app shells that out via the CLI runner (see app/README.md), it is not done
here.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from .paths import runs_dir

# Station outputs a run writes next to its state file, previewable on the Runs page.
ARTIFACTS_DIR = "artifacts"
ARTIFACT_SUFFIXES = {".md", ".txt", ".log", ".json", ".jsonl", ".yml", ".yaml"}
ARTIFACT_MAX_BYTES = 256 * 1024


def list_runs(config: dict | None = None, limit: int = 100) -> list[dict[str, Any]]:
    """List workflow runs found under outputs/runs, newest first."""
    root = runs_dir(config)
    runs: list[dict[str, Any]] = []
    if not root.is_dir():
        return runs

    for state_file in root.glob("*/*/workflow-state.yml"):
        runs.append(_summarize(state_file))
    # Legacy .md runs that have no .yml sibling.
    for md in root.glob("*/*/workflow-state.md"):
        if not (md.parent / "workflow-state.yml").is_file():
            runs.append(_summarize(md))

    runs.sort(key=lambda r: r.get("run_id", ""), reverse=True)
    return runs[:limit]


def get_run(workflow: str, run_id: str, config: dict | None = None) -> dict[str, Any] | None:
    """Return the full detail (stations + audit trace) for one run."""
    run_dir = runs_dir(config) / workflow / run_id
    state_file = run_dir / "workflow-state.yml"
    if not state_file.is_file():
        state_file = run_dir / "workflow-state.md"
    if not state_file.is_file():
        return None
    detail = _summarize(state_file)
    detail["audit_trace"] = _read_trace(run_dir / "audit-trace.jsonl")
    detail["artifacts"] = _list_artifacts(run_dir / ARTIFACTS_DIR)
    return detail


def read_artifact(workflow: str, run_id: str, name: str, config: dict | None = None) -> dict[str, Any] | None:
    """Text of one station output under the run's ``artifacts/`` dir, at most
    ``ARTIFACT_MAX_BYTES`` of it. ``None`` when missing or not a text type."""
    if not name:
        return None
    path = runs_dir(config) / workflow / run_id / ARTIFACTS_DIR / name
    if path.suffix.lower() not in ARTIFACT_SUFFIXES or not path.is_file():
        return None
    size = path.stat().st_size
    with path.open("rb") as fh:
        raw = fh.read(ARTIFACT_MAX_BYTES)
    text = raw.decode("utf-8", errors="replace")
    return {"name": name, "size": size, "truncated": size > ARTIFACT_MAX_BYTES, "text": text}


def _list_artifacts(artifacts_dir: Path, limit: int = 200) -> list[dict[str, Any]]:
    if not artifacts_dir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for path in sorted(artifacts_dir.rglob("*")):
        if path.is_file() and path.suffix.lower() in ARTIFACT_SUFFIXES:
            out.append({"name": path.relative_to(artifacts_dir).as_posix(), "size": path.stat().st_size})
            if len(out) >= limit:
                break
    return out


def _summarize(state_file: Path) -> dict[str, Any]:
    run_dir = state_file.parent
    workflow_dir = run_dir.parent
    data = _load_state(state_file)
    stations = _stations(data)
    statuses = [s.get("status", "") for s in stations]
    return {
        "workflow": data.get("workflow") or workflow_dir.name,
        "feature": data.get("feature", ""),
        "run_id": run_dir.name,
        "trace_id": data.get("trace_id", ""),
        "path": str(state_file),
        "format": state_file.suffix.lstrip("."),
        "station_count": len(stations),
        "stations": stations,
        "counts": {
            "done": sum(1 for s in statuses if s in ("done", "complete", "completed")),
            "running": sum(1 for s in statuses if s == "running"),
            "pending": sum(1 for s in statuses if s in ("pending", "", "todo")),
            "blocked": sum(1 for s in statuses if s in ("blocked", "failed")),
        },
        "has_audit_trace": (run_dir / "audit-trace.jsonl").is_file(),
    }


def _load_state(state_file: Path) -> dict[str, Any]:
    text = state_file.read_text(encoding="utf-8", errors="replace")
    if state_file.suffix == ".yml":
        try:
            data = yaml.safe_load(text)
            if isinstance(data, dict):
                return data
        except yaml.YAMLError:
            pass
        return {}
    # Legacy markdown state file — best-effort parse of the header + station table.
    return _parse_md_state(text)


def _parse_md_state(text: str) -> dict[str, Any]:
    data: dict[str, Any] = {"stations": []}
    for line in text.splitlines():
        low = line.lower()
        if low.startswith("- workflow:") or low.startswith("workflow:"):
            data["workflow"] = line.split(":", 1)[1].strip()
        elif low.startswith("- feature:") or low.startswith("feature:"):
            data["feature"] = line.split(":", 1)[1].strip()
        elif low.startswith("- trace") or low.startswith("trace"):
            if ":" in line:
                data.setdefault("trace_id", line.split(":", 1)[1].strip())
        elif line.strip().startswith("|") and "|" in line[1:]:
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) >= 2 and cells[0].lower() not in ("station", "---", ""):
                if set(cells[0]) <= {"-", ":", " "}:
                    continue
                data["stations"].append({"id": cells[0], "status": cells[1] if len(cells) > 1 else ""})
    return data


def _stations(data: dict[str, Any]) -> list[dict[str, Any]]:
    raw = data.get("stations")
    stations: list[dict[str, Any]] = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                stations.append(
                    {
                        "id": str(item.get("id") or item.get("station") or item.get("name", "")),
                        "status": str(item.get("status", "")),
                        "gate": str(item.get("gate", "")),
                    }
                )
            else:
                stations.append({"id": str(item), "status": "", "gate": ""})
    elif isinstance(raw, dict):
        for sid, meta in raw.items():
            meta = meta if isinstance(meta, dict) else {}
            stations.append(
                {"id": str(sid), "status": str(meta.get("status", "")), "gate": str(meta.get("gate", ""))}
            )
    return stations


def _read_trace(trace_file: Path, limit: int = 500) -> list[dict[str, Any]]:
    if not trace_file.is_file():
        return []
    events: list[dict[str, Any]] = []
    for line in trace_file.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
        if len(events) >= limit:
            break
    return events
