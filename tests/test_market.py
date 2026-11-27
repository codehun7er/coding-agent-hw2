import json
import os
import shutil
from pathlib import Path

import pytest

from codeagent.config import parse_config
from codeagent.market.catalog import MarketError, read_snapshot
from codeagent.market.updater import GateDecision, Market, UpdateOutcome, _version_key
from codeagent.policy import ConfigError
from codeagent.skills import discover

from .market_support import V2, Recorder, git, make_market, publish


def test_install_records_source_version_revision_and_hash(tmp_path: Path) -> None:
    config, _ = make_market(tmp_path)
    recorder = Recorder()
    market = Market(config, recorder)
    market.check_all()
    assert {item["name"] for item in market.search("")} == {"tracker-report", "release-notes"}
    record = market.install("tracker-report")
    assert (record.source, record.version, len(record.sha256)) == ("demo", "1.0.0", 64)
    assert len(record.revision) == 40
    found = discover([(config.installed_skills / "active", "market")])
    assert found.names() == ("tracker-report",)
    assert found.get("tracker-report").path.is_relative_to(config.installed_skills / "store")
    assert [item["name"] for item in market.search("")] == ["release-notes"]


def test_second_version_updates_installed_skill_and_announces_new_one(tmp_path: Path) -> None:
    config, repository = make_market(tmp_path)
    recorder = Recorder()
    market = Market(config, recorder)
    market.check_all()
    old = market.install("tracker-report")
    publish(repository, V2)
    result = market.check(config.markets[0])
    assert result["old_revision"] != result["new_revision"]
    assert result["new_skills"] == ["write-unit-tests"]
    assert result["updates"] == [{"name": "tracker-report", "from": "1.0.0", "to": "1.1.0", "outcome": "updated"}]
    updated = recorder.of("skill_updated")[0]
    assert (updated["old_version"], updated["new_version"]) == ("1.0.0", "1.1.0")
    assert updated["old_revision"] == old.revision != updated["new_revision"]
    assert market.library.get("tracker-report").version == "1.1.0"
    assert (config.installed_skills / old.path / "SKILL.md").is_file()

    recorder.events.clear()
    again = market.check(config.markets[0])
    assert again["new_skills"] == [] and again["updates"] == []
    assert recorder.kinds() == ["market_check"]


def test_disabled_auto_update_only_announces(tmp_path: Path) -> None:
    config, repository = make_market(tmp_path, auto_update=False)
    recorder = Recorder()
    market = Market(config, recorder)
    market.check_all()
    market.install("tracker-report")
    publish(repository, V2)
    market.check(config.markets[0])
    assert market.library.get("tracker-report").version == "1.0.0"
    assert any(n["kind"] == "update_available" for n in recorder.of("market_notice"))


def test_disabled_check_reads_nothing(tmp_path: Path) -> None:
    config, _ = make_market(tmp_path, check=False)
    recorder = Recorder()
    Market(config, recorder).check_all()
    assert recorder.events == []


def test_invalid_package_keeps_the_installed_copy(tmp_path: Path) -> None:
    config, repository = make_market(tmp_path)
    recorder = Recorder()
    market = Market(config, recorder)
    market.check_all()
    market.install("tracker-report")
    publish(repository, V2)
    (repository / "skills" / "tracker-report" / "SKILL.md").write_text("broken", encoding="utf-8")
    git("commit", "-qam", "break", cwd=repository)
    result = market.check(config.markets[0])
    assert result["updates"][0]["outcome"] == "invalid_package"
    assert market.library.get("tracker-report").version == "1.0.0"
    assert discover([(config.installed_skills / "active", "market")]).names() == ("tracker-report",)
    assert recorder.of("market_error")[0]["stage"] == "package"


def test_unreachable_market_keeps_skills_and_logs_the_error(tmp_path: Path) -> None:
    config, repository = make_market(tmp_path)
    recorder = Recorder()
    market = Market(config, recorder)
    market.check_all()
    market.install("tracker-report")
    shutil.rmtree(repository)
    result = market.check(config.markets[0])
    assert result["result"] == "error"
    assert market.library.get("tracker-report").version == "1.0.0"
    assert discover([(config.installed_skills / "active", "market")]).names() == ("tracker-report",)


def test_catalog_paths_cannot_leave_the_market(tmp_path: Path) -> None:
    root = tmp_path / "m"
    root.mkdir()
    (root / "marketplace.json").write_text(
        json.dumps({"skills": [{"name": "evil", "version": "1.0.0", "path": "../outside"}]}), encoding="utf-8"
    )
    with pytest.raises(MarketError, match="relative path inside"):
        read_snapshot("m", str(root), tmp_path / "cache")


