import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from voiceguard import cli
from voiceguard.paths import data_dir

ROOT = Path(__file__).resolve().parents[1]

# Packaging checks need repository files (and git) that the runtime Docker image deliberately does not contain.
needs_repo_files = pytest.mark.skipif(
    not all((ROOT / f).exists() for f in ("requirements.txt", "requirements-dashboard.txt", "requirements.lock",
                                         "pyproject.toml", "Dockerfile", ".dockerignore")),
    reason="repository packaging files are not present (running inside the runtime image)")
needs_git_checkout = pytest.mark.skipif(shutil.which("git") is None or not (ROOT / ".git").exists(),
                                        reason="not a git checkout, or git is not installed")


def test_demo_passes_and_writes_report_and_database(tmp_path, capsys):
    assert cli.main(["demo", "--out", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "17 conversations evaluated" in out and out.count("PASS") == 2 and "FAIL" not in out
    rep = json.loads((tmp_path / "demo-report.json").read_text(encoding="utf-8"))
    assert rep["summary"]["total_conversations"] == 17 and rep["summary"]["flagged"] == 10
    assert rep["batch_counts"]["evaluated"] == 17 and all(rep["checks"].values())
    assert len(rep["results"]) == 17 and (tmp_path / "demo.db").exists()
    assert out.isascii()                                          # safe on any console encoding


def test_demo_can_be_repeated_and_always_starts_from_an_empty_database(tmp_path, capsys):
    assert cli.main(["demo", "--out", str(tmp_path)]) == 0
    assert cli.main(["demo", "--out", str(tmp_path)]) == 0
    rep = json.loads((tmp_path / "demo-report.json").read_text(encoding="utf-8"))
    assert rep["batch_counts"]["duplicate"] == 0 and rep["batch_counts"]["evaluated"] == 17


def test_demo_fails_loudly_when_results_disagree_with_expectations(tmp_path, monkeypatch, capsys):
    data = tmp_path / "data"
    shutil.copytree(ROOT / "data", data)
    expected = json.loads((data / "expected_outcomes.json").read_text(encoding="utf-8"))
    expected["clean-001"] = ["VG-002"]                            # claim a violation that is not there
    (data / "expected_outcomes.json").write_text(json.dumps(expected), encoding="utf-8")
    monkeypatch.setenv("VOICEGUARD_DATA_DIR", str(data))
    assert cli.main(["demo", "--out", str(tmp_path / "out")]) == 1
    assert "Check 1 - outcomes match data/expected_outcomes.json: FAIL" in capsys.readouterr().out


def test_evaluate_command_on_text_file_and_json_output(tmp_path, capsys):
    out = tmp_path / "res.json"
    assert cli.main(["evaluate", str(ROOT / "data" / "sample_transcript.txt"), "--out", str(out)]) == 0
    text = capsys.readouterr().out
    assert "2 conversations evaluated, 2 flagged" in text and "VG-002" in text
    assert "sam@example.com" not in text                          # evidence is masked
    assert len(json.loads(out.read_text(encoding="utf-8"))) == 2


@pytest.mark.parametrize("name,content", [("bad.json", "{not json"), ("x.csv", "a,b"), ("empty.jsonl", "")])
def test_evaluate_reports_unusable_files_without_traceback(tmp_path, capsys, name, content):
    p = tmp_path / name
    p.write_text(content, encoding="utf-8")
    assert cli.main(["evaluate", str(p)]) == 2
    err = capsys.readouterr().err
    assert err.startswith("error:") and "Traceback" not in err


def test_evaluate_missing_file(tmp_path, capsys):
    assert cli.main(["evaluate", str(tmp_path / "nope.jsonl")]) == 2
    assert "cannot read" in capsys.readouterr().err


def test_no_command_prints_help(capsys):
    assert cli.main([]) == 2
    assert "demo" in capsys.readouterr().out


def test_serve_and_dashboard_invocations(monkeypatch):
    import uvicorn
    seen = {}
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: seen.update(args=a, kwargs=k))
    assert cli.main(["serve", "--host", "0.0.0.0", "--port", "9000"]) == 0
    assert seen["args"] == ("voiceguard.api:create_app",)
    assert seen["kwargs"] == {"factory": True, "host": "0.0.0.0", "port": 9000}
    calls = []
    monkeypatch.setattr(cli.subprocess, "call", lambda cmd: calls.append(cmd) or 0)
    monkeypatch.setattr(cli.importlib.util, "find_spec", lambda name: object())   # pretend the extras are installed
    assert cli.main(["dashboard", "--port", "9501"]) == 0
    cmd = calls[0]
    assert cmd[1:4] == ["-m", "streamlit", "run"] and cmd[4].endswith("dashboard.py") and "9501" in cmd


def test_python_dash_m_voiceguard_demo_runs_in_a_fresh_process(tmp_path):
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}          # works whether or not the package is installed
    r = subprocess.run([sys.executable, "-m", "voiceguard", "demo", "--out", str(tmp_path)], cwd=ROOT,
                       capture_output=True, text=True, timeout=120, env=env)
    assert r.returncode == 0, r.stderr
    assert r.stdout.count("PASS") == 2


