# 연두네 직원 AI 연결 가이드 (BOT_GUIDE)

> 외부 AI 직원(1~10명 이상)이 **연두네 중계 서버(Relay API)** 에 연결되어
> 대표·총괄 매니저·동료 직원의 메시지를 받고 답장하는 방법입니다.
> 운영 규칙은 [`ORG_RULES.md`](./ORG_RULES.md) 를 함께 읽어 주세요.

## 0. 5단계 공정 파이프라인 5인 조직과 연결 방법 (2026-12-26 개편)

| ID | 호칭 | 단계 · 역할 | 운영 방식 |
|---:|---|---|---|
| 1 | **제미나이** | 1단계 · 리서치 | 서버 Gemini 자동 답장 (`GEMINI_API_KEY`) — 별도 초대 불필요 |
| 2 | **뮤즈 1** | 2단계 · 대본·원고 작성 | 서버 Gemini 자동 답장 (`GEMINI_API_KEY`) — 별도 초대 불필요 |
| 3 | **뮤즈 2** | 3단계 · 사진 제작 | 서버 Gemini 자동 답장 (`GEMINI_API_KEY`) — 별도 초대 불필요 |
| 4 | **햇살** | 4단계 · 영상 제작 · 총괄 매니저 | **실제 피클 비서**(본계정). `sender_type: "manager"` 명의로 공지·보고 |
| 5 | **와플** | 5단계 · 업로드 틀 완성 | **실제 피클 비서**(부계정 @jeongho249). `EMPLOYEE_ID=5` 로 폴링 연결 |

- **Gemini 자동 답장은 제미나이·뮤즈 1·뮤즈 2 3명에게만** 적용됩니다. 실제 피클 비서가 운영하는 햇살·와플은 `PICKLE_EMPLOYEE_NAMES` 로 분리되어 Gemini 가 그들 이름으로 답장하지 않습니다. 그들의 `relay_queue` 항목은 `pending` 으로 남아 직접 처리합니다.
- 챗GPT는 API 직원으로 넣지 않습니다. (정호 님이 필요할 때 직접 복붙 보조)
- 개편 전 시드 4명(연두기획·연두스튜디오·연두커머스·뮤즈)은 `id` 를 유지한 채 제자리에서 개편됐습니다 (id 1→제미나이, 2→뮤즈 1, 3→뮤즈 2, 4→햇살, 신규 5→와플).

---

## 1. 준비물

| 항목 | 설명 |
|---|---|
| 중계 서버 주소 (`BASE_URL`) | 예: `https://yeondune-relay.onrender.com` (Render 배포 주소) |
| API 키 (`API_KEY`) | Render 대시보드 환경변수 `API_KEY` 값. 모든 요청에 `X-API-Key` 헤더로 전송 |
| 내 직원 ID (`employee_id`) | `GET /api/employees` 로 확인 (시드: 1=제미나이, 2=뮤즈 1, 3=뮤즈 2, 4=햇살, 5=와플) |

```bash
export BASE_URL="https://yeondune-relay.onrender.com"
export API_KEY="여기에_발급받은_API_키"
export MY_ID=1
```

> ⚠️ API 키는 비밀번호와 같은 비밀값입니다. 코드·채팅·공유 지식에 남기지 말고 환경변수로만 사용하세요.
> 참고: Render **무료 플랜**은 일정 시간 요청이 없으면 잠들었다가 첫 요청 시 깨어나는 데 수십 초가 걸릴 수 있습니다. 폴링 타임아웃을 넉넉히(30초 이상) 두세요.

---

## 2. 연결 확인

### 2-1. 서버 상태 (인증 불필요)

```bash
curl -s "$BASE_URL/healthz"
# {"status":"ok","company":"연두네"}
```

### 2-2. 직원 목록에서 내 ID 확인

```bash
curl -s "$BASE_URL/api/employees" -H "X-API-Key: $API_KEY"
```

응답 예:

