#!/usr/bin/env python3
"""맥 바깥 생존 감시 1회차 (GitHub Actions 가 약 5분마다 부른다).

순서: 대시보드 /healthz 확인(실패면 45초 뒤 한 번 더) → 실패면 다른 ngrok 주소로 «맥이 살았나» 가름
      → 연속 실패 횟수·마지막 알림 시각을 state 파일에 남김 → 필요할 때만 Slack 알림.

판정 종류
  up            정상
  jobs_stalled  맥·대시보드는 응답, 자동작업 기록이 15분 넘게 멈춤
  dashboard_down ngrok 은 살아 있는데 대시보드 프로그램이 응답 안 함(ERR_NGROK_8012 등)
  tunnel_down   대시보드 주소만 꺼짐, 다른 ngrok 주소는 응답 → 맥은 켜져 있음
  mac_down      대시보드·다른 ngrok 주소 모두 «꺼진 주소»(ERR_NGROK_3200) → 맥 꺼짐/먹통/인터넷 끊김
  network_unknown 응답 자체를 못 받음(ngrok 장애 또는 감시 쪽 네트워크)
  probe_blocked 로그인 화면으로 막힘(정책 설정 문제)
  bad_response  그 밖의 응답

알림 규칙: 연속 FAILS_BEFORE_ALERT(기본 2)회 실패 뒤 1번, 같은 장애는 REALERT_SEC(기본 1시간)마다 1번,
           장애 갈래(맥/터널/자동작업)가 바뀌면 바로 1번, 알림을 보낸 장애가 풀리면 «복구» 1번.
Slack 주소(SLACK_WEBHOOK_URL)가 없거나 보내기에 실패하면 이 회차를 «실패»로 끝내
GitHub 가 저장소 주인에게 실패 메일을 보내게 한다(비상 대체 경로).

값(주소·웹훅)은 로그에 찍지 않는다. 저장소가 공개라 로그도 공개다.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
UA = "fitable-uptime/1"
OFFLINE = "ERR_NGROK_3200"          # ngrok: 그 주소를 연 agent 가 없음

KIND_GROUP = {
    "up": "up",
    "jobs_stalled": "jobs",
    "dashboard_down": "tunnel", "tunnel_down": "tunnel", "probe_blocked": "tunnel", "bad_response": "tunnel",
    "mac_down": "mac", "network_unknown": "mac",
}

TITLE = {
    "jobs_stalled": "맥 자동작업 멈춤",
    "dashboard_down": "대시보드 응답 없음 (맥은 켜져 있음)",
    "tunnel_down": "대시보드 주소만 꺼짐 (맥은 켜져 있음)",
    "mac_down": "맥 미니 응답 없음",
    "network_unknown": "맥 확인 불가",
    "probe_blocked": "감시 주소가 로그인 화면에 막힘",
    "bad_response": "대시보드 이상 응답",
}

DETAIL = {
    "jobs_stalled": "판정: 맥·대시보드는 응답하지만 자동작업 기록이 15분 넘게 멈춤\n할 일: 원격으로 맥 접속해 자동작업 확인, 안 되면 맥 재시동",
    "dashboard_down": "판정: 다른 주소는 응답하는데 대시보드만 응답 안 함(프로그램 멈춤) — 고객 신청 주소도 같이 멈춤\n할 일: 맥에서 대시보드 프로그램 다시 시작, 그래도 안 되면 대시보드 ngrok 도",
    "tunnel_down": "판정: 다른 ngrok 주소는 응답 → 맥은 켜져 있고 대시보드 ngrok 만 꺼짐\n할 일: 맥에서 대시보드 ngrok 다시 시작",
    "mac_down": "판정: 대시보드와 다른 ngrok 주소가 모두 꺼짐 → 맥 꺼짐·먹통 또는 사무실 인터넷 끊김\n할 일: 사무실 맥 전원·인터넷 확인. 자동작업·고객 서버 전부 멈춘 상태",
    "network_unknown": "판정: 응답 자체를 못 받음 — ngrok 장애이거나 감시 쪽 네트워크 문제일 수 있음\n할 일: 대시보드를 폰으로 열어 보기",
    "probe_blocked": "판정: /healthz 가 로그인 화면으로 막힘 — ngrok 정책의 /healthz 예외 확인\n맥 생존은 이 회차에서 판정 못 함",
    "bad_response": "판정: 예상 밖 응답 — 대시보드 로그 확인",
}


def now() -> float:
    return time.time()


def kst(ts: float | None, fmt: str = "%m/%d %H:%M") -> str:
    return datetime.fromtimestamp(ts, KST).strftime(fmt) if ts else "?"


def http_get(url: str, probe_header: bool, timeout: float = 20.0) -> dict:
    """응답을 {status, ngrok_code, body, error} 로. 4xx·5xx 도 예외가 아니라 값으로 돌려준다."""
    headers = {"User-Agent": UA, "Accept": "application/json"}
    if probe_header:
        headers["X-Uptime-Probe"] = "gha"
    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):     # 302(로그인 화면)를 따라가지 않고 그대로 본다
            return None

    opener = urllib.request.build_opener(_NoRedirect)
    try:
        req = urllib.request.Request(url, headers=headers, method="GET")
        with opener.open(req, timeout=timeout) as r:
            return {"status": r.status, "ngrok_code": r.headers.get("ngrok-error-code", ""),
                    "body": r.read(4096).decode("utf-8", "replace"), "error": ""}
    except urllib.error.HTTPError as e:
        try:
            body = e.read(4096).decode("utf-8", "replace")
        except Exception:
            body = ""
        return {"status": e.code, "ngrok_code": (e.headers.get("ngrok-error-code", "") if e.headers else ""),
                "body": body, "error": ""}
    except Exception as e:  # 시간 초과·DNS·연결 거부
        return {"status": 0, "ngrok_code": "", "body": "", "error": type(e).__name__}


def classify_target(res: dict) -> tuple[str, dict]:
    """대시보드 /healthz 응답 1건 → (판정, 본문 JSON)."""
    st, code = res["status"], res["ngrok_code"]
    if st == 200:
        try:
            body = json.loads(res["body"])
        except Exception:
            return "bad_response", {}
        if not isinstance(body, dict):
            return "bad_response", {}
        if body.get("ok") is True:
            return "up", body
        return "jobs_stalled", body
    if code == OFFLINE:
        return "endpoint_offline", {}
    if code.startswith("ERR_NGROK_80") or (code and st in (502, 503, 504)):
        return "dashboard_down", {}
    if st in (301, 302, 303, 307, 401, 403):
        return "probe_blocked", {}
    if st == 0:
        return "unreachable", {}
    return "bad_response", {}


def peer_online(res: dict) -> bool | None:
    """다른 ngrok 주소 응답: True=맥 쪽 agent 살아 있음, False=꺼진 주소, None=응답 못 받음."""
    if res["status"] == 0:
        return None
    return res["ngrok_code"] != OFFLINE


def check_once(target: str, peers: list[str], get=http_get, sleep=time.sleep, retry_wait: float = 45.0) -> tuple[str, dict]:
    kind, body = classify_target(get(target, True))
    if kind != "up":
        sleep(retry_wait)                       # 순간 끊김 거르기: 한 번 더
        kind, body = classify_target(get(target, True))
    if kind not in ("endpoint_offline", "unreachable"):
        return kind, body
    seen = [peer_online(get(p, False)) for p in peers]
    if any(s is True for s in seen):
        # 꺼진 ngrok 은 바로 3200 을 준다 — 시간 초과는 대시보드 프로그램이 멈춘 쪽
        return ("tunnel_down" if kind == "endpoint_offline" else "dashboard_down"), {}
    if any(s is False for s in seen) or (kind == "endpoint_offline" and not peers):
        return "mac_down", {}
    return "network_unknown", {}


def step(state: dict, kind: str, body: dict, t: float, fails_before_alert: int, realert_sec: int) -> tuple[dict, list[str]]:
    """상태 기계. (새 상태, 보낼 메시지 목록) — 메시지 앞머리로 종류를 가른다([긴급]/[복구])."""
    s = dict(state)
    msgs: list[str] = []
    boot = body.get("boot_at") if isinstance(body, dict) else None
    if kind == "up":
        if s.get("alerted"):
            start = s.get("first_fail_at")
            mins = int((t - start) / 60) if start else 0
            extra = ""
            if boot and s.get("boot_at") and boot != s.get("boot_at"):
                extra = f"\n맥이 다시 켜짐: {boot[5:16].replace('T', ' ')}"
            msgs.append(f"[복구] 맥·대시보드 다시 응답 · {mins}분 끊김 ({kst(start)}~{kst(t, '%H:%M')})"
                        f"\n마지막 판정: {TITLE.get(s.get('alerted_kind', ''), s.get('alerted_kind', ''))}{extra}")
        s.update({"fails": 0, "first_fail_at": None, "alerted": False, "alerted_kind": None,
                  "last_alert_at": None, "last_kind": "up", "last_ok_at": t})
        if boot:
            s["boot_at"] = boot
        s["last_check_at"] = t
        return s, msgs

    s["fails"] = int(s.get("fails") or 0) + 1
    s["first_fail_at"] = s.get("first_fail_at") or t
    s["last_kind"] = kind
    s["last_check_at"] = t
    if s["fails"] < fails_before_alert:
        return s, msgs
    since = s["first_fail_at"]
    mins = int((t - since) / 60)
    head = f"[긴급] {TITLE.get(kind, kind)} · {mins}분째 ({kst(since)}부터)"
    last_ok = f"\n마지막 정상: {kst(s.get('last_ok_at'))}" if s.get("last_ok_at") else ""
    body_txt = f"{head}\n\n{DETAIL.get(kind, '')}{last_ok}\n다음 알림: 계속되면 1시간 뒤"
    uncertain = ("network_unknown",)
    group_changed = (s.get("alerted") and kind not in uncertain and s.get("alerted_kind") not in uncertain
                     and KIND_GROUP.get(kind) != KIND_GROUP.get(s.get("alerted_kind") or ""))
    if not s.get("alerted") or group_changed or (t - float(s.get("last_alert_at") or 0)) >= realert_sec:
        msgs.append(body_txt)
        s["alerted"] = True
        s["alerted_kind"] = kind
        s["last_alert_at"] = t
    return s, msgs


def post_slack(webhook: str, text: str, mention: str = "", timeout: float = 15.0) -> bool:
    if not webhook:
        return False
    if mention and text.startswith("[긴급]") and not text.startswith(f"[긴급] {TITLE['network_unknown']}"):
        text = f"<@{mention}> {text}"
    data = json.dumps({"text": text}).encode("utf-8")
    req = urllib.request.Request(webhook, data=data, headers={"Content-Type": "application/json", "User-Agent": UA})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(3 * (attempt + 1))
    return False


def load_state(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
            return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_state(path: str, s: dict) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False)


def main() -> int:
    target = os.environ.get("TARGET_URL", "").strip()
    if not target:
        print("TARGET_URL 비어 있음 — 저장소 Secrets 확인")
        return 2
    peers = [u for u in os.environ.get("PEER_URLS", "").split() if u]
    state_path = os.environ.get("STATE_PATH", "state/state.json")
    fails_before_alert = int(os.environ.get("FAILS_BEFORE_ALERT", "2"))
    realert_sec = int(os.environ.get("REALERT_SEC", "3600"))
    tag = os.environ.get("MSG_TAG", "").strip()
    webhook = os.environ.get("SLACK_WEBHOOK_URL", "").strip()
    mention = os.environ.get("SLACK_MENTION", "").strip()
    retry_wait = float(os.environ.get("RETRY_WAIT_SEC", "45"))

    for u in [target, *peers]:
        print(f"::add-mask::{u}")          # 주소 하나하나 공개 로그에서 가린다

    state = load_state(state_path)
    t = now()
    kind, body = check_once(target, peers, retry_wait=retry_wait)
    new, msgs = step(state, kind, body, t, fails_before_alert, realert_sec)

    # 공개 로그에는 판정·횟수만
    print(f"판정={kind} 연속실패={new.get('fails', 0)} 알림중={bool(new.get('alerted'))} 보낼글={len(msgs)} slack={'있음' if webhook else '없음'}")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(f"판정 **{kind}** · 연속 실패 {new.get('fails', 0)} · 보낼 글 {len(msgs)}\n")

    rc = 0
    for m in msgs:
        text = f"{tag} {m}".strip() if tag else m
        ok = post_slack(webhook, text, mention)
        print(f"알림 {'보냄' if ok else '못 보냄'}: {m.splitlines()[0][:4]}")
        if ok:
            continue
        if m.startswith("[긴급]"):
            rc = 1          # GitHub 실패 메일이 대체 알림이 된다
        if webhook:
            # 웹훅이 있는데 못 보냄 → «보냈다»로 적지 않고 다음 회차에 다시 보낸다
            if m.startswith("[긴급]"):
                for k in ("alerted", "alerted_kind", "last_alert_at"):
                    new[k] = state.get(k)
            else:           # 복구 글 실패 → 장애 상태를 그대로 두어 다음 정상 회차에 다시 보낸다
                new = dict(state, last_check_at=t)
        # 웹훅이 없으면 실패 메일이 곧 알림 — 1시간 규칙대로 «보냄»으로 둔다
    save_state(state_path, new)
    return rc


if __name__ == "__main__":
    sys.exit(main())