def test_hash_mismatch_is_rejected(tmp_path: Path) -> None:
    config, repository = make_market(tmp_path)
    catalog = json.loads((repository / "marketplace.json").read_text())
    catalog["skills"][1]["sha256"] = "0" * 64
    (repository / "marketplace.json").write_text(json.dumps(catalog))
    git("commit", "-qam", "tamper", cwd=repository)
    market = Market(config, Recorder())
    with pytest.raises(MarketError, match="hash does not match"):
        market.install("tracker-report")
    assert market.library.get("tracker-report") is None


def test_gate_accepts_or_rejects_and_rollback_restores(tmp_path: Path) -> None:
    decisions = iter([GateDecision(False, "pass rate dropped"), GateDecision(True, "no regression")])
    config, repository = make_market(tmp_path, gate="eval")
    recorder = Recorder()
    market = Market(config, recorder, gate=lambda candidate: next(decisions))
    market.check_all()
    market.install("tracker-report")
    publish(repository, V2)
    rejected = market.check(config.markets[0])
    assert rejected["updates"][0]["outcome"] == "rejected"
    assert market.library.get("tracker-report").version == "1.0.0"
    assert market.check(config.markets[0])["updates"] == []

    lock = market.library.lock()
    lock.markets["demo"]["rejected"] = {}
    market.library.save(lock)
    accepted = market.check(config.markets[0])
    assert accepted["updates"][0]["outcome"] == "accepted"
    assert market.library.get("tracker-report").version == "1.1.0"
    restored = market.rollback("tracker-report")
    assert restored.version == "1.0.0"
    assert discover([(config.installed_skills / "active", "market")]).get("tracker-report").version == "1.0.0"
    assert [d["outcome"] for d in recorder.of("update_decided")] == ["rejected", "accepted"]
    with pytest.raises(MarketError, match="no earlier version"):
        market.rollback("tracker-report")


def test_install_refuses_a_skill_that_is_already_installed(tmp_path: Path) -> None:
    config, repository = make_market(tmp_path, gate="eval")
    calls = []
    market = Market(config, Recorder(), gate=lambda candidate: calls.append(candidate) or GateDecision(False, "no"))
    market.check_all()
    market.install("tracker-report")
    publish(repository, V2)
    with pytest.raises(MarketError, match="already installed"):
        market.install("tracker-report")
    assert market.library.get("tracker-report").version == "1.0.0" and calls == []


def test_rollback_holds_the_version_out_of_later_checks(tmp_path: Path) -> None:
    config, repository = make_market(tmp_path)
    market = Market(config, Recorder())
    market.check_all()
    market.install("tracker-report")
    publish(repository, V2)
    market.check(config.markets[0])
    market.rollback("tracker-report")
    again = market.check(config.markets[0])
    assert again["updates"] == []
    assert market.library.get("tracker-report").version == "1.0.0"


def test_symlinks_in_a_package_are_refused(tmp_path: Path) -> None:
    config, repository = make_market(tmp_path)
    secret = tmp_path / "secret.txt"
    secret.write_text("outside", encoding="utf-8")
    (repository / "skills" / "tracker-report" / "notes.md").symlink_to(secret)
    git("add", "-A", cwd=repository)
    git("commit", "-qm", "link", cwd=repository)
    market = Market(config, Recorder())
    with pytest.raises(MarketError, match="symlink"):
        market.install("tracker-report")


def test_gate_decision_is_dropped_when_the_baseline_changed(tmp_path: Path) -> None:
    config, repository = make_market(tmp_path, gate="eval")
    recorder = Recorder()
    holder: dict[str, Market] = {}

    def gate(candidate):
        library = holder["market"].library
        lock = library.lock()
        lock.skills["tracker-report"]["current"]["sha256"] = "f" * 64
        library.save(lock)
        return GateDecision(True, "fine")

    market = holder["market"] = Market(config, recorder, gate=gate)
    market.check_all()
    market.install("tracker-report")
    publish(repository, V2)
    result = market.check(config.markets[0])
    assert result["updates"][0]["outcome"] == "stale"
    assert "changed while the update was evaluated" in recorder.of("update_decided")[0]["reason"]
    assert "tracker-report" not in market.library.lock().markets["demo"]["rejected"]


def test_a_failing_gate_is_recorded_and_keeps_the_old_version(tmp_path: Path) -> None:
    config, repository = make_market(tmp_path, gate="eval")
    recorder = Recorder()

    def broken(candidate):
        raise RuntimeError("suite missing")

    market = Market(config, recorder, gate=broken)
    market.check_all()
    market.install("tracker-report")
    publish(repository, V2)
    result = market.check(config.markets[0])
    assert result["updates"][0]["outcome"] == "gate_error"
    assert market.library.get("tracker-report").version == "1.0.0"
    assert market.check(config.markets[0])["updates"][0]["outcome"] == "gate_error"