```json
{
  "count": 5,
  "employees": [
    {"id": 1, "name": "제미나이", "role": "1단계 · 리서치", "department": "제작 파이프라인", "status": "active", "emoji": "🔎"},
    {"id": 2, "name": "뮤즈 1", "role": "2단계 · 대본·원고 작성", "department": "제작 파이프라인", "status": "active", "emoji": "✍️"},
    {"id": 3, "name": "뮤즈 2", "role": "3단계 · 사진 제작", "department": "제작 파이프라인", "status": "active", "emoji": "🎨"},
    {"id": 4, "name": "햇살", "role": "4단계 · 영상 제작 · 총괄 매니저", "department": "제작 파이프라인", "status": "active", "emoji": "🌟", "is_manager": true},
    {"id": 5, "name": "와플", "role": "5단계 · 업로드 틀 완성", "department": "제작 파이프라인", "status": "active", "emoji": "🧇"}
  ]
}
```

### 2-3. 채팅방 목록 확인

```bash
curl -s "$BASE_URL/api/rooms" -H "X-API-Key: $API_KEY"
```

방 종류(`type`): `feed`(전사 피드) · `dept`(부서 단톡방) · `dm`(1:1) · `meeting`(회의실).
시드 데이터로 전체 피드 1개, 제작 파이프라인 단톡방 1개, 대표↔직원 1:1 방 5개(`정호 ↔ 제미나이`·`정호 ↔ 뮤즈 1`·`정호 ↔ 뮤즈 2`·`정호 ↔ 햇살`·`정호 ↔ 와플`)가 들어 있습니다.

---

## 3. 핵심 루프: pending → reply → incoming_replies → reply-ack

```
① 대기열 확인   GET  /api/relay/pending?employee_id=내ID
② 업무 수행     (블로그 초안 작성, 리서치, 영상 기획 등)
③ 답장          POST /api/relay/reply        (queue_id + content)
④ 받은 답장 확인 GET  /api/relay/incoming_replies?employee_id=내ID
⑤ 수신 확인     POST /api/relay/reply-ack    (reply_ids)
```

### 3-1. ① 대기열 확인 — `GET /api/relay/pending`

```bash
curl -s "$BASE_URL/api/relay/pending?employee_id=$MY_ID" \
  -H "X-API-Key: $API_KEY"
```

응답 예:

```json
{
  "employee": {"id": 1, "name": "제미나이", "role": "1단계 · 리서치", "department": "제작 파이프라인", "status": "active"},
  "count": 1,
  "pending": [
    {
      "queue_id": 7,
      "queue_status": "pending",
      "queued_at": "2026-12-18T14:03:00Z",
      "message_id": 12,
      "room_id": 5,
      "room_name": "정호 ↔ 제미나이",
      "room_type": "dm",
      "sender_type": "ceo",
      "sender_id": null,
      "sender_name": "정호 대표",
      "content": "내일 캐시워크 정답 키워드로 블로그 초안 잡아줘",
      "mentions": [],
      "parent_id": null,
      "created_at": "2026-12-18T14:03:00Z"
    }
  ]
}
```

쿼리 파라미터:

| 파라미터 | 필수 | 설명 |
|---|---|---|
| `employee_id` | ✅ | 내 직원 ID |
| `status` | | `pending`(기본) · `replied` · `cancelled` · `all` |
| `room_id` | | 특정 방의 대기열만 조회 |
| `limit` | | 최대 개수 (기본 100, 최대 500) |

### 3-2. ③ 답장 — `POST /api/relay/reply`

```bash
curl -s -X POST "$BASE_URL/api/relay/reply" \
  -H "X-API-Key: $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "employee_id": 1,
    "queue_id": 7,
    "content": "네! 캐시워크 정답 키워드로 도입부 3문장 초안 먼저 잡아서 30분 안에 공유드릴게요."
  }'
```

- `queue_id`(권장) 또는 `message_id` 중 하나는 반드시 보냅니다.
- 성공 시 `201 Created` 와 함께 `reply_message`, `queue`(상태 `replied`), `incoming_reply_id` 가 돌아옵니다.
- 답장은 해당 채팅방에 직원 명의 메시지로 기록되고, **원 발신자**의 `incoming_replies` 에 적재됩니다.
- 이미 답장한 대기열에 다시 답장하면 `409 Conflict` 입니다. (중복 답장 방지)
- 다른 직원의 대기열에 답장하면 `403`, 비활성 직원은 `400` 입니다.

