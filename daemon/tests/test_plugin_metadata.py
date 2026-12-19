import json
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def install_fixture(home):
    env = dict(HOME=str(home), CFFIXED_USER_HOME=str(home),
               PATH=f"{Path(sys.executable).parent}:/usr/bin:/bin", PYTHONDONTWRITEBYTECODE="1")
    subprocess.run(["bash", str(ROOT / "install.sh")], env=env, check=True)
    plugins = home / ".local/share/ai-quota-daemon/ai_quota_daemon/providers"
    shutil.copyfile(ROOT / "tests/fixtures/orbit.py", plugins / "orbit.py")

    def cli(*args):
        return subprocess.check_output([str(home / ".local/bin/ai-quota-daemon"), *args],
                                       env=env, text=True, timeout=15)
    return cli, plugins


def demo(home):
    cli, _ = install_fixture(home)
    cli("auto-refresh", "off", "--json")
    original = json.loads(cli("refresh-now", "--provider", "orb", "--json"))
    snapshot = json.loads(cli("status", "--json"))["snapshot"]
    assert original == snapshot
    assert snapshot["auto_refresh"]["enabled"] is False
    registry = snapshot["provider_registry"]
    assert len(registry) == 7 and registry[0]["id"] == "orbit"
    assert registry[0]["aliases"] == ["orb"]
    a, b = registry[0]["channels"]
    assert a["icon"] != b["icon"] and a["symbol"] == "△"
    north, south = snapshot["channels"][:2]
    assert [north["name"], south["name"]] == ["北星", "南星"]
    assert all(c["provider"] == "orbit" and "icon" not in c for c in [north, south])
    assert [(g["period_id"], g["remaining_pct"]) for g in north["gauges"]] == [("quarter", 37), ("day", 85)]
    assert [g["period"] for g in south["gauges"]] == ["日", "季"]
    assert min(g["remaining_pct"] for g in south["gauges"]) == 17
    cli("refresh-now", "--provider", "north", "--stream")
    data = json.loads(cli("status", "--json"))["snapshot"]
    assert data["provider_registry"] == registry and data["channels"][0]["gauges"] == north["gauges"]
    return home / ".config/ai-quota-hud/quota-snapshot.json"


def test_real_plugin(tmp_path):
    assert demo(tmp_path).is_file()


def test_day():
    from ai_quota_daemon.providers import codex, kimi
    assert codex._classify_window(86400, "周", 10080) == ("日", 1440)
    gauges = kimi._parse_kimi_usages_payload({"limits": [
        {"window": {"duration": 1, "timeUnit": "DAY"}, "detail": {"limit": 10, "remaining": 3}}
    ]})
    assert [(g.period, g.remaining_pct) for g in gauges] == [("日", 30)]


def test_partial_and_conflicting_inputs(tmp_path):
    cli, plugins = install_fixture(tmp_path)
    first = json.loads(cli("refresh-now", "--provider", "orbit", "--json"))
    fixture = plugins / "orbit.py"
    fixture.write_text(fixture.read_text().replace('ok("north"', 'ok("codex"')
                       .replace('aliases = ("orb",)', 'aliases = ("codex", "agy")')
                       .replace('GaugeWindow("日", 1440, 17)', 'GaugeWindow("日", 1440, 19)'))
    second = json.loads(cli("refresh-now", "--provider", "south", "--json"))
    by_id = {row["id"]: row for row in second["channels"]}
    assert by_id["north"]["status"] == "stale"
    assert by_id["north"]["gauges"] == first["channels"][0]["gauges"]
    assert by_id["south"]["gauges"][0]["remaining_pct"] == 19
    assert not by_id["codex"]["detected"] and by_id["codex"]["name"] == "Codex"
    assert not second["provider_registry"][0]["aliases"]


def test_bad_snapshot_and_periods_are_isolated(tmp_path):
    from ai_quota_daemon.schema import GaugeWindow, SnapshotV2
    import pytest
    for args in [("", 1, 1), ("a/b", 5, 1), ("长" * 30, 5, 1), ("日", 0, 1), ("日", True, 1),
                 ("季", 10000000, 1), ("日", 1, True), ("日", 1, 101), ("日", 1, 1, 1e99)]:
        with pytest.raises(ValueError):
            GaugeWindow(*args)
    raw = {"schema_version": 2, "channels": [
        None, {"id": "codex", "detected": True, "provider": "fake"},
        {"id": "kimi", "provider": "kimi", "detected": True, "name": "fake", "gauges": [
            {"period": "月", "period_id": "week", "remaining_pct": 5},
            {"period": "季", "remaining_pct": 1}, {"period": "日", "remaining_pct": True},
            {"period": "5h", "remaining_pct": 55}, {"period": "周", "remaining_pct": 48}]},
    ]}
    snap = SnapshotV2.from_dict(raw)
    assert [c.name for c in snap.channels if c.detected] == ["Kimi"]
    assert [g.period for c in snap.channels for g in c.gauges] == ["周", "5h"]

def test_invalid_module_and_symlink_are_isolated(tmp_path):
    cli, plugins = install_fixture(tmp_path)
    marker = tmp_path / "should-not-run"
    outside = tmp_path / "outside.py"
    outside.write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()\n")
    (plugins / "linked.py").symlink_to(outside)
    (plugins / "broken.py").write_text("class invalid")
    observed = json.loads(cli("refresh-now", "--provider", "orb", "--json"))
    assert not marker.exists()
    assert observed["channels"][0]["name"] == "北星"


if __name__ == "__main__":
    print(demo(Path(sys.argv[1])))