def test_eval_source_without_a_gate_cannot_be_built(tmp_path: Path) -> None:
    from codeagent.policy import ConfigError

    config, _ = make_market(tmp_path, gate="eval")
    with pytest.raises(ConfigError, match="no eval gate"):
        Market(config, Recorder())


def test_a_concurrent_first_install_is_refused_inside_the_lock(tmp_path: Path) -> None:
    config, repository = make_market(tmp_path)
    market = Market(config, Recorder())
    market.check_all()
    snapshot = read_snapshot("demo", str(repository), config.state / "cache")
    first = market.library.stage(snapshot, snapshot.get("tracker-report"))
    market.library.add(first)
    with pytest.raises(MarketError, match="already installed"):
        market.library.add(first)


def test_an_auto_update_checks_its_baseline(tmp_path: Path) -> None:
    config, repository = make_market(tmp_path)
    market = Market(config, Recorder())
    market.check_all()
    market.install("tracker-report")
    publish(repository, V2)
    original = market.library.activate

    def moved_meanwhile(record, *, expected, permitted):
        lock = market.library.lock()
        lock.skills["tracker-report"]["current"]["sha256"] = "e" * 64
        market.library.save(lock)
        return original(record, expected=expected, permitted=permitted)

    market.library.activate = moved_meanwhile
    assert market.check(config.markets[0])["updates"][0]["outcome"] == UpdateOutcome.STALE


def test_a_stopped_market_applies_nothing(tmp_path: Path) -> None:
    config, repository = make_market(tmp_path)
    market = Market(config, Recorder())
    market.check_all()
    market.install("tracker-report")
    publish(repository, V2)
    market.stop()
    market.check_all()
    assert market.library.get("tracker-report").version == "1.0.0"


def test_reconcile_repairs_a_link_left_behind_by_a_crash(tmp_path: Path) -> None:
    config, repository = make_market(tmp_path)
    market = Market(config, Recorder())
    market.check_all()
    market.install("tracker-report")
    publish(repository, V2)
    market.check(config.markets[0])
    link = config.installed_skills / "active" / "tracker-report"
    old = market.library.history("tracker-report")[0]
    link.unlink()
    link.symlink_to(old.folder(config.installed_skills).resolve())
    market.library.reconcile()
    assert discover([(config.installed_skills / "active", "market")]).get("tracker-report").version == "1.1.0"


def test_a_prerelease_comes_before_its_release() -> None:
    assert _version_key("1.1.0-rc1") < _version_key("1.1.0") < _version_key("1.1.1")
    assert _version_key("1.1.0+build7") == _version_key("1.1.0")


def test_the_catalog_must_be_a_regular_file(tmp_path: Path) -> None:
    root = tmp_path / "market"
    root.mkdir()
    os.mkfifo(root / "marketplace.json")
    with pytest.raises(MarketError, match="regular file"):
        read_snapshot("m", str(root), tmp_path / "cache")


def test_market_source_names_are_safe_folder_names(tmp_path: Path) -> None:
    data = {"market": {"sources": [{"name": "../escape", "location": "x"}]}}
    with pytest.raises(ConfigError, match="names a folder"):
        parse_config(data, tmp_path / "agent.toml")


def test_stop_waits_for_an_activation_in_progress_and_blocks_the_next(tmp_path: Path) -> None:
    import threading

    config, repository = make_market(tmp_path)
    market = Market(config, Recorder())
    market.check_all()
    market.install("tracker-report")
    publish(repository, V2)
    stopped = threading.Event()
    original = market.library.activate

    def stop_then_activate(record, *, expected, permitted):
        worker = threading.Thread(target=lambda: (market.stop(), stopped.set()))
        worker.start()
        worker.join(timeout=0.5)
        return original(record, expected=expected, permitted=permitted)

    market.library.activate = stop_then_activate
    result = market.check(config.markets[0])
    assert stopped.wait(2)
    assert result["updates"][0]["outcome"] == UpdateOutcome.CANCELLED
    assert market.library.get("tracker-report").version == "1.0.0"


def test_numeric_prerelease_identifiers_compare_as_numbers() -> None:
    assert _version_key("1.0.0-rc.2") < _version_key("1.0.0-rc.10") < _version_key("1.0.0")
    assert _version_key("1.0.0-alpha") < _version_key("1.0.0-beta")
