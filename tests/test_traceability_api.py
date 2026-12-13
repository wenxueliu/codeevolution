import subprocess

from fastapi.testclient import TestClient

from codeevolution.api import create_app


def _git(repo, *args):
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )


def _commit(repo, message):
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)


def _write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _repository(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "Trace Tester")
    _git(repo, "config", "user.email", "trace@example.test")

    _write(repo / "app" / "__init__.py", "")
    _write(repo / "app" / "core.py", "def parse(value):\n    return value\n")
    _write(
        repo / "tests" / "test_core.py",
        "from app.core import parse\n\n\ndef test_parse():\n    assert parse(1) == 1\n",
    )
    _commit(repo, "feat(app): add parser")

    _write(
        repo / "app" / "core.py",
        "def parse(value):\n    if value is None:\n        raise ValueError('empty')\n    return value\n",
    )
    _write(
        repo / "tests" / "test_core.py",
        "from app.core import parse\n\n\ndef test_parse():\n    assert parse(1) == 1\n\n\ndef test_rejects_none():\n    try:\n        parse(None)\n    except ValueError:\n        return\n    raise AssertionError('expected ValueError')\n",
    )
    _commit(repo, "fix(app): reject empty input")

    _write(repo / "app" / "report.py", "def render(value):\n    return str(value)\n")
    _write(
        repo / "tests" / "test_report.py",
        "from app.report import render\n\n\ndef test_render():\n    assert render(1) == '1'\n",
    )
    _commit(repo, "feat(app): add report output")

    _write(
        repo / "app" / "report.py",
        "def render(value):\n    if value is None:\n        return ''\n    return str(value)\n",
    )
    _write(
        repo / "tests" / "test_report.py",
        "from app.report import render\n\n\ndef test_render():\n    assert render(1) == '1'\n\n\ndef test_render_none():\n    assert render(None) == ''\n",
    )
    _commit(repo, "fix(app): handle missing report value")
    return repo


def test_build_and_query_traceability(tmp_path, monkeypatch):
    repository = _repository(tmp_path)
    monkeypatch.setenv("CODEEVOLUTION_DATA_DIR", str(tmp_path / "data"))
    client = TestClient(create_app({}))

    response = client.post("/api/traceability/build", json={"repo": str(repository)})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["built"] is True
    assert body["summary"]["commits"] == 4

    graph = client.get("/api/traceability", params={"repo": str(repository)}).json()
    assert graph["built"] is True
    assert len(graph["requirements"]) == 1
    assert len(graph["issues"]) == 1

    requirement = graph["requirements"][0]
    issue = graph["issues"][0]
    assert len(requirement["commit_ids"]) == 2
    assert len(issue["commit_ids"]) == 2
    assert issue["requirement_ids"] == [requirement["id"]]
    assert requirement["test_ids"]
    covered = {item["path"] for test in graph["tests"] for item in test["covered"]}
    assert "app/core.py" in covered
    assert "app/report.py" in covered

    commits = {item["short_sha"]: item for item in graph["commits"]}
    feat_commits = [item for item in graph["commits"] if item["change_type"] == "feature"]
    fix_commits = [item for item in graph["commits"] if item["change_type"] == "fix"]
    assert len(feat_commits) == 2 and len(fix_commits) == 2
    assert all(item["requirement_ids"] == [requirement["id"]] for item in feat_commits)
    assert all(item["issue_ids"] == [issue["id"]] for item in fix_commits)
    assert all(item["test_ids"] for item in commits.values())


def test_traceability_relations_are_many_to_many(tmp_path, monkeypatch):
    repository = _repository(tmp_path)
    monkeypatch.setenv("CODEEVOLUTION_DATA_DIR", str(tmp_path / "data"))
    client = TestClient(create_app({}))

    client.post("/api/traceability/build", json={"repo": str(repository)})
    graph = client.get(
        "/api/traceability",
        params={"repo": str(repository), "include_relations": "true"},
    ).json()
    predicates = {item["predicate"] for item in graph["relations"]}
    assert {"implements", "fixes", "affects", "touches", "covers", "changes_test"} <= predicates

    implements = [item for item in graph["relations"] if item["predicate"] == "implements"]
    assert len(implements) == 2
    assert len({item["dst_id"] for item in implements}) == 1


def test_traceability_rejects_non_git_path(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEEVOLUTION_DATA_DIR", str(tmp_path / "data"))
    client = TestClient(create_app({}))
    response = client.post("/api/traceability/build", json={"repo": str(tmp_path)})
    assert response.status_code == 400


def test_traceability_returns_unbuilt_state(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEEVOLUTION_DATA_DIR", str(tmp_path / "data"))
    client = TestClient(create_app({}))
    body = client.get("/api/traceability", params={"repo": str(tmp_path / "missing")}).json()
    assert body["built"] is False
    assert body["summary"]["commits"] == 0
