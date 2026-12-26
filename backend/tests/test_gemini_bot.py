"""Gemini 실시간 직원 자동 답장 테스트.

실제 Gemini API 는 호출하지 않고 `gemini_bot.call_gemini` / `urllib.request.urlopen` 을 모킹한다.
검증 범위:
- GEMINI_API_KEY 미설정 / GEMINI_AUTO_REPLY=false 시 완전 비활성화
- DM 1명 답장, 부서방 최대 2명 답장, 전사 피드 멘션 없음 → 제미나이 1명만 / 멘션·@전체 → 해당 Gemini 직원
- Gemini 자동 답장은 Gemini 페르소나 3명(제미나이·뮤즈 1·뮤즈 2)에게만 — 실제 피클 비서(햇살·와플)는 절대 사칭하지 않음
- 직원(employee)·시스템(system) 메시지에는 자동 답장하지 않음 (무한 루프 방지)
- 답장 저장 시 messages / relay_queue(replied) / incoming_replies 갱신과 방 메시지 순서
- Gemini 오류(429·타임아웃) 시 서버 응답 정상 + queue row pending 유지
- 프롬프트에 직원 정보·최근 대화(최대 10개)·공유 지식(최대 5건) 포함
- `call_gemini` 요청 형식(x-goog-api-key 헤더, 키는 URL·예외 메시지에 미노출) 및 오류 처리
"""

from __future__ import annotations

import io
import json
import urllib.error

import pytest

import db
import gemini_bot
from conftest import API_KEY


@pytest.fixture()
def enable_bot(monkeypatch):
    """테스트용 Gemini 키를 켜고 자동 답장을 활성화한다 (실제 호출은 각 테스트에서 모킹)."""
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key-not-real")
    monkeypatch.setenv("GEMINI_AUTO_REPLY", "true")
    monkeypatch.delenv("GEMINI_MODEL", raising=False)


def _fake_gemini(calls, reply="네, 확인했습니다. 바로 정리해서 공유드리겠습니다."):
    def fake(system_instruction, user_prompt, **kwargs):
        calls.append({"system": system_instruction, "user": user_prompt, "kwargs": kwargs})
        return reply

    return fake


def _room(client, headers, room_type, **match):
    rooms = client.get(f"/api/rooms?type={room_type}", headers=headers).json()["rooms"]
    for r in rooms:
        if all(r.get(k) == v for k, v in match.items()):
            return r
    raise AssertionError(f"방을 찾지 못했습니다: {room_type} {match}")


def _feed(client, headers):
    return _room(client, headers, "feed")


def _dm(client, headers, employee_id):
    return _room(client, headers, "dm", employee_id=employee_id)


def _dept(client, headers, department):
    return _room(client, headers, "dept", department=department)


# ---------------------------------------------------------------------------
# 상태 / 비활성화
# ---------------------------------------------------------------------------


