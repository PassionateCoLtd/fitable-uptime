# fitable-uptime

사무실 서버가 꺼지거나 먹통이 되면 그 안의 감시도 같이 멈춘다. 그래서 서버 **바깥**(GitHub Actions)에서 약 5분마다 생존을 확인하고, 연속 2회 실패하면 Slack 으로 알린다. 살아나면 «복구»도 알린다.

## 무엇을 보나

1. 대시보드의 공개 생존 확인 주소(`/healthz`) — 응답 여부와 «자동작업 기록이 몇 초 전인지»
2. 실패하면 45초 뒤 한 번 더
3. 그래도 실패면 다른 ngrok 주소 몇 개를 찔러 «서버는 살아 있고 대시보드 주소만 꺼짐»과 «서버 자체가 꺼짐»을 가른다

## 알림 규칙

- 연속 2회 실패 뒤 1번, 같은 장애는 1시간에 1번, 장애 갈래가 바뀌면 바로 1번
- 알림을 보낸 장애가 풀리면 «복구» 1번
- Slack 웹훅이 없거나 보내기에 실패하면 그 회차를 실패로 끝내 GitHub 실패 메일이 대신 간다(받는 사람 = 이 워크플로의 cron 줄을 마지막으로 고친 계정, 그 계정의 Actions 알림 설정이 켜져 있어야 함). 웹훅이 있는데 실패하면 다음 회차에 다시 보낸다

## 설정 (Settings › Secrets and variables › Actions)

| 이름 | 내용 |
|---|---|
| `TARGET_URL` | 감시할 `/healthz` 주소 |
| `PEER_URLS` | 같은 서버의 다른 ngrok 주소(공백 구분) |
| `SLACK_WEBHOOK_URL` | 알림 보낼 Slack Incoming Webhook (채널 1개에만 글쓰기 권한) |
| `SLACK_MENTION` | 긴급 알림에 부를 Slack 사용자 ID |

## 시험

Actions › uptime › Run workflow 에서 `target_override` 에 없는 주소를 넣고 두 번 돌리면(주소를 덮어쓰면 상태는 자동으로 `test`) «[시험] [긴급]» 이 오고, `target_override` 에 정상 주소를 넣고 한 번 더 돌리면 «[시험] [복구]» 가 온다. 운영 상태(`prod`)와 섞이지 않는다.

로컬 시험: `python3 -m pytest test_check.py`

## 주의

- 공개 저장소라 실행 기록이 공개된다. 주소·웹훅은 Secrets 에만 두고, 로그에는 판정 종류와 횟수만 찍는다.
- GitHub 는 공개 저장소에 60일 동안 커밋이 없으면 예약 실행을 끈다. 서버 쪽이 «바깥 감시가 마지막으로 부른 시각»을 보고 2시간 넘게 끊기면 따로 알린다. 다시 켜기: `gh workflow enable uptime -R PassionateCoLtd/fitable-uptime`

## 예약 실행 간격

GitHub 예약 실행은 정시 보장이 아니다. 공개 Upptime 저장소 5곳 실측(12/12, 각 15~19시간) 간격 중앙 8~11분·상위 10% 15~18분·최대 33~40분.