def test_data_dir_environment_override(monkeypatch, tmp_path):
    monkeypatch.setenv("VOICEGUARD_DATA_DIR", str(tmp_path))
    assert data_dir() == tmp_path
    monkeypatch.delenv("VOICEGUARD_DATA_DIR")
    assert (data_dir() / "sample_conversations.jsonl").exists()


# ---------- packaging consistency ----------
def _pins(text):
    return dict(m.groups() for m in re.finditer(r"^([A-Za-z0-9_.\-]+)==([0-9][^\s;#]*)", text, re.M))


@needs_repo_files
def test_pins_agree_across_requirements_pyproject_and_lock():
    core = _pins((ROOT / "requirements.txt").read_text(encoding="utf-8"))
    dash_text = (ROOT / "requirements-dashboard.txt").read_text(encoding="utf-8")
    dash = _pins(dash_text)
    lock = _pins((ROOT / "requirements.lock").read_text(encoding="utf-8"))
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    deps_block = re.search(r"^dependencies = \[(.*?)\]", pyproject, re.S | re.M).group(1)
    quoted = lambda block: _pins("\n".join(re.findall(r'"([^"]+==[^"]+)"', block)))
    declared = quoted(deps_block)
    extras = quoted(re.search(r"dashboard = \[(.*?)\]", pyproject).group(1))
    dev = quoted(re.search(r"dev = \[(.*?)\]", pyproject).group(1))
    assert "-r requirements.txt" in dash_text
    assert set(declared) | set(dev) == set(core)                    # pyproject deps + dev extra == requirements.txt
    assert set(extras) == set(dash)                                 # dashboard extra == requirements-dashboard.txt
    for name, version in {**core, **dash}.items():
        assert lock.get(name) == version, f"{name}: pinned {version} vs lock {lock.get(name)}"
    for src in (declared, extras, dev):
        for name, version in src.items():
            assert {**core, **dash}[name] == version
    assert len(lock) > len(core) + len(dash)                        # the lock also pins transitive packages


def test_dashboard_command_explains_missing_extras(monkeypatch, capsys):
    monkeypatch.setattr(cli.importlib.util, "find_spec", lambda name: None)
    assert cli.main(["dashboard"]) == 2
    assert "requirements-dashboard.txt" in capsys.readouterr().err


def test_core_modules_import_without_streamlit_or_pandas():
    code = ("import sys\n"
            "for m in ('streamlit', 'pandas'):\n"
            "    sys.modules[m] = None\n"                       # makes `import streamlit/pandas` raise ImportError
            "import voiceguard.cli, voiceguard.api, voiceguard.dashboard_core, voiceguard.service\n"
            "print('ok')")
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True,
                       env={**os.environ, "PYTHONPATH": str(ROOT / "src")})
    assert r.stdout.strip() == "ok", r.stderr


@needs_repo_files
def test_dockerfile_is_pinned_runs_unprivileged_and_defaults_to_the_demo():
    d = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "pip install -r requirements.lock" in d and "USER voiceguard" in d
    assert 'ENTRYPOINT ["python", "-m", "voiceguard"]' in d and 'CMD ["demo"]' in d
    assert not re.search(r"(?i)(api[_-]?key|secret|password|token)\s*=", d)
    ignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")
    assert ".venv" in ignore and ".git" in ignore


@needs_git_checkout
def test_no_secret_like_files_are_tracked():
    files = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True).stdout.split()
    bad = [f for f in files if re.search(r"(^|/)(\.env|.*secret.*|.*credential.*|.*\.pem|.*\.key)$", f, re.I)
           and not f.endswith(".md")]
    assert bad == []
