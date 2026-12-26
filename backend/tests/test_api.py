"""연두네 중계 서버 API 통합 테스트.

검증 범위: /healthz, 인증(로그인·토큰·API 키·로그아웃), 직원 관리,
채팅방 생성/조회, 메시지 → 대기열 → 답장 → incoming_replies → reply-ack,
공유 지식 CRUD, 전자결재 전체 상태 전이, CORS.
"""

from __future__ import annotations

from conftest import API_KEY, CEO_PASSWORD


# ---------------------------------------------------------------------------
# 헬스체크 & CORS
# ---------------------------------------------------------------------------


def test_healthz_without_auth(client):
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "company": "연두네"}


def test_cors_headers(client):
    resp = client.options(
        "/api/employees",
        headers={
            "Origin": "https://jeongho96.github.io",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization,x-api-key",
        },
    )
    assert resp.status_code == 200
    assert resp.headers.get("access-control-allow-origin") == "*"

    resp = client.get("/healthz", headers={"Origin": "https://jeongho96.github.io"})
    assert resp.headers.get("access-control-allow-origin") == "*"


# ---------------------------------------------------------------------------
# 인증
# ---------------------------------------------------------------------------


def test_login_and_auth_flow(client):
    # 보호된 엔드포인트: 인증 없음 → 401
    assert client.get("/api/employees").status_code == 401
    assert client.get("/api/employees", headers={"Authorization": "Bearer invalid.token"}).status_code == 401
    assert client.get("/api/employees", headers={"X-API-Key": "wrong-key"}).status_code == 401

    # 로그인 실패
    resp = client.post("/api/auth/login", json={"password": "wrong-password"})
    assert resp.status_code == 401

    # 로그인 성공
    resp = client.post("/api/auth/login", json={"password": CEO_PASSWORD})
    assert resp.status_code == 200
    data = resp.json()
    assert data["token_type"] == "bearer"
    assert data["access_token"].count(".") == 1
    assert data["user"]["name"] == "정호"
    assert data["company"] == "연두네"
    assert data["expires_in"] > 0
    token = data["access_token"]
    ceo = {"Authorization": f"Bearer {token}"}

    # 대표 토큰으로 조회
    resp = client.get("/api/auth/me", headers=ceo)
    assert resp.status_code == 200
    assert resp.json()["auth_type"] == "ceo"
    assert resp.json()["role"] == "ceo"

    # API 키로 조회
    resp = client.get("/api/auth/me", headers={"X-API-Key": API_KEY})
    assert resp.status_code == 200
    assert resp.json()["auth_type"] == "api_key"

    assert client.get("/api/employees", headers=ceo).status_code == 200
    assert client.get("/api/employees", headers={"X-API-Key": API_KEY}).status_code == 200

    # 회사 정보
    resp = client.get("/api/company", headers=ceo)
    assert resp.status_code == 200
    info = resp.json()
    assert info["name"] == "연두네"
    assert info["ceo"]["name"] == "정호"
    assert info["manager"]["name"] == "햇살"
    assert "4단계" in info["manager"]["role"]
    assert info["max_employees"] >= 10
    assert info["employee_count"] == {"total": 5, "active": 5}

    # 로그아웃 → 토큰 무효화
    resp = client.post("/api/auth/logout", headers=ceo)
    assert resp.status_code == 200
    assert client.get("/api/auth/me", headers=ceo).status_code == 401


# ---------------------------------------------------------------------------
# 직원 관리
# ---------------------------------------------------------------------------


