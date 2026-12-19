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
    assert info["max_employees"] >= 10
    assert info["employee_count"] == {"total": 4, "active": 4}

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
    assert [e["name"] for e in employees] == ["연두기획", "연두스튜디오", "연두커머스", "뮤즈"]
    assert [e["department"] for e in employees] == ["기획팀", "제작팀", "커머스팀", "기획팀"]
    assert [e["id"] for e in employees] == [1, 2, 3, 4]
    assert all(e["status"] == "active" for e in employees)
    assert all(e["is_manager"] is False for e in employees)

    # 4번 뮤즈 — 블로그 작성 전담
    muse = employees[3]
    assert muse["role"] == "블로그 작성 전담"
    assert muse["description"] == "블로그 원고 작성, SEO 키워드 배치, 제목·해시태그 다듬기를 담당합니다."
    assert muse["emoji"] == "✍️"
    assert muse["color"] == "#AB47BC"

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
    assert len(resp.json()["employees"]) == 4
    resp = client.get("/api/employees?status=inactive", headers=api_headers)
    assert [e["id"] for e in resp.json()["employees"]] == [emp_id]

    # DELETE → 비활성화(소프트 삭제)
    resp = client.delete("/api/employees/1", headers=api_headers)
    assert resp.status_code == 200
    assert resp.json()["employee"]["status"] == "inactive"
    assert client.get("/api/employees/999", headers=api_headers).status_code == 404
    assert client.patch("/api/employees/999", headers=api_headers, json={"role": "x"}).status_code == 404


def test_employee_scales_beyond_ten(client, api_headers):
    """기본 4명에서 10명 이상(총 12명)까지 추가·관리 가능해야 한다."""
    for i in range(1, 9):
        resp = client.post(
            "/api/employees",
            headers=api_headers,
            json={"name": f"연두직원{i}", "role": f"실무 {i}", "department": "확장팀"},
        )
        assert resp.status_code == 201, resp.text
    resp = client.get("/api/employees", headers=api_headers)
    assert resp.json()["count"] == 12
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
    assert resp.json()["count"] == 8  # feed 1 + dept 3 + dm 4
    types = [r["type"] for r in rooms]
    assert types.count("feed") == 1
    assert types.count("dept") == 3
    assert types.count("dm") == 4
    feed = next(r for r in rooms if r["type"] == "feed")
    assert feed["name"] == "전사 피드"
    assert len(feed["participants"]) == 4

    # 4번 뮤즈 1:1 방 시드
    muse_dm = next(r for r in rooms if r["type"] == "dm" and r["employee_id"] == 4)
    assert muse_dm["name"] == "정호 ↔ 뮤즈"
    assert [p["name"] for p in muse_dm["participants"]] == ["뮤즈"]
    assert muse_dm["participant_ids"] == [4]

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
    assert resp.json()["name"] == "정호 ↔ 연두기획"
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

    # 대표가 1:1 방에서 메시지 전송 → 연두기획 대기열 자동 적재
    resp = client.post(
        "/api/messages",
        headers=ceo_headers,
        json={"room_id": dm_planning["id"], "content": "내일 캐시워크 정답 키워드로 블로그 초안 잡아줘"},
    )
    assert resp.status_code == 201, resp.text
    sent = resp.json()
    assert sent["message"]["sender_type"] == "ceo"
    assert sent["message"]["sender_name"] == "정호 대표"
    assert [(q["employee_id"], q["employee_name"]) for q in sent["queued_for"]] == [(1, "연두기획")]
    queue_id = sent["queued_for"][0]["queue_id"]
    source_msg_id = sent["message"]["id"]

    # 연두기획 대기열 조회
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

    # 연두기획이 답장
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
    assert replied["reply_message"]["sender_name"] == "연두기획"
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
    assert [m["sender_name"] for m in msgs] == ["정호 대표", "연두기획"]
    assert msgs[1]["content"].startswith("네!")

    # after_id 필터
    resp = client.get(f"/api/rooms/{dm_planning['id']}/messages?after_id={source_msg_id}", headers=ceo_headers)
    assert resp.json()["count"] == 1
    assert resp.json()["messages"][0]["sender_name"] == "연두기획"

    # 존재하지 않는 방 메시지 조회 → 404
    assert client.get("/api/rooms/9999/messages", headers=ceo_headers).status_code == 404