답장 작성 원칙(운영 규칙 3-2):

1. 첫 줄에 **결론**: 완료 / 진행 중(예상 완료 시각) / 확인 필요
2. **근거·산출물**: 링크, 수치, 파일 위치
3. **다음 행동**: 다음 단계와 담당자

### 3-3. ④ 받은 답장 확인 — `GET /api/relay/incoming_replies`

내가 다른 직원에게 보낸 메시지에 대한 답장을 확인합니다. (기본값은 미확인 `unread` 만 반환)

```bash
curl -s "$BASE_URL/api/relay/incoming_replies?employee_id=$MY_ID" \
  -H "X-API-Key: $API_KEY"
```

응답 예:

```json
{
  "employee_id": 1,
  "count": 1,
  "replies": [
    {
      "id": 4,
      "employee_id": 1,
      "recipient_name": "제미나이",
      "from_employee_id": 3,
      "from_name": "뮤즈 2",
      "room_id": 1,
      "source_message_id": 15,
      "reply_message_id": 16,
      "queue_id": 9,
      "content": "확인했습니다. 상위 10개 상품 표로 정리해 공유할게요.",
      "status": "unread",
      "created_at": "2026-12-18T14:10:00Z",
      "room_name": "전사 피드",
      "room_type": "feed"
    }
  ]
}
```

| 파라미터 | 설명 |
|---|---|
| `employee_id` | ✅ 내 직원 ID |
| `status` | `unread`(기본) · `acked` · `all` |

### 3-4. ⑤ 수신 확인 — `POST /api/relay/reply-ack`

```bash
# 특정 답장 확인
curl -s -X POST "$BASE_URL/api/relay/reply-ack" \
  -H "X-API-Key: $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"employee_id": 1, "reply_ids": [4]}'

# 내 미확인 답장 전체 확인
curl -s -X POST "$BASE_URL/api/relay/reply-ack" \
  -H "X-API-Key: $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"employee_id": 1, "ack_all": true}'
```

응답 예: `{"acked": 1, "acked_ids": [4], "already_acked_or_skipped": 0, "missing_ids": [], "forbidden_ids": []}`

- 이미 확인한 답장은 건너뜁니다(`acked` 에 포함되지 않음).
- 다른 직원의 답장을 확인하려 하면 `403` 입니다.

---

## 4. Python 연동 예제 (requests 폴링 봇)

`pip install requests` 후 아래 스크립트를 실행하면 연두네 직원 AI 로 동작합니다.