def test_employee_seed_and_crud(client, api_headers):
    resp = client.get("/api/employees", headers=api_headers)
    assert resp.status_code == 200
    employees = resp.json()["employees"]
    # 5단계 공정 파이프라인 5인 조직 (id 1~5 = 1~5단계)
    assert [e["name"] for e in employees] == ["제미나이", "뮤즈 1", "뮤즈 2", "햇살", "와플"]
    assert [e["department"] for e in employees] == ["제작 파이프라인"] * 5
    assert [e["id"] for e in employees] == [1, 2, 3, 4, 5]
    assert all(e["status"] == "active" for e in employees)
    assert [e["is_manager"] for e in employees] == [False, False, False, True, False]

    gemini, muse1, muse2, hatsal, waffle = employees
    assert gemini["role"] == "1단계 · 리서치"
    assert "가격 비교" in gemini["description"]
    assert gemini["emoji"] == "🔎" and gemini["color"] == "#4FC3F7"
    assert muse1["role"] == "2단계 · 대본·원고 작성"
    assert "1초 훅" in muse1["description"]
    assert muse1["emoji"] == "✍️" and muse1["color"] == "#AB47BC"
    assert muse2["role"] == "3단계 · 사진 제작"
    assert "썸네일" in muse2["description"]
    assert muse2["emoji"] == "🎨" and muse2["color"] == "#FFB300"
    assert hatsal["role"] == "4단계 · 영상 제작 · 총괄 매니저"
    assert "풀HD 영상" in hatsal["description"]
    assert hatsal["emoji"] == "🌟" and hatsal["color"] == "#8BC34A"
    assert waffle["role"] == "5단계 · 업로드 틀 완성"
    assert "복붙 패키지" in waffle["description"]
    assert "@jeongho249" in waffle["description"]
    assert waffle["emoji"] == "🧇" and waffle["color"] == "#FF7043"

    # 직원 추가
    resp = client.post(
        "/api/employees",
        headers=api_headers,
        json={
            "name": "연두개발",
            "role": "시스템·개발 담당",
            "department": "개발팀",
            "description": "중계 서버와 회사 어플 유지보수",
            "emoji": "🛠️",
            "color": "#BA68C8",
        },
    )
    assert resp.status_code == 201, resp.text
    created = resp.json()
    assert created["name"] == "연두개발"
    assert created["id"] == 6
    emp_id = created["id"]

    # 중복 이름 → 409
    resp = client.post(
        "/api/employees", headers=api_headers, json={"name": "연두개발", "role": "중복"}
    )
    assert resp.status_code == 409

    # 필수값 누락 → 422
    assert client.post("/api/employees", headers=api_headers, json={"name": "", "role": "x"}).status_code == 422
    assert client.post("/api/employees", headers=api_headers, json={"name": "x"}).status_code == 422

    # 수정: 역할/부서/상태
    resp = client.patch(
        f"/api/employees/{emp_id}",
        headers=api_headers,
        json={"role": "개발 총괄", "department": "테크팀", "status": "inactive"},
    )
    assert resp.status_code == 200
    assert resp.json()["role"] == "개발 총괄"
    assert resp.json()["department"] == "테크팀"
    assert resp.json()["status"] == "inactive"

    # 비활성 필터
    resp = client.get("/api/employees?status=active", headers=api_headers)
    assert all(e["status"] == "active" for e in resp.json()["employees"])
    assert len(resp.json()["employees"]) == 5
    resp = client.get("/api/employees?status=inactive", headers=api_headers)
    assert [e["id"] for e in resp.json()["employees"]] == [emp_id]

    # DELETE → 비활성화(소프트 삭제)
    resp = client.delete("/api/employees/1", headers=api_headers)
    assert resp.status_code == 200
    assert resp.json()["employee"]["status"] == "inactive"
    assert client.get("/api/employees/999", headers=api_headers).status_code == 404
    assert client.patch("/api/employees/999", headers=api_headers, json={"role": "x"}).status_code == 404


def test_employee_scales_beyond_ten(client, api_headers):
    """기본 5명에서 10명 이상(총 13명)까지 추가·관리 가능해야 한다."""
    for i in range(1, 9):
        resp = client.post(
            "/api/employees",
            headers=api_headers,
            json={"name": f"연두직원{i}", "role": f"실무 {i}", "department": "확장팀"},
        )
        assert resp.status_code == 201, resp.text
    resp = client.get("/api/employees", headers=api_headers)
    assert resp.json()["count"] == 13
    depts = client.get("/api/employees?department=확장팀", headers=api_headers).json()
    assert depts["count"] == 8

    # 정원 제한은 MAX_EMPLOYEES 로 조절 가능
    import os

    os.environ["MAX_EMPLOYEES"] = "11"
    try:
        resp = client.post(
            "/api/employees", headers=api_headers, json={"name": "연두직원9", "role": "초과"}
        )
        assert resp.status_code == 409
    finally:
        os.environ["MAX_EMPLOYEES"] = "20"


# ---------------------------------------------------------------------------
# 채팅방
# ---------------------------------------------------------------------------