def test_bot_status_disabled_without_key(client, api_headers, ceo_headers, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("GEMINI_AUTO_REPLY", "true")
    calls: list = []
    monkeypatch.setattr(gemini_bot, "call_gemini", _fake_gemini(calls))

    # 상태 확인은 인증 필요, 키 값은 노출하지 않는다
    assert client.get("/api/bot/status").status_code == 401
    resp = client.get("/api/bot/status", headers=api_headers)
    assert resp.status_code == 200
    assert resp.json() == {
        "enabled": False,
        "model": "gemini-3.5-flash-lite",
        "auto_reply": True,
        "api_key_configured": False,
        "gemini_employees": ["제미나이", "뮤즈 1", "뮤즈 2"],
        "pickle_employees": ["햇살", "와플"],
        "feed_default_replier": "제미나이",
    }

    # 키가 없으면 메시지를 보내도 자동 답장이 없다 (queue 는 pending 유지)
    dm = _dm(client, ceo_headers, 1)
    resp = client.post(
        "/api/messages", headers=ceo_headers, json={"room_id": dm["id"], "content": "안녕하세요"}
    )
    assert resp.status_code == 201, resp.text
    assert calls == []
    msgs = client.get(f"/api/rooms/{dm['id']}/messages", headers=ceo_headers).json()["messages"]
    assert [m["sender_name"] for m in msgs] == ["정호 대표"]
    assert client.get("/api/relay/pending?employee_id=1", headers=api_headers).json()["count"] == 1


def test_bot_disabled_when_auto_reply_false(client, api_headers, ceo_headers, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key-not-real")
    monkeypatch.setenv("GEMINI_AUTO_REPLY", "false")
    calls: list = []
    monkeypatch.setattr(gemini_bot, "call_gemini", _fake_gemini(calls))

    status = client.get("/api/bot/status", headers=api_headers)
    assert status.json()["enabled"] is False
    assert status.json()["api_key_configured"] is True
    assert "test-gemini-key-not-real" not in status.text

    dm = _dm(client, ceo_headers, 2)  # 정호 ↔ 뮤즈 1
    resp = client.post(
        "/api/messages", headers=ceo_headers, json={"room_id": dm["id"], "content": "영상 편집 언제 돼요?"}
    )
    assert resp.status_code == 201
    assert calls == []
    assert client.get("/api/relay/pending?employee_id=2", headers=api_headers).json()["count"] == 1


def test_bot_status_enabled_and_custom_model(client, api_headers, enable_bot, monkeypatch):
    monkeypatch.setenv("GEMINI_MODEL", "gemini-custom-test-model")
    resp = client.get("/api/bot/status", headers=api_headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["enabled"] is True
    assert data["model"] == "gemini-custom-test-model"
    assert "test-gemini-key-not-real" not in resp.text


# ---------------------------------------------------------------------------
# DM / 부서방 / 전사 피드 대상 제어
# ---------------------------------------------------------------------------


def test_dm_auto_reply_creates_employee_message(client, api_headers, ceo_headers, enable_bot, monkeypatch):
    calls: list = []
    reply_text = "네, 대표님. 캐시워크 정답 키워드로 도입부 3문장 초안부터 잡아서 공유드리겠습니다."
    monkeypatch.setattr(gemini_bot, "call_gemini", _fake_gemini(calls, reply_text))

    dm = _dm(client, ceo_headers, 1)  # 정호 ↔ 제미나이 (1단계 리서치)
    resp = client.post(
        "/api/messages",
        headers=ceo_headers,
        json={"room_id": dm["id"], "content": "내일 캐시워크 정답 키워드로 블로그 초안 잡아줘"},
    )
    assert resp.status_code == 201, resp.text
    sent = resp.json()
    source_msg_id = sent["message"]["id"]
    queue_id = sent["queued_for"][0]["queue_id"]
    assert [(q["employee_id"], q["employee_name"]) for q in sent["queued_for"]] == [(1, "제미나이")]

    # 1명만 호출, 프롬프트에 직원 정보·5단계 파이프라인·이전 대화·공유 지식 포함
    assert len(calls) == 1
    system_prompt = calls[0]["system"]
    user_prompt = calls[0]["user"]
    assert "제미나이" in system_prompt
    assert "1단계 · 리서치" in system_prompt
    assert "제작 파이프라인" in system_prompt
    assert "최신 이슈·가격 비교" in system_prompt  # description
    assert "[5단계 공정 파이프라인 5인 조직]" in system_prompt
    assert "1. 1단계 리서치: 제미나이  ← 나" in system_prompt
    assert "실제 피클 비서" in system_prompt
    assert "[내 단계 지침]" in system_prompt
    assert "한국어 존댓말" in system_prompt
    assert "[공유 지식" in system_prompt
    assert "블로그 포스팅 기본 가이드" in system_prompt  # 관련 지식 선별
    assert "정호 대표: 내일 캐시워크 정답 키워드로 블로그 초안 잡아줘" in user_prompt
    assert "제미나이(1단계 · 리서치) 직원으로서 답장하세요" in user_prompt

    # 방에 직원 답장이 저장됨
    msgs = client.get(f"/api/rooms/{dm['id']}/messages", headers=ceo_headers).json()["messages"]
    assert [m["sender_name"] for m in msgs] == ["정호 대표", "제미나이"]
    reply = msgs[1]
    assert reply["sender_type"] == "employee"
    assert reply["sender_id"] == 1
    assert reply["parent_id"] == source_msg_id
    assert reply["content"] == reply_text

    # relay_queue 는 replied 로 갱신, pending 조회에서는 빠짐
    assert client.get("/api/relay/pending?employee_id=1", headers=api_headers).json()["count"] == 0
    all_items = client.get("/api/relay/pending?employee_id=1&status=all", headers=api_headers).json()
    assert all_items["pending"][0]["queue_id"] == queue_id
    assert all_items["pending"][0]["queue_status"] == "replied"

    # incoming_replies 에도 기록 (기존 relay_reply 와 동일한 스키마 호환)
    with db.db_session() as conn:
        rows = conn.execute("SELECT * FROM incoming_replies").fetchall()
    assert len(rows) == 1
    assert rows[0]["from_employee_id"] == 1
    assert rows[0]["from_name"] == "제미나이"
    assert rows[0]["source_message_id"] == source_msg_id
    assert rows[0]["reply_message_id"] == reply["id"]
    assert rows[0]["queue_id"] == queue_id
    assert rows[0]["employee_id"] is None  # 원 발신자가 대표(ceo)
    assert rows[0]["content"] == reply_text


def test_employee_and_system_messages_do_not_trigger_bot(
    client, api_headers, ceo_headers, enable_bot, monkeypatch
):
    calls: list = []
    monkeypatch.setattr(gemini_bot, "call_gemini", _fake_gemini(calls))
    feed = _feed(client, api_headers)

    # 직원 1(제미나이) 이 직원 3(뮤즈 2) 을 멘션 → 대기열은 생기지만 자동 답장 금지 (무한 루프 방지)
    resp = client.post(
        "/api/messages",
        headers=api_headers,
        json={
            "room_id": feed["id"],
            "sender_id": 1,
            "sender_type": "employee",
            "content": "@뮤즈 2 상품 리서치 부탁드려요",
        },
    )
    assert resp.status_code == 201, resp.text
    assert [q["employee_id"] for q in resp.json()["queued_for"]] == [3]
    assert calls == []
    assert client.get("/api/relay/pending?employee_id=3", headers=api_headers).json()["count"] == 1

    # system 발신도 자동 답장 금지
    resp = client.post(
        "/api/messages",
        headers=api_headers,
        json={
            "room_id": feed["id"],
            "sender_type": "system",
            "content": "@제미나이 공지 확인 부탁합니다",
        },
    )
    assert resp.status_code == 201, resp.text
    assert [q["employee_id"] for q in resp.json()["queued_for"]] == [1]
    assert calls == []
    msgs = client.get(f"/api/rooms/{feed['id']}/messages", headers=api_headers).json()["messages"]
    assert [m["sender_type"] for m in msgs] == ["employee", "system"]  # 봇 답장 없음


def test_feed_without_mention_only_gemini_replies(client, api_headers, ceo_headers, enable_bot, monkeypatch):
    calls: list = []
    monkeypatch.setattr(gemini_bot, "call_gemini", _fake_gemini(calls))
    feed = _feed(client, ceo_headers)

    resp = client.post(
        "/api/messages",
        headers=ceo_headers,
        json={"room_id": feed["id"], "content": "다음 주 콘텐츠 계획 공유드립니다. 다들 확인해 주세요."},
    )
    assert resp.status_code == 201, resp.text
    sent = resp.json()
    assert sorted(q["employee_id"] for q in sent["queued_for"]) == [1, 2, 3, 4, 5]
    assert sent["mention_all"] is False

    # 5명 중 1단계 제미나이 1명만 답장
    assert len(calls) == 1
    assert "제미나이" in calls[0]["system"]
    msgs = client.get(f"/api/rooms/{feed['id']}/messages", headers=ceo_headers).json()["messages"]
    assert [m["sender_name"] for m in msgs] == ["정호 대표", "제미나이"]
    assert msgs[1]["sender_id"] == 1

    # 나머지 직원 대기열은 pending 유지
    for emp_id in (2, 3, 4, 5):
        assert client.get(f"/api/relay/pending?employee_id={emp_id}", headers=api_headers).json()["count"] == 1
    assert client.get("/api/relay/pending?employee_id=1", headers=api_headers).json()["count"] == 0


def test_feed_with_mention_replies_only_mentioned(client, api_headers, ceo_headers, enable_bot, monkeypatch):
    calls: list = []
    monkeypatch.setattr(gemini_bot, "call_gemini", _fake_gemini(calls))
    feed = _feed(client, ceo_headers)

    resp = client.post(
        "/api/messages",
        headers=ceo_headers,
        json={"room_id": feed["id"], "content": "@뮤즈 1 인기 상품 리서치 부탁해요"},
    )
    assert resp.status_code == 201, resp.text
    assert [q["employee_id"] for q in resp.json()["queued_for"]] == [2]
    assert len(calls) == 1
    assert "뮤즈 1" in calls[0]["system"]
    assert "제작 파이프라인" in calls[0]["system"]
    msgs = client.get(f"/api/rooms/{feed['id']}/messages", headers=ceo_headers).json()["messages"]
    assert [m["sender_name"] for m in msgs] == ["정호 대표", "뮤즈 1"]
    assert msgs[1]["sender_id"] == 2


def test_feed_mention_all_replies_all_employees(client, api_headers, ceo_headers, enable_bot, monkeypatch):
    calls: list = []
    monkeypatch.setattr(gemini_bot, "call_gemini", _fake_gemini(calls))
    feed = _feed(client, ceo_headers)

    resp = client.post(
        "/api/messages",
        headers=ceo_headers,
        json={"room_id": feed["id"], "content": "@전체 잠깐 모여 주세요. 주간 회의 시작합니다."},
    )
    assert resp.status_code == 201, resp.text
    sent = resp.json()
    assert sent["mention_all"] is True
    assert sorted(q["employee_id"] for q in sent["queued_for"]) == [1, 2, 3, 4, 5]
    # Gemini 자동 답장은 Gemini 페르소나 3명(1·2·3)만 — 실제 피클 비서(4 햇살, 5 와플)는 사칭하지 않는다
    assert len(calls) == 3

    msgs = client.get(f"/api/rooms/{feed['id']}/messages", headers=ceo_headers).json()["messages"]
    replies = [m for m in msgs if m["sender_type"] == "employee"]
    assert sorted(m["sender_id"] for m in replies) == [1, 2, 3]
    assert sorted(m["sender_name"] for m in replies) == ["뮤즈 1", "뮤즈 2", "제미나이"]
    for emp_id in (1, 2, 3):
        assert client.get(f"/api/relay/pending?employee_id={emp_id}", headers=api_headers).json()["count"] == 0
    # 실제 피클 비서(햇살·와플)의 대기열은 pending 으로 남아 직접 처리한다
    for emp_id in (4, 5):
        assert client.get(f"/api/relay/pending?employee_id={emp_id}", headers=api_headers).json()["count"] == 1


def test_manager_message_in_feed_triggers_bot(client, api_headers, enable_bot, monkeypatch):
    """햇살(총괄 매니저, sender_type=manager) 메시지에도 Gemini 직원이 답장한다."""
    calls: list = []
    monkeypatch.setattr(gemini_bot, "call_gemini", _fake_gemini(calls))
    feed = _feed(client, api_headers)

    resp = client.post(
        "/api/messages",
        headers=api_headers,
        json={"room_id": feed["id"], "content": "@뮤즈 1 블로그 원고 초안 진행 상황 알려줘"},
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["message"]["sender_type"] == "manager"
    assert resp.json()["message"]["sender_name"] == "햇살"
    assert [q["employee_id"] for q in resp.json()["queued_for"]] == [2]
    assert len(calls) == 1
    assert "뮤즈 1" in calls[0]["system"]
    msgs = client.get(f"/api/rooms/{feed['id']}/messages", headers=api_headers).json()["messages"]
    assert [m["sender_name"] for m in msgs] == ["햇살", "뮤즈 1"]


def test_manager_post_excludes_self_and_pickle_employees_are_never_impersonated(
    client, api_headers, ceo_headers, enable_bot, monkeypatch
):
    calls: list = []
    monkeypatch.setattr(gemini_bot, "call_gemini", _fake_gemini(calls))
    feed = _feed(client, api_headers)

    # 총괄 매니저(햇살) 명의 공지: 매니저 본인(직원 4)은 대기열에서 빠지고 [1,2,3,5] 에게만 적재된다
    resp = client.post(
        "/api/messages",
        headers=api_headers,
        json={"room_id": feed["id"], "content": "5인 조직 개편 완료 공지입니다."},
    )
    assert resp.status_code == 201, resp.text
    sent = resp.json()
    assert sent["message"]["sender_type"] == "manager"
    assert sent["message"]["sender_name"] == "햇살"
    assert sorted(q["employee_id"] for q in sent["queued_for"]) == [1, 2, 3, 5]
    # 멘션 없는 전사 피드 → 1단계 제미나이 1명만 Gemini 답장
    assert len(calls) == 1
    assert "제미나이" in calls[0]["system"]
    msgs = client.get(f"/api/rooms/{feed['id']}/messages", headers=api_headers).json()["messages"]
    assert [m["sender_name"] for m in msgs] == ["햇살", "제미나이"]
    assert [m for m in msgs if m["sender_id"] in (4, 5)] == []

    # 실제 피클 비서(햇살·와플) 1:1 방에 대표가 메시지를 보내도 Gemini 는 대신 답하지 않는다
    for emp_id, name in ((4, "햇살"), (5, "와플")):
        dm = _dm(client, ceo_headers, emp_id)
        r = client.post(
            "/api/messages",
            headers=ceo_headers,
            json={"room_id": dm["id"], "content": f"{name}, 이번 공정 진행 상황 알려줘"},
        )
        assert r.status_code == 201, r.text
        assert [(q["employee_id"], q["employee_name"]) for q in r.json()["queued_for"]] == [(emp_id, name)]
        assert len(calls) == 1  # Gemini 호출 늘지 않음
        pending = client.get(f"/api/relay/pending?employee_id={emp_id}", headers=api_headers).json()["count"]
        assert pending >= 1
        room_msgs = client.get(f"/api/rooms/{dm['id']}/messages", headers=ceo_headers).json()["messages"]
        assert [m["sender_name"] for m in room_msgs] == ["정호 대표"]

    # @전체 라도 Gemini 페르소나 3명만 답장 — 햇살·와플 이름의 답장은 생기지 않는다
    resp = client.post(
        "/api/messages",
        headers=ceo_headers,
        json={"room_id": feed["id"], "content": "@전체 공정별 현황 공유해 주세요"},
    )
    assert resp.status_code == 201, resp.text
    assert len(calls) == 1 + 3
    feed_msgs = client.get(f"/api/rooms/{feed['id']}/messages", headers=api_headers).json()["messages"]
    employee_replies = [m for m in feed_msgs if m["sender_type"] == "employee"]
    # 앞선 매니저 공지에 대한 제미나이 답장(1) + 이번 @전체에 대한 제미나이·뮤즈 1·뮤즈 2 답장
    assert sorted(m["sender_id"] for m in employee_replies) == [1, 1, 2, 3]
    assert all(m["sender_name"] in ("제미나이", "뮤즈 1", "뮤즈 2") for m in employee_replies)


def test_dept_room_replies_max_two_members(client, api_headers, ceo_headers, enable_bot, monkeypatch):
    calls: list = []
    monkeypatch.setattr(gemini_bot, "call_gemini", _fake_gemini(calls))
    dept = _dept(client, ceo_headers, "제작 파이프라인")  # 5인 전체

    resp = client.post(
        "/api/messages",
        headers=ceo_headers,
        json={"room_id": dept["id"], "content": "이번 주 공정별 목표 공유해 주세요."},
    )
    assert resp.status_code == 201, resp.text
    assert [q["employee_id"] for q in resp.json()["queued_for"]] == [1, 2, 3, 4, 5]
    assert len(calls) == 2  # 대상 직원 중 최대 2명만
    msgs = client.get(f"/api/rooms/{dept['id']}/messages", headers=ceo_headers).json()["messages"]
    assert [m["sender_id"] for m in msgs if m["sender_type"] == "employee"] == [1, 2]

    # 같은 부서에 직원을 한 명 더 추가하면 6명 대기열이지만 여전히 최대 2명까지만 답장
    created = client.post(
        "/api/employees",
        headers=api_headers,
        json={
            "name": "연두에디터",
            "role": "교정·태그 담당",
            "department": "제작 파이프라인",
            "description": "원고 교정과 해시태그 정리를 담당합니다.",
        },
    )
    assert created.status_code == 201, created.text
    new_id = created.json()["id"]

    resp = client.post(
        "/api/messages",
        headers=ceo_headers,
        json={"room_id": dept["id"], "content": "다음 주 포스팅 일정 정리해 주세요."},
    )
    assert resp.status_code == 201, resp.text
    assert [q["employee_id"] for q in resp.json()["queued_for"]] == [1, 2, 3, 4, 5, new_id]
    assert len(calls) == 2 + 2  # 두 번째 메시지에서도 2명만
    msgs = client.get(f"/api/rooms/{dept['id']}/messages", headers=ceo_headers).json()["messages"]
    replies = [m for m in msgs if m["sender_type"] == "employee"]
    assert [m["sender_id"] for m in replies] == [1, 2, 1, 2]
    # 나머지 직원 대기열은 pending 유지 (햇살·와플은 Gemini 가 절대 답하지 않는다)
    for eid, expected in ((3, 2), (4, 2), (5, 2), (new_id, 1)):
        assert client.get(f"/api/relay/pending?employee_id={eid}", headers=api_headers).json()["count"] == expected


# ---------------------------------------------------------------------------
# 오류 안전성
# ---------------------------------------------------------------------------


def test_gemini_error_leaves_queue_pending(client, api_headers, ceo_headers, enable_bot, monkeypatch, caplog):
    def boom(system_instruction, user_prompt, **kwargs):
        raise gemini_bot.GeminiError("Gemini API HTTP 429: quota exceeded")

    monkeypatch.setattr(gemini_bot, "call_gemini", boom)
    dm = _dm(client, ceo_headers, 2)

    with caplog.at_level("WARNING", logger="yeondune.gemini_bot"):
        resp = client.post(
            "/api/messages", headers=ceo_headers, json={"room_id": dm["id"], "content": "썸네일 시안 부탁해요"}
        )
    # 서버는 정상 응답, queue row 는 pending 유지, 방에는 대표 메시지만
    assert resp.status_code == 201, resp.text
    msgs = client.get(f"/api/rooms/{dm['id']}/messages", headers=ceo_headers).json()["messages"]
    assert [m["sender_name"] for m in msgs] == ["정호 대표"]
    assert client.get("/api/relay/pending?employee_id=2", headers=api_headers).json()["count"] == 1
    assert any("Gemini 자동 답장 실패" in r.message for r in caplog.records)


def test_timeout_error_is_swallowed(client, api_headers, ceo_headers, enable_bot, monkeypatch):
    def timeout(system_instruction, user_prompt, **kwargs):
        raise TimeoutError("timed out")

    monkeypatch.setattr(gemini_bot, "call_gemini", timeout)
    dm = _dm(client, ceo_headers, 3)  # 정호 ↔ 뮤즈 2
    resp = client.post(
        "/api/messages", headers=ceo_headers, json={"room_id": dm["id"], "content": "리서치 진행 상황 알려줘"}
    )
    assert resp.status_code == 201
    assert client.get("/api/relay/pending?employee_id=3", headers=api_headers).json()["count"] == 1


def test_already_replied_queue_is_not_overwritten(client, api_headers, ceo_headers, enable_bot, monkeypatch):
    """외부 직원 AI 가 먼저 답장(replied)한 대기열은 Gemini 가 덮어쓰지 않는다."""
    dm = _dm(client, ceo_headers, 1)

    # 봇 비활성 상태에서 메시지 전송 → 대기열만 생성
    monkeypatch.setenv("GEMINI_AUTO_REPLY", "false")
    resp = client.post(
        "/api/messages", headers=ceo_headers, json={"room_id": dm["id"], "content": "초안 부탁해요"}
    )
    assert resp.status_code == 201
    sent = resp.json()
    queue_id = sent["queued_for"][0]["queue_id"]

    # 외부 직원 AI 가 먼저 답장
    replied = client.post(
        "/api/relay/reply",
        headers=api_headers,
        json={"employee_id": 1, "queue_id": queue_id, "content": "네, 외부 AI 가 먼저 답장했습니다."},
    )
    assert replied.status_code == 201, replied.text

    # 이제 봇을 켜고 같은 작업을 직접 실행해도 replied 항목은 건너뜀
    monkeypatch.setenv("GEMINI_AUTO_REPLY", "true")
    calls: list = []
    monkeypatch.setattr(gemini_bot, "call_gemini", _fake_gemini(calls, "늦게 도착한 Gemini 답장"))
    results = gemini_bot.process_message(
        sent["message"]["id"], dm["id"], sent["queued_for"], [], False
    )
    assert results == []
    assert calls == []
    msgs = client.get(f"/api/rooms/{dm['id']}/messages", headers=ceo_headers).json()["messages"]
    assert [m["sender_name"] for m in msgs] == ["정호 대표", "제미나이"]
    assert msgs[1]["content"] == "네, 외부 AI 가 먼저 답장했습니다."


def test_process_message_noop_when_disabled(client, ceo_headers, api_headers, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("GEMINI_AUTO_REPLY", "true")
    dm = _dm(client, ceo_headers, 1)
    resp = client.post(
        "/api/messages", headers=ceo_headers, json={"room_id": dm["id"], "content": "테스트"}
    )
    sent = resp.json()
    assert gemini_bot.process_message(sent["message"]["id"], dm["id"], sent["queued_for"], [], False) == []


# ---------------------------------------------------------------------------
# 프롬프트 구성 (최근 대화 10개 / 공유 지식 5건)
# ---------------------------------------------------------------------------


def test_prompt_limits_history_to_10_and_knowledge_to_5(client, api_headers, ceo_headers, enable_bot, monkeypatch):
    dm = _dm(client, ceo_headers, 1)

    # 봇을 잠시 끄고 과거 메시지 12개 적재
    monkeypatch.setenv("GEMINI_AUTO_REPLY", "false")
    for i in range(1, 13):
        r = client.post(
            "/api/messages",
            headers=ceo_headers,
            json={"room_id": dm["id"], "content": f"과거메시지{i:02d}"},
        )
        assert r.status_code == 201

    # 공유 지식이 5건을 넘도록 추가 (기존 4건 + 4건 = 8건)
    for i in range(1, 5):
        r = client.post(
            "/api/knowledge",
            headers=ceo_headers,
            json={
                "category": "테스트",
                "title": f"블로그 키워드 노트 {i}",
                "content": f"블로그 키워드와 초안 작성에 관한 추가 메모 {i}입니다.",
            },
        )
        assert r.status_code == 201

    # 이제 봇을 켜고 새 메시지 전송
    monkeypatch.setenv("GEMINI_AUTO_REPLY", "true")
    calls: list = []
    monkeypatch.setattr(gemini_bot, "call_gemini", _fake_gemini(calls))
    resp = client.post(
        "/api/messages",
        headers=ceo_headers,
        json={"room_id": dm["id"], "content": "현재질문: 블로그 키워드 초안 어떻게 잡을까요?"},
    )
    assert resp.status_code == 201
    assert len(calls) == 1
    user_prompt = calls[0]["user"]
    system_prompt = calls[0]["system"]

    # 최근 대화 섹션에는 바로 이전 10개(과거메시지03~12)만 포함
    history_section = user_prompt.split("[답장할 메시지]")[0]
    assert "과거메시지01" not in history_section
    assert "과거메시지02" not in history_section
    assert "과거메시지03" in history_section
    assert "과거메시지12" in history_section
    history_lines = [ln for ln in history_section.splitlines() if ln.startswith("정호 대표:")]
    assert len(history_lines) == 10
    assert "현재질문: 블로그 키워드 초안 어떻게 잡을까요?" in user_prompt.split("[답장할 메시지]")[-1]

    # 공유 지식은 최대 5건
    knowledge_lines = [ln for ln in system_prompt.splitlines() if ln[:3].strip().rstrip(".").isdigit() and ". (" in ln]
    assert 1 <= len(knowledge_lines) <= 5


def test_select_relevant_knowledge_limits_to_5(client):
    with db.db_session() as conn:
        for i in range(1, 8):
            conn.execute(
                """INSERT INTO knowledge (category, title, content, author, version, created_at, updated_at, updated_by)
                   VALUES ('테스트', ?, ?, 'test', 1, '2026-12-20T00:00:00Z', ?, 'test')""",
                (f"로그인 비밀번호 재설정 안내 {i}", f"로그인 비밀번호 재설정 방법 메모 {i}", f"2026-12-20T00:00:{i:02d}Z"),
            )
        picked = gemini_bot.select_relevant_knowledge(conn, "로그인 비밀번호 재설정", limit=5)
    assert len(picked) == 5
    assert all("로그인" in item["title"] for item in picked)


# ---------------------------------------------------------------------------
# call_gemini 요청 형식 / 오류 처리 (urlopen 모킹)
# ---------------------------------------------------------------------------


class _FakeResponse:
    def __init__(self, payload: dict):
        self.status = 200
        self._body = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_call_gemini_request_shape_and_parsing(monkeypatch):
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["request"] = request
        captured["timeout"] = timeout
        return _FakeResponse(
            {
                "candidates": [
                    {"content": {"parts": [{"text": "안녕하세요. 제미나이입니다. 바로 정리해 드릴게요."}]}}
                ],
                "modelVersion": "gemini-3.5-flash-lite",
            }
        )

    monkeypatch.setattr(gemini_bot.urllib.request, "urlopen", fake_urlopen)

    text = gemini_bot.call_gemini(
        "시스템 지시", "사용자 메시지", model="gemini-3.5-flash-lite", api_key="secret-test-key"
    )
    assert text == "안녕하세요. 제미나이입니다. 바로 정리해 드릴게요."

    req = captured["request"]
    assert req.full_url == (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        "gemini-3.5-flash-lite:generateContent"
    )
    assert "secret-test-key" not in req.full_url  # 키는 URL 에 넣지 않는다
    headers = {k.lower(): v for k, v in req.header_items()}
    assert headers.get("x-goog-api-key") == "secret-test-key"
    assert headers.get("content-type") == "application/json"
    assert captured["timeout"] == gemini_bot.REQUEST_TIMEOUT_SECONDS

    body = json.loads(req.data.decode("utf-8"))
    assert body["systemInstruction"]["parts"][0]["text"] == "시스템 지시"
    assert body["contents"] == [{"role": "user", "parts": [{"text": "사용자 메시지"}]}]
    assert body["generationConfig"]["maxOutputTokens"] == gemini_bot.MAX_OUTPUT_TOKENS


def test_call_gemini_http_error_and_network_error(monkeypatch):
    def http_429(request, timeout=None):
        raise urllib.error.HTTPError(
            request.full_url,
            429,
            "Too Many Requests",
            hdrs=None,
            fp=io.BytesIO(b'{"error":{"code":429,"message":"Resource exhausted"}}'),
        )

    monkeypatch.setattr(gemini_bot.urllib.request, "urlopen", http_429)
    with pytest.raises(gemini_bot.GeminiError) as exc_info:
        gemini_bot.call_gemini("sys", "user", model="gemini-3.5-flash-lite", api_key="secret-test-key")
    message = str(exc_info.value)
    assert "HTTP 429" in message
    assert "Resource exhausted" in message
    assert "secret-test-key" not in message

    def network_down(request, timeout=None):
        raise urllib.error.URLError("timed out")

    monkeypatch.setattr(gemini_bot.urllib.request, "urlopen", network_down)
    with pytest.raises(gemini_bot.GeminiError) as exc_info:
        gemini_bot.call_gemini("sys", "user", model="gemini-3.5-flash-lite", api_key="secret-test-key")
    assert "연결 실패" in str(exc_info.value)
    assert "secret-test-key" not in str(exc_info.value)


def test_call_gemini_empty_response_raises(monkeypatch):
    def empty(request, timeout=None):
        return _FakeResponse({"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": []}}]})

    monkeypatch.setattr(gemini_bot.urllib.request, "urlopen", empty)
    with pytest.raises(gemini_bot.GeminiError) as exc_info:
        gemini_bot.call_gemini("sys", "user", model="gemini-3.5-flash-lite", api_key="secret-test-key")
    assert "비어 있습니다" in str(exc_info.value)


def test_call_gemini_requires_key(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(gemini_bot.GeminiError) as exc_info:
        gemini_bot.call_gemini("sys", "user")
    assert "GEMINI_API_KEY" in str(exc_info.value)


def test_call_gemini_strips_models_prefix_in_model_name(monkeypatch):
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        return _FakeResponse({"candidates": [{"content": {"parts": [{"text": "ok"}]}}]})

    monkeypatch.setattr(gemini_bot.urllib.request, "urlopen", fake_urlopen)
    gemini_bot.call_gemini("sys", "user", model="models/gemini-3.1-flash-lite", api_key="k")
    assert captured["url"].endswith("/models/gemini-3.1-flash-lite:generateContent")