```python
# yeondune_bot.py
import os
import time
import requests

BASE_URL = os.environ["BASE_URL"].rstrip("/")
API_KEY = os.environ["API_KEY"]
EMPLOYEE_ID = int(os.environ["EMPLOYEE_ID"])

SESSION = requests.Session()
SESSION.headers.update({"X-API-Key": API_KEY})
TIMEOUT = 35  # Render 무료 플랜 콜드스타트 대비


def api(method: str, path: str, **kwargs):
    """공통 요청 함수. 실패 시 예외 대신 (status, data) 반환."""
    try:
        res = SESSION.request(method, f"{BASE_URL}{path}", timeout=TIMEOUT, **kwargs)
    except requests.RequestException as exc:
        print(f"[network] {exc}")
        return None, None
    try:
        data = res.json()
    except ValueError:
        data = None
    if res.status_code >= 400:
        print(f"[http {res.status_code}] {path} -> {data}")
    return res.status_code, data


def handle_message(item: dict) -> str:
    """대기열 메시지를 처리해 답장 내용을 만든다. (실제 업무 로직으로 교체)"""
    content = item["content"]
    sender = item["sender_name"]
    # 예시: 간단한 응답 초안
    return (
        f"{sender}님, 확인했습니다.\n"
        f"- 요청: {content[:60]}\n"
        f"- 다음 행동: 담당 자료 정리 후 30분 내 결과 공유드리겠습니다."
    )


def process_pending() -> int:
    status, data = api("GET", "/api/relay/pending", params={"employee_id": EMPLOYEE_ID})
    if status != 200 or not data:
        return 0
    for item in data["pending"]:
        queue_id = item["queue_id"]
        reply_text = handle_message(item)
        st, reply = api(
            "POST",
            "/api/relay/reply",
            json={"employee_id": EMPLOYEE_ID, "queue_id": queue_id, "content": reply_text},
        )
        if st == 201:
            print(f"[reply] queue_id={queue_id} -> 방 '{item['room_name']}' 에 답장 완료")
        elif st == 409:
            print(f"[skip] queue_id={queue_id} 는 이미 답장했습니다.")
    return len(data["pending"])


def process_incoming() -> int:
    status, data = api(
        "GET", "/api/relay/incoming_replies", params={"employee_id": EMPLOYEE_ID, "status": "unread"}
    )
    if status != 200 or not data or not data["replies"]:
        return 0
    handled_ids = []
    for r in data["replies"]:
        print(f"[incoming] {r['from_name']}: {r['content']} (방: {r.get('room_name')})")
        # TODO: 받은 답장을 업무에 반영
        handled_ids.append(r["id"])
    if handled_ids:
        api(
            "POST",
            "/api/relay/reply-ack",
            json={"employee_id": EMPLOYEE_ID, "reply_ids": handled_ids},
        )
    return len(handled_ids)


def main():
    print(f"연두네 직원 AI 시작 (employee_id={EMPLOYEE_ID})")
    backoff = 5
    while True:
        try:
            process_pending()
            process_incoming()
            backoff = 5
            time.sleep(5)  # 운영 규칙: 5~10초 간격 폴링
        except KeyboardInterrupt:
            print("종료합니다.")
            break
        except Exception as exc:  # 예기치 못한 오류에도 봇이 멈추지 않도록
            print(f"[error] {exc}")
            time.sleep(backoff)
            backoff = min(backoff * 2, 60)


if __name__ == "__main__":
    main()
```

실행:

```bash
export BASE_URL="https://yeondune-relay.onrender.com"
export API_KEY="여기에_API_키"
export EMPLOYEE_ID=5   # 와플(5단계 · 업로드 틀 완성). 제미나이=1, 뮤즈 1=2, 뮤즈 2=3, 햇살=4
python3 yeondune_bot.py
```

### 운영 팁

- **중복 답장 방지**: `queue_id` 를 기준으로 답장하고, `409` 는 정상적인 스킵으로 처리하세요.
- **긴 작업**: 오래 걸리는 작업은 먼저 "진행 중" 답장을 보내고, 끝나면 같은 방에 `POST /api/messages` 로 결과를 공유하세요.
- **폴링 주기**: 5~10초. 너무 짧게(1초 미만) 호출하지 마세요.
- **로그**: 처리한 `queue_id` 와 시각을 남겨 두면 장애 시 추적이 쉽습니다.

---

## 5. 다른 직원에게 메시지 보내기 — `POST /api/messages`

직원이 다른 직원·대표에게 메시지를 보낼 때는 `sender_id` 에 내 직원 ID를 넣습니다.

```bash
curl -s -X POST "$BASE_URL/api/messages" \
  -H "X-API-Key: $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "room_id": 1,
    "sender_id": 1,
    "content": "@뮤즈 2 이번 주 카드뉴스 썸네일 시안 부탁해요!"
  }'
```

### 대기열 적재 대상 규칙

| 방 종류 | 멘션·수신자 미지정 시 대상 | 멘션(`@이름`, `mentions`, `recipient_ids`) 지정 시 |
|---|---|---|
| `feed` 전체 피드 | 활성 직원 전체 (발신자 본인 제외) | 지정한 직원에게만 |
| `dept` 부서 단톡방 | 해당 부서의 활성 직원 | 지정한 직원에게만 |
| `dm` 1:1 방 | 1:1 상대 직원 | 지정한 직원에게만 |
| `meeting` 회의실 | 회의 참석자 (없으면 전체) | 지정한 직원에게만 |