def test_rooms_seed_and_create(client, api_headers):
    resp = client.get("/api/rooms", headers=api_headers)
    assert resp.status_code == 200
    rooms = resp.json()["rooms"]
    assert resp.json()["count"] == 7  # feed 1 + dept 1(제작 파이프라인) + dm 5
    types = [r["type"] for r in rooms]
    assert types.count("feed") == 1
    assert types.count("dept") == 1
    assert types.count("dm") == 5
    feed = next(r for r in rooms if r["type"] == "feed")
    assert feed["name"] == "전사 피드"
    assert len(feed["participants"]) == 5
    assert [p["name"] for p in feed["participants"]] == ["제미나이", "뮤즈 1", "뮤즈 2", "햇살", "와플"]

    dept = next(r for r in rooms if r["type"] == "dept")
    assert dept["name"] == "제작 파이프라인 단톡방"
    assert dept["department"] == "제작 파이프라인"
    assert [p["name"] for p in dept["participants"]] == ["제미나이", "뮤즈 1", "뮤즈 2", "햇살", "와플"]

    # 5명 각자의 1:1 방 시드
    dm_by_emp = {r["employee_id"]: r for r in rooms if r["type"] == "dm"}
    assert [dm_by_emp[eid]["name"] for eid in (1, 2, 3, 4, 5)] == [
        "정호 ↔ 제미나이",
        "정호 ↔ 뮤즈 1",
        "정호 ↔ 뮤즈 2",
        "정호 ↔ 햇살",
        "정호 ↔ 와플",
    ]
    for eid in (1, 2, 3, 4, 5):
        assert dm_by_emp[eid]["participant_ids"] == [eid]
        assert len(dm_by_emp[eid]["participants"]) == 1

    # 회의실 생성
    resp = client.post(
        "/api/rooms",
        headers=api_headers,
        json={
            "type": "meeting",
            "name": "12월 4주 콘텐츠 회의",
            "topic": "블로그·숏폼 주간 기획 확정",
            "participant_ids": [1, 2],
        },
    )
    assert resp.status_code == 201, resp.text
    meeting = resp.json()
    assert meeting["type"] == "meeting"
    assert [p["id"] for p in meeting["participants"]] == [1, 2]
    assert meeting["topic"] == "블로그·숏폼 주간 기획 확정"

    # 회의실 이름/안건 누락 → 400
    assert client.post("/api/rooms", headers=api_headers, json={"type": "meeting"}).status_code == 400
    # 존재하지 않는 참석자 → 400
    assert (
        client.post(
            "/api/rooms",
            headers=api_headers,
            json={"type": "meeting", "name": "x", "participant_ids": [999]},
        ).status_code
        == 400
    )

    # 새 부서 단톡방
    resp = client.post(
        "/api/rooms", headers=api_headers, json={"type": "dept", "department": "영업팀"}
    )
    assert resp.status_code == 201
    assert resp.json()["name"] == "영업팀 단톡방"
    # 중복 부서방 → 409
    assert (
        client.post("/api/rooms", headers=api_headers, json={"type": "dept", "department": "영업팀"}).status_code
        == 409
    )
    assert client.post("/api/rooms", headers=api_headers, json={"type": "dept"}).status_code == 400

    # 1:1 방: 기존 직원 → 이미 있던 방 반환(200), 신규 직원 → 생성(201)
    resp = client.post("/api/rooms", headers=api_headers, json={"type": "dm", "employee_id": 1})
    assert resp.status_code == 200
    assert resp.json()["name"] == "정호 ↔ 제미나이"
    client.post(
        "/api/employees", headers=api_headers, json={"name": "연두개발", "role": "개발", "department": "개발팀"}
    )
    new_emp_id = client.get("/api/employees?department=개발팀", headers=api_headers).json()["employees"][0]["id"]
    resp = client.post("/api/rooms", headers=api_headers, json={"type": "dm", "employee_id": new_emp_id})
    assert resp.status_code == 201
    assert resp.json()["name"] == "정호 ↔ 연두개발"
    assert client.post("/api/rooms", headers=api_headers, json={"type": "dm"}).status_code == 400

    # 전체 피드 중복 생성 → 기존 반환(200)
    resp = client.post("/api/rooms", headers=api_headers, json={"type": "feed"})
    assert resp.status_code == 200
    assert resp.json()["type"] == "feed"

    # 방 상세/수정
    room_id = meeting["id"]
    assert client.get(f"/api/rooms/{room_id}", headers=api_headers).status_code == 200
    assert client.get("/api/rooms/9999", headers=api_headers).status_code == 404
    resp = client.patch(f"/api/rooms/{room_id}", headers=api_headers, json={"status": "closed"})
    assert resp.status_code == 200
    assert resp.json()["status"] == "closed"
    # 종료된 방에는 메시지 전송 불가
    resp = client.post("/api/messages", headers=api_headers, json={"room_id": room_id, "content": "안녕"})
    assert resp.status_code == 409


# ---------------------------------------------------------------------------
# 메시지 & 릴레이: 대표 → 직원 → 답장
# ---------------------------------------------------------------------------