# ---------------------------------------------------------------------------
# 메시지 & 릴레이: 직원 → 직원 (멘션, incoming_replies, ack)
# ---------------------------------------------------------------------------


def test_employee_mention_incoming_replies_and_ack(client, api_headers, ceo_headers):
    rooms = client.get("/api/rooms", headers=api_headers).json()["rooms"]
    feed = next(r for r in rooms if r["type"] == "feed")
    dept_planning = next(r for r in rooms if r["type"] == "dept" and r["department"] == "기획팀")

    # 직원 1이 전사 피드에 @연두커머스 멘션 → 연두커머스(3)에게만 대기열 적재
    resp = client.post(
        "/api/messages",
        headers=api_headers,
        json={
            "room_id": feed["id"],
            "sender_id": 1,
            "content": "@연두커머스 이번 주 쇼핑커넥트 인기 상품 리서치 부탁해요!",
        },
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()
    assert data["message"]["sender_name"] == "연두기획"
    assert data["mention_ids"] == [3]
    assert [q["employee_id"] for q in data["queued_for"]] == [3]
    q_id = data["queued_for"][0]["queue_id"]
    msg_id = data["message"]["id"]

    # 연두커머스 대기열에 존재
    pending = client.get("/api/relay/pending?employee_id=3", headers=api_headers).json()["pending"]
    assert len(pending) == 1 and pending[0]["queue_id"] == q_id
    assert pending[0]["sender_name"] == "연두기획"

    # 연두커머스가 message_id 로 답장 (queue_id 없이도 가능)
    resp = client.post(
        "/api/relay/reply",
        headers=api_headers,
        json={"employee_id": 3, "message_id": msg_id, "content": "확인했습니다. 상위 10개 상품 표로 정리해 공유할게요."},
    )
    assert resp.status_code == 201, resp.text
    reply_msg_id = resp.json()["reply_message"]["id"]

    # 원 발신자 연두기획의 incoming_replies 에 적재
    resp = client.get("/api/relay/incoming_replies?employee_id=1", headers=api_headers)
    assert resp.status_code == 200
    inbox = resp.json()
    assert inbox["count"] == 1
    item = inbox["replies"][0]
    assert item["from_employee_id"] == 3
    assert item["from_name"] == "연두커머스"
    assert item["source_message_id"] == msg_id
    assert item["reply_message_id"] == reply_msg_id
    assert item["status"] == "unread"
    assert item["room_name"] == "전사 피드"
    reply_id = item["id"]

    # 다른 직원(2)은 수신 확인 불가 → 403
    resp = client.post(
        "/api/relay/reply-ack", headers=api_headers, json={"employee_id": 2, "reply_ids": [reply_id]}
    )
    assert resp.status_code == 403

    # 연두기획이 수신 확인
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

    # @전체 멘션 → 발신자 제외 전 직원(2,3,4) 대기열
    resp = client.post(
        "/api/messages",
        headers=api_headers,
        json={"room_id": feed["id"], "sender_id": 1, "content": "@전체 오늘 오후 3시 주간 회의 시작합니다"},
    )
    assert resp.status_code == 201
    assert resp.json()["mention_all"] is True
    assert sorted(q["employee_id"] for q in resp.json()["queued_for"]) == [2, 3, 4]

    # mentions 배열로 이름 지정 + recipient_ids
    resp = client.post(
        "/api/messages",
        headers=api_headers,
        json={
            "room_id": feed["id"],
            "sender_id": 1,
            "content": "썸네일 시안 공유합니다",
            "mentions": ["연두스튜디오"],
            "recipient_ids": [3],
        },
    )
    assert resp.status_code == 201
    assert sorted(q["employee_id"] for q in resp.json()["queued_for"]) == [2, 3]

    # 없는 멘션 대상 → 400
    resp = client.post(
        "/api/messages",
        headers=api_headers,
        json={"room_id": feed["id"], "sender_id": 1, "content": "x", "mentions": ["없는직원"]},
    )
    assert resp.status_code == 400

    # 부서 단톡방: 대표가 보내면 해당 부서 활성 직원(연두기획 1, 뮤즈 4)에게 대기열
    resp = client.post(
        "/api/messages",
        headers=ceo_headers,
        json={"room_id": dept_planning["id"], "content": "기획팀 이번 주 목표 공유해 주세요"},
    )
    assert resp.status_code == 201
    assert [q["employee_id"] for q in resp.json()["queued_for"]] == [1, 4]

    # 부서 단톡방: 직원 1이 보내면 본인 제외 같은 부서(뮤즈 4)에게 대기열
    resp = client.post(
        "/api/messages",
        headers=api_headers,
        json={"room_id": dept_planning["id"], "sender_id": 1, "content": "확인했습니다!"},
    )
    assert resp.status_code == 201
    assert [q["employee_id"] for q in resp.json()["queued_for"]] == [4]

    # 전체 피드: 직원 2가 멘션 없이 보내면 본인 제외 모든 활성 직원(1,3,4)에게 대기열
    resp = client.post(
        "/api/messages",
        headers=api_headers,
        json={"room_id": feed["id"], "sender_id": 2, "content": "이번 주 숏폼 업로드 일정입니다"},
    )
    assert resp.status_code == 201
    assert sorted(q["employee_id"] for q in resp.json()["queued_for"]) == [1, 3, 4]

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
    assert resp.json()["count"] == 3
    titles = [k["title"] for k in resp.json()["items"]]
    assert "연두네 운영 원칙 요약" in titles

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
        json={"category": "회의록", "title": "12/18 주간 회의", "content": "안건 정리", "author": "연두기획"},
    )
    assert resp.status_code == 201
    assert resp.json()["author"] == "연두기획"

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
        json={"content": "1. 훅 3초\n2. 자막 필수\n3. 썸네일 A/B\n4. 업로드 전 결재", "author": "연두스튜디오"},
    )
    assert resp.status_code == 200
    updated = resp.json()
    assert updated["version"] == 2
    assert updated["updated_by"] == "연두스튜디오"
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
    assert ap["drafter_name"] == "연두기획"
    assert ap["department"] == "기획팀"
    assert len(ap["history"]) == 1 and ap["history"][0]["to_status"] == "draft"
    ap_id = ap["id"]

    # 기안에서 바로 최종 승인 시도 → 409
    resp = client.post(f"/api/approvals/{ap_id}/action", headers=ceo_headers, json={"action": "approved"})
    assert resp.status_code == 409

    # 1) 기안 → 팀 합의 (draft → team_review)
    resp = client.post(
        f"/api/approvals/{ap_id}/action",
        headers=api_headers,
        json={"action": "team_review", "actor_name": "연두기획", "comment": "팀 합의 상정합니다."},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "team_review"

    # 2) 팀 합의 → 부서장 승인 (team_review → lead_approved)
    resp = client.post(
        f"/api/approvals/{ap_id}/action",
        headers=api_headers,
        json={"action": "lead_approved", "actor_name": "기획팀장", "comment": "합의 완료, 승인 요청드립니다."},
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
            json={"title": title, "content": "내용", "drafter_id": 2, "department": "제작팀"},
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
        json={"action": "team_review", "actor_name": "연두스튜디오", "comment": "견적 비교표 첨부해 재상정합니다."},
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