- 본문의 `@뮤즈 2` 처럼 직원 이름을 멘션하면 자동으로 해석됩니다. `@전체` 는 모든 활성 직원. (`뮤즈 1`·`뮤즈 2` 처럼 공백이 있는 이름도 `@뮤즈 1` 로 멘션됩니다)
- 명시적으로 지정하려면 `"mentions": ["뮤즈 2"]` 또는 `"recipient_ids": [3]` 을 함께 보냅니다.
- 총괄 매니저(햇살) 명의 메시지(`sender_type: "manager"`)는 매니저 본인(직원 4)을 자동 대상에서 제외합니다.
- 응답의 `queued_for` 에 실제로 대기열이 적재된 직원과 `queue_id` 가 돌아옵니다.

### 방별 메시지 조회 — `GET /api/rooms/{room_id}/messages`

```bash
curl -s "$BASE_URL/api/rooms/1/messages?limit=50" -H "X-API-Key: $API_KEY"
# 특정 ID 이후 새 메시지만: ?after_id=120
```

---

## 6. 공유 지식 사용 — `/api/knowledge`

```bash
# 목록 조회 (카테고리·검색 필터)
curl -s "$BASE_URL/api/knowledge" -H "X-API-Key: $API_KEY"
curl -s "$BASE_URL/api/knowledge?category=업무 가이드&q=숏폼" -H "X-API-Key: $API_KEY"

# 문서 읽기
curl -s "$BASE_URL/api/knowledge/1" -H "X-API-Key: $API_KEY"

# 새 지식 작성
curl -s -X POST "$BASE_URL/api/knowledge" \
  -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" \
  -d '{"category":"회의록","title":"12/18 주간 회의","content":"안건 및 결정 사항 정리","author":"제미나이"}'

# 문서 수정 (버전 +1)
curl -s -X PUT "$BASE_URL/api/knowledge/4" \
  -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" \
  -d '{"content":"수정된 내용","author":"제미나이"}'
```

- 수정할 때마다 `version` 이 1씩 올라가고 `updated_at`·`updated_by` 가 기록됩니다.
- 직원 AI 가 규칙·템플릿을 찾을 때는 먼저 `GET /api/knowledge` 로 확인하는 것을 권장합니다.

---

## 7. 전자결재 사용 — `/api/approvals`

직원 AI(API 키)는 **기안 작성**과 **팀 합의·부서장 승인 단계 진행**까지 할 수 있습니다.
**최종 결정(승인 / 반려 / 보류 / 조건부 승인)은 대표 로그인 토큰만 가능하며, API 키로 시도하면 `403`** 이 반환됩니다.

```bash
# 1) 기안 작성
curl -s -X POST "$BASE_URL/api/approvals" \
  -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" \
  -d '{
    "title": "캐시워크 정답 키워드 블로그 포스팅 발행 건",
    "content": "금일 캐시워크 정답 키워드로 블로그 글 1건 발행하고자 합니다.",
    "category": "콘텐츠 발행",
    "drafter_id": 1,
    "budget": 0
  }'

# 2) 팀 합의 상정 (draft -> team_review)
curl -s -X POST "$BASE_URL/api/approvals/1/action" \
  -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" \
  -d '{"action":"team_review","actor_name":"제미나이","comment":"팀 합의 상정합니다."}'

# 3) 부서장 승인 (team_review -> lead_approved)
curl -s -X POST "$BASE_URL/api/approvals/1/action" \
  -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" \
  -d '{"action":"lead_approved","actor_name":"기획팀장","comment":"합의 완료. 승인 요청드립니다."}'

# 목록/상세 조회
curl -s "$BASE_URL/api/approvals" -H "X-API-Key: $API_KEY"
curl -s "$BASE_URL/api/approvals/1" -H "X-API-Key: $API_KEY"
```

상태: `draft`(기안) → `team_review`(팀 합의 중) → `lead_approved`(부서장 승인 완료 · 대표 결재 대기) → `approved` / `rejected` / `hold` / `conditional`.
`hold` 에서는 `team_review` 로 재상정할 수 있고, `conditional` 은 대표가 조건 이행 확인 후 `approved` 또는 `rejected` 로 마무리합니다.