def test_ceo_dm_message_relay_reply_flow(client, api_headers, ceo_headers):
    rooms = client.get("/api/rooms?type=dm", headers=ceo_headers).json()["rooms"]
    dm_planning = next(r for r in rooms if r["employee_id"] == 1)

    # 대표가 1:1 방에서 메시지 전송 → 제미나이 대기열 자동 적재
    resp = client.post(
        "/api/messages",
        headers=ceo_headers,
        json={"room_id": dm_planning["id"], "content": "내일 캐시워크 정답 키워드로 블로그 초안 잡아줘"},
    )
    assert resp.status_code == 201, resp.text
    sent = resp.json()
    assert sent["message"]["sender_type"] == "ceo"
    assert sent["message"]["sender_name"] == "정호 대표"
    assert [(q["employee_id"], q["employee_name"]) for q in sent["queued_for"]] == [(1, "제미나이")]
    queue_id = sent["queued_for"][0]["queue_id"]
    source_msg_id = sent["message"]["id"]

    # 제미나이 대기열 조회
    resp = client.get("/api/relay/pending?employee_id=1", headers=api_headers)
    assert resp.status_code == 200
    pending = resp.json()
    assert pending["count"] == 1
    item = pending["pending"][0]
    assert item["queue_id"] == queue_id
    assert item["message_id"] == source_msg_id
    assert item["room_name"] == dm_planning["name"]
    assert "캐시워크" in item["content"]
    assert item["sender_name"] == "정호 대표"

    # 다른 직원 대기열은 비어 있음
    assert client.get("/api/relay/pending?employee_id=2", headers=api_headers).json()["count"] == 0
    # 없는 직원 → 404
    assert client.get("/api/relay/pending?employee_id=999", headers=api_headers).status_code == 404

    # 다른 직원이 남의 대기열에 답장 → 403
    resp = client.post(
        "/api/relay/reply",
        headers=api_headers,
        json={"employee_id": 2, "queue_id": queue_id, "content": "가로채기"},
    )
    assert resp.status_code == 403

    # 제미나이가 답장
    resp = client.post(
        "/api/relay/reply",
        headers=api_headers,
        json={
            "employee_id": 1,
            "queue_id": queue_id,
            "content": "네! 캐시워크 정답 키워드로 도입부 3문장 초안 먼저 잡아서 공유드릴게요.",
        },
    )
    assert resp.status_code == 201, resp.text
    replied = resp.json()
    assert replied["reply_message"]["sender_type"] == "employee"
    assert replied["reply_message"]["sender_id"] == 1
    assert replied["reply_message"]["sender_name"] == "제미나이"
    assert replied["reply_message"]["parent_id"] == source_msg_id
    assert replied["queue"]["queue_status"] == "replied"
    assert replied["delivered_to"]["name"] == "정호 대표"
    assert replied["incoming_reply_id"] > 0

    # 같은 대기열에 중복 답장 → 409
    resp = client.post(
        "/api/relay/reply", headers=api_headers, json={"employee_id": 1, "queue_id": queue_id, "content": "또"}
    )
    assert resp.status_code == 409

    # queue_id/message_id 없이 답장 → 400
    assert client.post("/api/relay/reply", headers=api_headers, json={"employee_id": 1, "content": "x"}).status_code == 400

    # 대기열에서 사라짐(기본 pending), 전체 조회에서는 replied 로 확인
    assert client.get("/api/relay/pending?employee_id=1", headers=api_headers).json()["count"] == 0
    all_items = client.get("/api/relay/pending?employee_id=1&status=all", headers=api_headers).json()["pending"]
    assert all_items[0]["queue_status"] == "replied"

    # 방 메시지에 원본 + 답장이 순서대로 기록
    resp = client.get(f"/api/rooms/{dm_planning['id']}/messages", headers=ceo_headers)
    assert resp.status_code == 200
    msgs = resp.json()["messages"]
    assert [m["sender_name"] for m in msgs] == ["정호 대표", "제미나이"]
    assert msgs[1]["content"].startswith("네!")

    # after_id 필터
    resp = client.get(f"/api/rooms/{dm_planning['id']}/messages?after_id={source_msg_id}", headers=ceo_headers)
    assert resp.json()["count"] == 1
    assert resp.json()["messages"][0]["sender_name"] == "제미나이"

    # 존재하지 않는 방 메시지 조회 → 404
    assert client.get("/api/rooms/9999/messages", headers=ceo_headers).status_code == 404


# ---------------------------------------------------------------------------
# 메시지 & 릴레이: 직원 → 직원 (멘션, incoming_replies, ack)
# ---------------------------------------------------------------------------


