"""check.py 상태 기계·판정 시험 (python3 -m pytest test_check.py 또는 python3 test_check.py)."""
import check as C

OFF = {"status": 404, "ngrok_code": "ERR_NGROK_3200", "body": "", "error": ""}
APP404 = {"status": 404, "ngrok_code": "", "body": "", "error": ""}
POLICY403 = {"status": 403, "ngrok_code": "ERR_NGROK_3205", "body": "", "error": ""}
TIMEOUT = {"status": 0, "ngrok_code": "", "body": "", "error": "TimeoutError"}
UP = {"status": 200, "ngrok_code": "", "error": "",
      "body": '{"ok": true, "jobs": {"ok": true, "age_sec": 30}, "boot_at": "2026-12-12T15:25:00+09:00"}'}
STALE = {"status": 200, "ngrok_code": "", "error": "",
         "body": '{"ok": false, "jobs": {"ok": false, "age_sec": 1200}, "boot_at": "2026-12-12T15:25:00+09:00"}'}
UPSTREAM = {"status": 502, "ngrok_code": "ERR_NGROK_8012", "body": "", "error": ""}
LOGIN = {"status": 302, "ngrok_code": "", "body": "", "error": ""}


def fake_get(target_res, peer_res):
    seq = list(target_res) if isinstance(target_res, list) else [target_res, target_res]

    def get(url, probe):
        if probe:
            return seq.pop(0) if len(seq) > 1 else seq[0]
        return peer_res[url]
    return get


def run(target_res, peers=None):
    peers = peers or {}
    return C.check_once("T", list(peers), get=fake_get(target_res, peers), sleep=lambda s: None)[0]


def test_classify():
    assert run(UP) == "up"
    assert run(STALE) == "jobs_stalled"
    assert run(UPSTREAM) == "dashboard_down"
    assert run(LOGIN) == "probe_blocked"
    assert run([OFF, UP]) == "up"                         # 순간 끊김은 재시도로 거른다
    assert run(OFF, {"p1": APP404, "p2": OFF}) == "tunnel_down"
    assert run(OFF, {"p1": POLICY403}) == "tunnel_down"   # 정책 거절(3205)도 «살아 있음»
    assert run(OFF, {"p1": OFF, "p2": OFF}) == "mac_down"
    assert run(OFF, {}) == "mac_down"
    assert run(TIMEOUT, {"p1": TIMEOUT}) == "network_unknown"
    assert run(TIMEOUT, {"p1": OFF, "p2": TIMEOUT}) == "mac_down"


def test_alert_after_two_then_hourly_then_recover():
    s, t = {}, 1_000_000.0
    s, m = C.step(s, "up", {"boot_at": "2026-12-12T15:25:00+09:00"}, t, 2, 3600)
    assert m == []
    s, m = C.step(s, "mac_down", {}, t + 300, 2, 3600)
    assert m == [] and s["fails"] == 1                    # 1회 실패는 조용히
    s, m = C.step(s, "mac_down", {}, t + 600, 2, 3600)
    assert len(m) == 1 and m[0].startswith("[긴급] 맥 미니 응답 없음 · 5분째")
    s, m = C.step(s, "mac_down", {}, t + 900, 2, 3600)
    assert m == []                                        # 1시간 안 재알림 없음
    s, m = C.step(s, "mac_down", {}, t + 600 + 3600, 2, 3600)
    assert len(m) == 1                                    # 1시간 뒤 1번
    s, m = C.step(s, "up", {"boot_at": "2026-12-12T20:01:00+09:00"}, t + 600 + 3900, 2, 3600)
    assert len(m) == 1 and m[0].startswith("[복구]") and "다시 켜짐" in m[0]
    assert s["fails"] == 0 and not s["alerted"]


def test_single_blip_no_alert_no_recovery():
    s, t = {}, 1_000_000.0
    s, m = C.step(s, "tunnel_down", {}, t, 2, 3600)
    s, m2 = C.step(s, "up", {}, t + 300, 2, 3600)
    assert m == [] and m2 == []


def test_group_change_alerts_immediately():
    s, t = {}, 1_000_000.0
    s, _ = C.step(s, "jobs_stalled", {}, t, 2, 3600)
    s, m = C.step(s, "jobs_stalled", {}, t + 300, 2, 3600)
    assert len(m) == 1
    s, m = C.step(s, "mac_down", {}, t + 600, 2, 3600)
    assert len(m) == 1 and "맥 미니" in m[0]              # 자동작업 멈춤 → 맥 꺼짐: 바로
    s, m = C.step(s, "network_unknown", {}, t + 900, 2, 3600)
    assert m == []                                        # 같은 «맥» 갈래: 1시간 규칙


def test_no_webhook_alert_fails_run(monkeypatch, tmp_path):
    monkeypatch.setenv("TARGET_URL", "T")
    monkeypatch.setenv("STATE_PATH", str(tmp_path / "s.json"))
    monkeypatch.delenv("SLACK_WEBHOOK_URL", raising=False)
    monkeypatch.setattr(C, "check_once", lambda *a, **k: ("mac_down", {}))
    assert C.main() == 0          # 1회째: 알림 없음
    assert C.main() == 1          # 2회째: 알림인데 Slack 없음 → 회차 실패(GitHub 메일)


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-q"]))