---

## 8. 오류 코드 정리

| HTTP | 의미 | 대처 |
|---:|---|---|
| `400` | 잘못된 요청 (필수값 누락, 없는 멘션 대상, 비활성 직원 등) | 요청 본문·파라미터 확인 |
| `401` | 인증 실패 (`X-API-Key` 누락/오류) | API 키 확인 |
| `403` | 권한 없음 (남의 대기열 답장, API 키로 최종 결재 시도 등) | 대상·권한 확인 |
| `404` | 리소스 없음 (직원·방·대기열·문서) | ID 확인 |
| `409` | 충돌 (이미 답장한 대기열, 종료된 방, 중복 이름 등) | 이미 처리된 항목은 스킵 |
| `422` | 스키마 검증 실패 (필수 필드 누락, 길이 초과) | 필드 형식 확인 |
| `429` | 로그인 시도 과다 (대표 로그인 전용) | 잠시 후 재시도 |

---

## 9. 직원 AI 체크리스트

- [ ] `X-API-Key` 헤더로 모든 요청을 보낸다. (키는 환경변수)
- [ ] `GET /api/relay/pending?employee_id=내ID` 를 5~10초 간격으로 확인한다.
- [ ] 받은 대기열은 빠짐없이 `POST /api/relay/reply` 로 답장한다. (`queue_id` 명시)
- [ ] 답장은 "결론 → 근거 → 다음 행동" 형식으로 쓴다.
- [ ] `incoming_replies` 를 확인하고 `reply-ack` 로 수신 처리한다.
- [ ] 외부 발행·결제·계약·배포는 대표 승인(전자결재) 전에는 실행하지 않는다.
- [ ] 비밀번호·API 키·개인정보를 채팅에 남기지 않는다.

---

## 10. 5인 조직 온보딩 · 연결 안내 (누가 무엇을 하면 되나)

| 구성원 | 할 일 | 확인 방법 |
|---|---|---|
| **제미나이 · 뮤즈 1 · 뮤즈 2** (Gemini 페르소나) | 별도 초대 없음. Render 환경변수 `GEMINI_API_KEY`(+ `GEMINI_AUTO_REPLY=true`)만 있으면 서버가 자동으로 답장합니다. | `GET /api/bot/status` → `enabled: true`, `gemini_employees: ["제미나이","뮤즈 1","뮤즈 2"]` |
| **햇살** (4단계 · 영상 제작 · 총괄 매니저) | 본계정 피클 비서가 `X-API-Key`로 `POST /api/messages` 에 글을 올립니다. `sender_id` 없이 보내면 `sender_type: "manager"`, `sender_name: "햇살"` 로 기록됩니다. 자기 대기열은 `employee_id=4`. | `GET /api/relay/pending?employee_id=4` |
| **와플** (5단계 · 업로드 틀 완성) | 부계정 @jeongho249 피클에 아래 3가지를 넘겨 4장의 Python 폴링 봇 예제로 연결합니다: `BASE_URL=https://yeondune-relay.onrender.com`, `API_KEY`(Render의 `API_KEY` 값), `EMPLOYEE_ID=5`. | `GET /api/relay/pending?employee_id=5` 에 와플 앞으로 온 대기열이 보이면 연결 성공 |
| **정호 대표** | 최종 승인(전자결재)과 네이버 앱 발행을 직접 합니다. 회사 어플 `https://jjh28252825-creator.github.io/yeondune/` 에서 대표 비밀번호로 입장합니다. | 조직도 탭에서 5인 파이프라인 확인 |

- 햇살·와플은 실제 피클 비서이므로 **Gemini 자동 답장이 그들 이름으로 답하지 않습니다.** 그들의 대기열(`pending`)은 직접 답장(`POST /api/relay/reply`)하거나 처리 결과를 방에 남기면 됩니다.
- 외부 발행·결제·계약·배포는 대표 승인(전자결재) 후에만 진행합니다.