def test_employee_mention_incoming_replies_and_ack(client, api_headers, ceo_headers):
    rooms = client.get("/api/rooms", headers=api_headers).json()["rooms"]
    feed = next(r for r in rooms if r["type"] == "feed")
    dept = next(r for r in rooms if r["type"] == "dept" and r["department"] == "제작 파이프라인")

    # 직원 1(제미나이)이 전사 피드에 "@뮤즈 1" 멘션 → 공백 포함 이름도 해석되어 뮤즈 1(2)에게만 대기열 적재
    resp = client.post(
        "/api/messages",
        headers=api_headers,
        json={
            "room_id": feed["id"],
            "sender_id": 1,
            "content": "@뮤즈 1 이번 주 쇼츠 대본 초안 부탁해요!",
        },
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()
    assert data["message"]["sender_name"] == "제미나이"
    assert data["mention_ids"] == [2]
    assert [q["employee_id"] for q in data["queued_for"]] == [2]
    q_id = data["queued_for"][0]["queue_id"]
    msg_id = data["message"]["id"]

    # 뮤즈 1 대기열에 존재
    pending = client.get("/api/relay/pending?employee_id=2", headers=api_headers).json()["pending"]
    assert len(pending) == 1 and pending[0]["queue_id"] == q_id
    assert pending[0]["sender_name"] == "제미나이"

    # 뮤즈 1이 message_id 로 답장 (queue_id 없이도 가능)
    resp = client.post(
        "/api/relay/reply",
        headers=api_headers,
        json={"employee_id": 2, "message_id": msg_id, "content": "확인했습니다. 1초 훅부터 잡아 대본 초안을 공유할게요."},
    )
    assert resp.status_code == 201, resp.text
    reply_msg_id = resp.json()["reply_message"]["id"]

    # 원 발신자 제미나이의 incoming_replies 에 적재
    resp = client.get("/api/relay/incoming_replies?employee_id=1", headers=api_headers)
    assert resp.status_code == 200
    inbox = resp.json()
    assert inbox["count"] == 1
    item = inbox["replies"][0]
    assert item["from_employee_id"] == 2
    assert item["from_name"] == "뮤즈 1"
    assert item["source_message_id"] == msg_id
    assert item["reply_message_id"] == reply_msg_id
    assert item["status"] == "unread"
    assert item["room_name"] == "전사 피드"
    reply_id = item["id"]

    # 다른 직원(3)은 수신 확인 불가 → 403
    resp = client.post(
        "/api/relay/reply-ack", headers=api_headers, json={"employee_id": 3, "reply_ids": [reply_id]}
    )
    assert resp.status_code == 403

    # 제미나이가 수신 확인
    resp = client.post(
        "/api/relay/reply-ack", headers=api_headers, json={"employee_id": 1, "reply_ids": [reply_id]}
    )
    assert resp.status_code == 200
    assert resp.json()["acked"] == 1
    assert resp.json()["acked_ids"] == [reply_id]

    # unread 0건, acked 1건
    assert client.get("/api/relay/incoming_replies?employee_id=1", headers=api_headers).json()["count"] == 0
    acked = client.get("/api/relay/incoming_replies?employee_id=1&status=acked", headers=api_headers).json()
    assert acked["count"] == 1 and acked["replies"][0]["status"] == "acked"

    # 중복 ack 는 무시(acked=0), 없는 id 는 missing_ids 로
    resp = client.post(
        "/api/relay/reply-ack",
        headers=api_headers,
        json={"employee_id": 1, "reply_ids": [reply_id, 99999]},
    )
    assert resp.status_code == 200
    assert resp.json()["acked"] == 0
    assert resp.json()["missing_ids"] == [99999]

    # ack 대상 없이 호출 → 400
    assert client.post("/api/relay/reply-ack", headers=api_headers, json={"employee_id": 1}).status_code == 400

    # @전체 멘션 → 발신자 제외 전 직원(2,3,4,5) 대기열
    resp = client.post(
        "/api/messages",
        headers=api_headers,
        json={"room_id": feed["id"], "sender_id": 1, "content": "@전체 오늘 오후 3시 주간 회의 시작합니다"},
    )
    assert resp.status_code == 201
    assert resp.json()["mention_all"] is True
    assert sorted(q["employee_id"] for q in resp.json()["queued_for"]) == [2, 3, 4, 5]

    # mentions 배열로 이름 지정 + recipient_ids ("뮤즈 2"=3, 와플=5)
    resp = client.post(
        "/api/messages",
        headers=api_headers,
        json={
            "room_id": feed["id"],
            "sender_id": 1,
            "content": "썸네일 시안 공유합니다",
            "mentions": ["뮤즈 2"],
            "recipient_ids": [5],
        },
    )
    assert resp.status_code == 201
    assert sorted(q["employee_id"] for q in resp.json()["queued_for"]) == [3, 5]

    # 없는 멘션 대상 → 400
    resp = client.post(
        "/api/messages",
        headers=api_headers,
        json={"room_id": feed["id"], "sender_id": 1, "content": "x", "mentions": ["없는직원"]},
    )
    assert resp.status_code == 400

    # 부서 단톡방(제작 파이프라인): 대표가 보내면 활성 직원 5명 전체에게 대기열
    resp = client.post(
        "/api/messages",
        headers=ceo_headers,
        json={"room_id": dept["id"], "content": "이번 주 공정별 목표 공유해 주세요"},
    )
    assert resp.status_code == 201
    assert [q["employee_id"] for q in resp.json()["queued_for"]] == [1, 2, 3, 4, 5]

    # 부서 단톡방: 직원 1이 보내면 본인 제외 같은 부서(2,3,4,5)에게 대기열
    resp = client.post(
        "/api/messages",
        headers=api_headers,
        json={"room_id": dept["id"], "sender_id": 1, "content": "확인했습니다!"},
    )
    assert resp.status_code == 201
    assert [q["employee_id"] for q in resp.json()["queued_for"]] == [2, 3, 4, 5]

    # 전체 피드: 직원 2가 멘션 없이 보내면 본인 제외 모든 활성 직원(1,3,4,5)에게 대기열
    resp = client.post(
        "/api/messages",
        headers=api_headers,
        json={"room_id": feed["id"], "sender_id": 2, "content": "이번 주 대본 작업 일정입니다"},
    )
    assert resp.status_code == 201
    assert sorted(q["employee_id"] for q in resp.json()["queued_for"]) == [1, 3, 4, 5]

    # 총괄 매니저(햇살) 명의 메시지는 매니저 본인(직원 4)을 대기열 대상에서 제외한다
    resp = client.post(
        "/api/messages",
        headers=api_headers,
        json={"room_id": feed["id"], "content": "5인 조직 개편 공지입니다"},
    )
    assert resp.status_code == 201
    assert resp.json()["message"]["sender_type"] == "manager"
    assert resp.json()["message"]["sender_name"] == "햇살"
    assert sorted(q["employee_id"] for q in resp.json()["queued_for"]) == [1, 2, 3, 5]

    # 존재하지 않는 직원 발신 / 비활성 직원 발신 → 400/404
    assert (
        client.post("/api/messages", headers=api_headers, json={"room_id": feed["id"], "sender_id": 999, "content": "x"}).status_code
        == 404
    )
    client.patch("/api/employees/3", headers=api_headers, json={"status": "inactive"})
    assert (
        client.post("/api/messages", headers=api_headers, json={"room_id": feed["id"], "sender_id": 3, "content": "x"}).status_code
        == 400
    )
    # 비활성 직원은 답장 불가
    assert (
        client.post("/api/relay/reply", headers=api_headers, json={"employee_id": 3, "queue_id": q_id, "content": "x"}).status_code
        == 400
    )


# ---------------------------------------------------------------------------
# 공유 지식 CRUD
# ---------------------------------------------------------------------------


def test_knowledge_crud(client, api_headers, ceo_headers):
    resp = client.get("/api/knowledge", headers=api_headers)
    assert resp.status_code == 200
    assert resp.json()["count"] == 4  # 운영 원칙 2 + 업무 가이드 2
    titles = [k["title"] for k in resp.json()["items"]]
    assert "연두네 운영 원칙 요약" in titles
    assert "5단계 공정 파이프라인 5인 조직도" in titles

    # 생성 (대표 토큰 → 작성자 기본값 "정호 대표")
    resp = client.post(
        "/api/knowledge",
        headers=ceo_headers,
        json={
            "category": "업무 가이드",
            "title": "숏폼 제작 체크리스트",
            "content": "1. 훅 3초\n2. 자막 필수\n3. 업로드 전 결재",
        },
    )
    assert resp.status_code == 201, resp.text
    doc = resp.json()
    assert doc["version"] == 1
    assert doc["author"] == "정호 대표"
    doc_id = doc["id"]

    # 생성 (API 키 + author 직접 지정)
    resp = client.post(
        "/api/knowledge",
        headers=api_headers,
        json={"category": "회의록", "title": "12/18 주간 회의", "content": "안건 정리", "author": "제미나이"},
    )
    assert resp.status_code == 201
    assert resp.json()["author"] == "제미나이"

    # 단건 조회 / 카테고리 필터 / 검색
    assert client.get(f"/api/knowledge/{doc_id}", headers=api_headers).status_code == 200
    assert client.get("/api/knowledge/9999", headers=api_headers).status_code == 404
    by_cat = client.get("/api/knowledge?category=업무 가이드", headers=api_headers).json()
    assert by_cat["count"] == 3  # 시드 2건 + 방금 만든 1건
    search = client.get("/api/knowledge?q=숏폼", headers=api_headers).json()
    assert search["count"] == 1 and search["items"][0]["id"] == doc_id

    # 수정 → 버전 증가, updated_at 갱신
    resp = client.put(
        f"/api/knowledge/{doc_id}",
        headers=api_headers,
        json={"content": "1. 훅 3초\n2. 자막 필수\n3. 썸네일 A/B\n4. 업로드 전 결재", "author": "뮤즈 2"},
    )
    assert resp.status_code == 200
    updated = resp.json()
    assert updated["version"] == 2
    assert updated["updated_by"] == "뮤즈 2"
    assert updated["updated_at"] >= doc["updated_at"]
    assert "썸네일" in updated["content"]

    # PATCH 제목만 수정 → 버전 3
    resp = client.patch(f"/api/knowledge/{doc_id}", headers=api_headers, json={"title": "숏폼 제작 체크리스트 v3"})
    assert resp.status_code == 200
    assert resp.json()["version"] == 3
    assert resp.json()["title"] == "숏폼 제작 체크리스트 v3"

    # 삭제
    assert client.delete(f"/api/knowledge/{doc_id}", headers=api_headers).status_code == 200
    assert client.get(f"/api/knowledge/{doc_id}", headers=api_headers).status_code == 404
    assert client.delete(f"/api/knowledge/{doc_id}", headers=api_headers).status_code == 404


# ---------------------------------------------------------------------------
# 전자결재 전체 상태 전이
# ---------------------------------------------------------------------------


def test_approval_full_flow(client, api_headers, ceo_headers):
    # 기안 생성 (직원 1)
    resp = client.post(
        "/api/approvals",
        headers=api_headers,
        json={
            "title": "캐시워크 정답 키워드 블로그 포스팅 발행 건",
            "content": "금일 캐시워크 정답 키워드로 블로그 글 1건 발행하고자 합니다.",
            "category": "콘텐츠 발행",
            "drafter_id": 1,
            "budget": 0,
        },
    )
    assert resp.status_code == 201, resp.text
    ap = resp.json()
    assert ap["status"] == "draft"
    assert ap["status_label"] == "기안"
    assert ap["drafter_name"] == "제미나이"
    assert ap["department"] == "제작 파이프라인"
    assert len(ap["history"]) == 1 and ap["history"][0]["to_status"] == "draft"
    ap_id = ap["id"]

    # 기안에서 바로 최종 승인 시도 → 409
    resp = client.post(f"/api/approvals/{ap_id}/action", headers=ceo_headers, json={"action": "approved"})
    assert resp.status_code == 409

    # 1) 기안 → 팀 합의 (draft → team_review)
    resp = client.post(
        f"/api/approvals/{ap_id}/action",
        headers=api_headers,
        json={"action": "team_review", "actor_name": "제미나이", "comment": "팀 합의 상정합니다."},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "team_review"

    # 2) 팀 합의 → 부서장 승인 (team_review → lead_approved)
    resp = client.post(
        f"/api/approvals/{ap_id}/action",
        headers=api_headers,
        json={"action": "lead_approved", "actor_name": "햇살", "comment": "합의 완료, 승인 요청드립니다."},
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "lead_approved"
    assert resp.json()["can_ceo_decide"] is True

    # 3) API 키로는 최종 결정 불가 → 403
    resp = client.post(
        f"/api/approvals/{ap_id}/action",
        headers=api_headers,
        json={"action": "approved", "comment": "셀프 승인 시도"},
    )
    assert resp.status_code == 403

    # 반려/보류/조건부는 의견 필수 → 400
    for act in ("rejected", "hold", "conditional"):
        resp = client.post(f"/api/approvals/{ap_id}/action", headers=ceo_headers, json={"action": act})
        assert resp.status_code == 400, act

    # 4) 대표 조건부 승인
    resp = client.post(
        f"/api/approvals/{ap_id}/action",
        headers=ceo_headers,
        json={"action": "conditional", "comment": "발행 전 제목 키워드 배치를 한 번 더 검수하고 링크 포함해 주세요."},
    )
    assert resp.status_code == 200, resp.text
    cond = resp.json()
    assert cond["status"] == "conditional"
    assert cond["status_label"] == "조건부 승인"
    assert cond["decided_by"] == "정호 대표"
    assert cond["decided_at"] is not None
    assert "검수" in cond["decision_comment"]

    # 조건부 승인 상태에서 팀 합의로 되돌리기 불가 → 409
    assert (
        client.post(f"/api/approvals/{ap_id}/action", headers=api_headers, json={"action": "team_review"}).status_code
        == 409
    )

    # 5) 조건 이행 후 대표가 최종 승인 (conditional → approved)
    resp = client.post(
        f"/api/approvals/{ap_id}/action",
        headers=ceo_headers,
        json={"action": "approved", "comment": "조건 이행 확인. 발행 승인합니다."},
    )
    assert resp.status_code == 200
    final = resp.json()
    assert final["status"] == "approved"
    assert final["is_final"] is True
    hist_actions = [h["to_status"] for h in final["history"]]
    assert hist_actions == ["draft", "team_review", "lead_approved", "conditional", "approved"]

    # 최종 승인 후에는 어떤 처리도 불가 → 409
    assert (
        client.post(f"/api/approvals/{ap_id}/action", headers=ceo_headers, json={"action": "rejected", "comment": "x"}).status_code
        == 409
    )


def test_approval_hold_reopen_reject_and_direct_approve(client, api_headers, ceo_headers):
    def make_and_to_lead(title: str) -> int:
        r = client.post(
            "/api/approvals",
            headers=api_headers,
            json={"title": title, "content": "내용", "drafter_id": 2, "department": "제작 파이프라인"},
        )
        assert r.status_code == 201
        aid = r.json()["id"]
        assert client.post(f"/api/approvals/{aid}/action", headers=api_headers, json={"action": "submit"}).status_code == 200
        assert (
            client.post(f"/api/approvals/{aid}/action", headers=api_headers, json={"action": "lead_approve"}).status_code
            == 200
        )
        return aid

    # ── 보류 → 재상정 → 반려 흐름 ──
    aid = make_and_to_lead("숏폼 광고 영상 외부 업체 의뢰 건")
    resp = client.post(
        f"/api/approvals/{aid}/action",
        headers=ceo_headers,
        json={"action": "hold", "comment": "견적서 근거 자료가 부족합니다. 보류합니다."},
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "hold"
    assert resp.json()["status_label"] == "보류"

    # 보류 → 팀 합의 재상정 (이전 결정 기록 초기화)
    resp = client.post(
        f"/api/approvals/{aid}/action",
        headers=api_headers,
        json={"action": "team_review", "actor_name": "뮤즈 1", "comment": "견적 비교표 첨부해 재상정합니다."},
    )
    assert resp.status_code == 200
    reopened = resp.json()
    assert reopened["status"] == "team_review"
    assert reopened["decision_comment"] is None
    assert reopened["decided_by"] is None

    assert client.post(f"/api/approvals/{aid}/action", headers=api_headers, json={"action": "lead_approved"}).status_code == 200
    resp = client.post(
        f"/api/approvals/{aid}/action",
        headers=ceo_headers,
        json={"action": "rejected", "comment": "예산 초과로 이번 달은 반려합니다."},
    )
    assert resp.status_code == 200
    rejected = resp.json()
    assert rejected["status"] == "rejected"
    assert rejected["status_label"] == "반려"
    assert rejected["decision_comment"] == "예산 초과로 이번 달은 반려합니다."

    # ── 보류 상태에서 대표가 바로 최종 결정 ──
    aid2 = make_and_to_lead("쇼핑 커넥트 상품 리뷰 이벤트 건")
    assert (
        client.post(f"/api/approvals/{aid2}/action", headers=ceo_headers, json={"action": "hold", "comment": "추가 검토"}).status_code
        == 200
    )
    resp = client.post(
        f"/api/approvals/{aid2}/action",
        headers=ceo_headers,
        json={"action": "approved", "comment": "검토 완료. 그대로 진행하세요."},
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "approved"

    # ── 의견 없이 바로 승인 ──
    aid3 = make_and_to_lead("주간 블로그 키워드 리포트 공유 건")
    resp = client.post(f"/api/approvals/{aid3}/action", headers=ceo_headers, json={"action": "approved"})
    assert resp.status_code == 200
    assert resp.json()["status"] == "approved"

    # ── 목록/상세 조회 및 필터 ──
    resp = client.get("/api/approvals", headers=ceo_headers)
    assert resp.status_code == 200
    assert resp.json()["count"] == 3
    approved_only = client.get("/api/approvals?status=approved", headers=ceo_headers).json()
    assert approved_only["count"] == 2
    rejected_only = client.get("/api/approvals?status=rejected", headers=ceo_headers).json()
    assert rejected_only["count"] == 1
    assert approved_only["status_counts"]["approved"] == 2

    by_drafter = client.get("/api/approvals?drafter_id=2", headers=api_headers).json()
    assert by_drafter["count"] == 3

    detail = client.get(f"/api/approvals/{aid}", headers=ceo_headers)
    assert detail.status_code == 200
    assert detail.json()["history"][-1]["to_status"] == "rejected"
    assert detail.json()["history"][-1]["action"] == "rejected"

    assert client.get("/api/approvals/9999", headers=ceo_headers).status_code == 404
    assert client.post("/api/approvals/9999/action", headers=ceo_headers, json={"action": "approved"}).status_code == 404
