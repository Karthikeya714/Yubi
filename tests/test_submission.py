"""Keeps README.md / SUBMISSION.md honest: structure, word limit, and figures that must equal the recorded benchmarks."""
import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("check_submission", ROOT / "scripts" / "check_submission.py")
chk = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(chk)


def test_submission_passes_the_checker_apart_from_unfilled_placeholders(capsys, monkeypatch):
    monkeypatch.setattr("sys.argv", ["check_submission.py", "--skip-test-count"])   # placeholders = warnings only
    assert chk.main() == 0, capsys.readouterr().out


def test_word_limit_and_section_structure():
    text = (ROOT / "SUBMISSION.md").read_text(encoding="utf-8")
    assert chk.word_count(text) <= 800
    headings = re.findall(r"(?m)^## (\d\. .+)$", text)
    assert headings == chk.SECTIONS


def test_recorded_benchmark_figures_appear_in_readme_and_submission():
    for doc in ("README.md", "SUBMISSION.md"):
        text = (ROOT / doc).read_text(encoding="utf-8")
        for name, phrase in chk.expected_phrases().items():
            assert phrase in text, (doc, name, phrase)


def test_benchmark_evidence_was_recorded_on_ac_power_from_a_clean_tree():
    for f in ("benchmark-results.json", "benchmark-100k.json", "benchmark-long-transcripts.json"):
        env = chk.bench(f)["environment"]
        assert env["power_at_start"]["ac_power"] is True and env["power_at_end"]["ac_power"] is True, f
        assert env["git"]["dirty"] is False, f
        assert chk.bench(f)["problems"] == []


def test_every_relative_markdown_link_resolves():
    broken = []
    files = [ROOT / "README.md", ROOT / "SUBMISSION.md", *sorted((ROOT / "docs").rglob("*.md"))]
    for md in files:
        for target in re.findall(r"\]\(([^)\s]+)\)", md.read_text(encoding="utf-8")):
            if re.match(r"(https?:|mailto:|#)", target):
                continue
            path = target.split("#")[0]
            if path and not (md.parent / path).exists():
                broken.append((md.relative_to(ROOT).as_posix(), target))
    assert broken == []
