import importlib.util
import json
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("benchmark", Path(__file__).resolve().parents[1] / "scripts" / "benchmark.py")
bench = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bench)


def test_dataset_is_deterministic_and_seed_sensitive():
    a, b = bench.generate_dataset(200, 42), bench.generate_dataset(200, 42)
    assert a == b and bench.dataset_stats(a)["sha256"] == bench.dataset_stats(b)["sha256"]
    assert bench.dataset_stats(bench.generate_dataset(200, 43))["sha256"] != bench.dataset_stats(a)["sha256"]
    assert len({c["conversation_id"] for c in a}) == 200


def test_dataset_is_valid_and_exercises_the_rules():
    from voiceguard.rules import RuleEngine
    from voiceguard.validation import parse_conversation
    eng = RuleEngine()
    rules = set()
    for raw in bench.generate_dataset(300, 1):
        rules |= {f.rule_id for f in eng.find(parse_conversation(raw))}
    assert {"VG-001", "VG-002", "VG-003", "VG-004"} <= rules


def test_percentile_nearest_rank():
    ns = [i * 1_000_000 for i in range(1, 101)]          # 1..100 ms
    assert bench.pct(ns, 50) == 50 and bench.pct(ns, 95) == 95 and bench.pct(ns, 99) == 99 and bench.pct(ns, 100) == 100
    assert bench.pct([7_000_000], 99) == 7


def test_quick_benchmark_runs_end_to_end_and_layers_agree(tmp_path):
    out = tmp_path / "r.json"
    md = tmp_path / "r.md"
    assert bench.main(["--quick", "--json", str(out), "--report", str(md)]) == 0
    rep = json.loads(out.read_text(encoding="utf-8"))
    assert rep["problems"] == []
    layers = {r["layer"] for r in rep["results"]}
    assert {"engine", "validate+engine", "service+sqlite", "http single (POST /evaluate)",
            "http batch (100 per request)"} <= layers
    flagged = {(r["flagged"], r["findings"]) for r in rep["results"] if r["dataset_n"] == 200}
    assert len(flagged) == 1                               # every layer saw the same findings
    for r in rep["results"]:
        assert r["evaluated"] == r["dataset_n"] and r["throughput_per_s"] > 0
        if "p50_ms" in r:
            assert r["p50_ms"] <= r["p95_ms"] <= r["p99_ms"] <= r["max_ms"]
    text = md.read_text(encoding="utf-8")
    assert "not a measurement of production capacity" in text and rep["environment"]["python"] in text


def test_power_state_has_the_expected_shape():
    p = bench.power_state()
    assert set(p) == {"ac_power", "power_plan"} and p["ac_power"] in (True, False, None)


def test_layers_filter_runs_only_the_selected_layers(tmp_path):
    out = tmp_path / "r.json"
    assert bench.main(["--quick", "--skip-http", "--layers", "engine,service", "--json", str(out)]) == 0
    rep = json.loads(out.read_text(encoding="utf-8"))
    assert {r["layer"] for r in rep["results"]} == {"engine", "service+sqlite"}
    assert rep["config"]["layers"] == ["engine", "service"]
    assert rep["problems"] == []


def test_unknown_layer_is_rejected():
    with pytest.raises(SystemExit):
        bench.main(["--quick", "--layers", "engine,warp-drive"])


def test_report_warns_when_the_run_was_on_battery(tmp_path, monkeypatch):
    for ac, expect_warning in ((False, True), (True, False)):
        monkeypatch.setattr(bench, "power_state", lambda ac=ac: {"ac_power": ac, "power_plan": "Balanced"})
        md = tmp_path / f"r{ac}.md"
        assert bench.main(["--quick", "--skip-http", "--layers", "engine", "--report", str(md)]) == 0
        text = md.read_text(encoding="utf-8")
        assert ("on battery power" in text) is expect_warning
        assert ("BATTERY" in text) is expect_warning and "Power source / plan" in text
