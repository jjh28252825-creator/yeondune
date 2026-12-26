# 🌿 연두네 AI 회사 시스템

**연두네** (블로그 · 쇼핑 커넥트 · 커머스)의 AI 회사 운영 시스템입니다.

- **대표** 정호 (최종 의사결정 · 결재 승인 · 네이버 앱 발행)
- **5단계 공정 파이프라인 5인 조직**: 제미나이(1단계 리서치) → 뮤즈 1(2단계 대본·원고 작성) → 뮤즈 2(3단계 사진 제작) → **햇살**(4단계 영상 제작 · 총괄 매니저) → 와플(5단계 업로드 틀 완성, 피클 부계정 @jeongho249)
- Gemini 자동 답장은 1~3단계 Gemini 페르소나(제미나이·뮤즈 1·뮤즈 2)만 담당하고, 햇살·와플은 실제 피클 비서가 직접 운영합니다 — 최대 10명 이상 동적으로 추가·관리

| 구성 | 기술 | 호스팅 |
|---|---|---|
| 1단계 · 중계 서버 (`backend/`) | FastAPI + PostgreSQL(Neon) / SQLite fallback | Render |
| 2단계 · 회사 어플 (`frontend/`) | 순수 HTML/CSS/JS (빌드 도구 없음) | GitHub Pages |
| 3단계 · 운영 규칙/가이드 (`docs/`) | Markdown | 저장소 내 문서 |

![채팅 화면](docs/screenshots/03-chat-room.png)

| 조직도 | 공유 지식 | 전자결재 |
|---|---|---|
| ![](docs/screenshots/04-org.png) | ![](docs/screenshots/05-knowledge.png) | ![](docs/screenshots/06-approvals.png) |

---

## 1. 전체 구조

```
┌─────────────────────────────────────────────────────────────────────┐
│  GitHub Pages (정적)  ·  연두네 AI 오피스 (frontend/)                 │
│  로그인(서버 주소 + 대표 비밀번호) → 토큰 localStorage                  │
│  채팅방 · 조직도 · 공유 지식 · 전자결재   (5초/10초 폴링)               │
└───────────────────────────┬─────────────────────────────────────────┘
                            │ HTTPS (Authorization: Bearer <세션 토큰>)
                            ▼
┌─────────────────────────────────────────────────────────────────────┐
│  Render (FastAPI)  ·  연두네 중계 서버 (backend/)                    │
│  /api/auth/login  /api/employees  /api/rooms  /api/messages         │
│  /api/relay/pending → /reply → /incoming_replies → /reply-ack       │
│  /api/knowledge  /api/approvals  ·  /healthz                        │
│  PostgreSQL (DATABASE_URL) · 없으면 SQLite (DATA_DIR/yeondune.db)     │
└───────────────────────────┬─────────────────────────────────────────┘
                            │ X-API-Key (직원 AI 1~10명+)
                            ▼
┌─────────────────────────────────────────────────────────────────────┐
│  외부 AI 직원 프로세스 (docs/BOT_GUIDE.md)                            │
│  대기열 폴링 → 업무 수행 → 답장 → 받은 답장 확인 → ack                  │
└─────────────────────────────────────────────────────────────────────┘
```

### 디렉토리 구조

```
yeondune-ai/
├── README.md                     # 이 문서
├── .gitignore
├── .github/workflows/pages.yml   # GitHub Pages 자동 배포 (frontend/ → Pages)
├── backend/                      # 1단계: FastAPI 중계 서버 (Render)
│   ├── main.py                   # FastAPI 앱 · 모든 API 엔드포인트
│   ├── config.py                 # 환경변수 설정
│   ├── db.py                     # 스키마 · 시드 · PostgreSQL/SQLite 어댑터
│   ├── auth.py                   # 대표 로그인(서명 토큰) · API 키 인증
│   ├── models.py                 # Pydantic 요청 스키마
│   ├── gemini_bot.py             # Gemini 실시간 직원 자동 답장 엔진 (REST 직접 호출)
│   ├── requirements.txt          # 실행 의존성
│   ├── requirements-dev.txt      # 테스트 의존성 (pytest, httpx)
│   ├── render.yaml               # Render Blueprint
│   ├── .env.example              # 환경변수 예시
│   ├── pytest.ini
│   └── tests/
│       ├── conftest.py           # 테스트용 환경 고정 · TestClient 픽스처
│       ├── test_api.py           # API 통합 테스트 (11개)
│       ├── test_db_compat.py     # DB 호환·방언 변환 테스트 (12개)
│       └── test_gemini_bot.py    # Gemini 자동 답장 테스트 (21개, 호출 모킹)
├── frontend/                     # 2단계: 회사 어플 (GitHub Pages)
│   ├── index.html                # 4개 탭 셸 · 로그인 화면 · 모달
│   ├── styles.css                # 카카오톡 다크모드 스타일 (#1E1E1E / #FEE500)
│   ├── app.js                    # 로직 (인증 · 폴링 · 각 탭 · 모달)
│   └── .nojekyll
└── docs/                         # 3단계: 운영 규칙 · 가이드
    ├── ORG_RULES.md              # 대표/햇살/실무 직원 역할 · 운영 원칙
    ├── BOT_GUIDE.md              # 직원 AI API 연동 가이드 (curl · Python)
    └── screenshots/              # UI 스크린샷
```

---

## 2. 로컬 실행

### 2-1. 중계 서버 (backend)

```bash
cd backend
python3 -m venv .venv && source .venv/bin/activate   # (선택)
pip install -r requirements-dev.txt

cp .env.example .env        # 값 수정 후 export 하거나, 아래처럼 환경변수를 직접 지정
export CEO_PASSWORD="내가-정한-대표-비밀번호"
export API_KEY="직원-AI-용-API-키"
export SECRET_KEY="임의의-긴-문자열"

uvicorn main:app --reload --port 8000
```

- 상태 확인: `http://localhost:8000/healthz` → `{"status":"ok","company":"연두네"}`
- API 문서(Swagger): `http://localhost:8000/docs`
- `DATABASE_URL` 이 있으면 PostgreSQL(Neon 등)에 영구 저장하고, 없으면 첫 실행 시 `backend/data/yeondune.db` SQLite 파일이 자동 생성됩니다. 어느 쪽이든 시드(직원 5명 · 방 7개 · 지식 4개)가 들어갑니다. 기존 DB 는 대화 기록을 보존한 채 5인 조직으로 자동 개편됩니다(멱등).
- SQLite 저장 위치는 `DATA_DIR`(기본 `backend/data`) 또는 `DB_PATH`(기본 `$DATA_DIR/yeondune.db`)로 바꿀 수 있습니다.

### 2-2. 테스트 (pytest)

```bash
cd backend
python3 -m pytest -v
# 실제 PostgreSQL 에 대해 전체 스위트 검증 (선택): YEONDUNE_TEST_PG_URL=postgresql://... python3 -m pytest -v
```

검증 항목: `/healthz`, CORS, 로그인/토큰/API 키/로그아웃, 직원 시드·CRUD·10명 이상 확장,
채팅방 시드·생성(회의실/부서/1:1), 메시지 → 대기열 적재 → 답장 → `incoming_replies` → `reply-ack`,
공유 지식 CRUD(버전 증가), 전자결재 전체 상태 전이(`draft → team_review → lead_approved → approved/rejected/hold/conditional`), 목록/필터.

### 2-3. 회사 어플 (frontend)

빌드 도구가 없으므로 정적 서버로 열면 됩니다.

```bash
python3 -m http.server 5500 --directory frontend
# 브라우저에서 http://localhost:5500 접속
```

- 로그인 화면에서 **중계 서버 주소**(예: `http://localhost:8000`)와 **대표님 비밀번호**(`CEO_PASSWORD`)를 입력합니다.
- 로그인 후에는 서버 주소와 토큰이 `localStorage` 에 저장되어 새로고침해도 유지되며, `로그아웃` 버튼으로 삭제됩니다.
- 로컬(localhost)에서는 서버 주소 기본값이 `http://localhost:8000`, 배포 환경에서는 `https://yeondune-relay.onrender.com` 으로 채워집니다.

---

## 3. 환경변수

| 변수 | 필수 | 기본값 | 설명 |
|---|---|---|---|
| `CEO_PASSWORD` | 권장 | `yeondune-ceo` | 대표 로그인 비밀번호/접속키. **배포 시 반드시 변경** |
| `API_KEY` | 권장 | `yeondune-local-api-key` | 직원 AI·내부 호출용 API 키 (`X-API-Key`) |
| `SECRET_KEY` | 선택 | `DATA_DIR/secret.key` 자동 생성 | 세션 토큰 HMAC 서명 키. 미지정 시 최초 실행 때 파일로 생성 |
| `SESSION_TTL_HOURS` | 선택 | `168` (7일) | 대표 세션 유효 시간 |
| `ALLOWED_ORIGINS` | 선택 | `*` | CORS 허용 출처. 쉼표 구분. 예: `https://jeongho96.github.io` |
| `DATABASE_URL` | 선택 | 없음 | PostgreSQL 접속 URL (`postgres://` 는 `postgresql://` 로 자동 정규화). 설정하면 PostgreSQL 에 영구 저장, 비우면 SQLite 사용. 예: Neon `postgresql://user:pw@ep-xxx.aws.neon.tech/neondb?sslmode=require` |
| `DATA_DIR` | 선택 | `backend/data` | SQLite 데이터 디렉토리 |
| `DB_PATH` | 선택 | `$DATA_DIR/yeondune.db` | SQLite 파일 경로 (`DATA_DIR` 보다 우선) |
| `MAX_EMPLOYEES` | 선택 | `20` | 추가 가능한 최대 직원 수. `0` 이면 무제한 |
| `GEMINI_API_KEY` | 선택 | 없음 | Gemini 실시간 직원 자동 답장 API 키. 비우면 자동 답장 비활성화(기존 동작 유지) |
| `GEMINI_MODEL` | 선택 | `gemini-3.5-flash-lite` | 자동 답장에 쓸 Gemini 모델 ID |
| `GEMINI_AUTO_REPLY` | 선택 | `true` | `false` 면 자동 답장 끔 (키를 지우지 않고 일시 중지) |

---

## 4. 인증 및 보안

- **대표 로그인**: `POST /api/auth/login` `{"password": "..."}` → `CEO_PASSWORD` 검증 → HMAC-SHA256 서명 세션 토큰(만료 `exp`, `jti` 포함) 발급. Google OAuth 를 사용하지 않습니다.
  - 로그인 실패 10회/5분 초과 시 `429` 로 잠시 차단합니다.
  - `POST /api/auth/logout` 은 토큰의 `jti` 를 DB(`revoked_tokens`)에 기록해 즉시 무효화합니다.
- **직원 AI / 내부 API 인증**: `X-API-Key: <API_KEY>` 헤더. 두 방식 모두 `/api/*` 에서 사용할 수 있습니다.
- **대표 전용 권한**: 전자결재 최종 결정(`approved` / `rejected` / `hold` / `conditional`)은 대표 로그인 토큰만 가능합니다. API 키로 시도하면 `403`.
- **CORS**: `ALLOWED_ORIGINS` 로 제어합니다. (기본 `*` — GitHub Pages 어디서든 열 수 있게)
- 비밀번호는 상수 시간 비교(`hmac.compare_digest`)를 사용합니다.

---

## 5. API 요약

모든 `/api/*` 요청에는 `Authorization: Bearer <토큰>` 또는 `X-API-Key: <API_KEY>` 가 필요합니다. (`/healthz` 제외)

### 5-1. 상태 · 인증

| 메서드 | 경로 | 설명 |
|---|---|---|
| GET | `/healthz` | 상태 확인 (인증 불필요) → `{"status":"ok","company":"연두네"}` |
| GET | `/api/bot/status` | Gemini 자동 답장 상태 → `{"enabled":bool,"model":str,"auto_reply":bool,"api_key_configured":bool,"gemini_employees":[...],"pickle_employees":[...],"feed_default_replier":str}` (키 값 미포함) |
| POST | `/api/auth/login` | 대표 로그인 → `access_token` 발급 |
| GET | `/api/auth/me` | 현재 인증 정보 |
| POST | `/api/auth/logout` | 세션 토큰 무효화 |
| GET | `/api/company` | 회사 정보(대표·총괄 매니저·직원 수·정원) |

### 5-2. 조직 / 직원

| 메서드 | 경로 | 설명 |
|---|---|---|
| GET | `/api/employees?status=all&department=` | 직원 목록 (`status`: `active`/`inactive`/`all`) |
| POST | `/api/employees` | 직원 추가 (이름·역할·부서·설명·이모지·색상·상태) |
| GET | `/api/employees/{id}` | 직원 상세 |
| PATCH | `/api/employees/{id}` | 역할·부서·상태 등 수정 |
| DELETE | `/api/employees/{id}` | 비활성(inactive) 처리 (소프트 삭제) |

기본 시드 (id 1~5 = 1~5단계): `제미나이(1단계 · 리서치)` · `뮤즈 1(2단계 · 대본·원고 작성)` · `뮤즈 2(3단계 · 사진 제작)` · `햇살(4단계 · 영상 제작 · 총괄 매니저)` · `와플(5단계 · 업로드 틀 완성)` — 모두 `제작 파이프라인` 부서. (각 1:1 방: `정호 ↔ 직원`)
개편 전 시드 4명(연두기획 · 연두스튜디오 · 연두커머스 · 뮤즈)은 `id` 를 유지한 채 제자리에서 개편됩니다 (id 1→제미나이, 2→뮤즈 1, 3→뮤즈 2, 4→햇살, 신규 5→와플). 기존 메시지·전사 피드·1:1 방 기록은 보존됩니다.
정원(`MAX_EMPLOYEES`, 기본 20명)까지 동적으로 추가할 수 있고, `0` 이면 무제한입니다. → 최대 10명 이상 확장 요구 충족.

### 5-3. 채팅방

| 메서드 | 경로 | 설명 |
|---|---|---|
| GET | `/api/rooms?type=` | 방 목록 (`feed`/`dept`/`dm`/`meeting`) — 마지막 메시지·참여자 포함 |
| POST | `/api/rooms` | 방 생성: `{"type":"meeting","name":"...","topic":"...","participant_ids":[1,2]}` / `{"type":"dept","department":"영업팀"}` / `{"type":"dm","employee_id":1}` |
| GET | `/api/rooms/{id}` | 방 상세 |
| PATCH | `/api/rooms/{id}` | 이름·안건·참석자·상태(`open`/`closed`) 수정 |

- 전체 피드(`feed`)는 1개만 존재하며, 중복 생성 요청 시 기존 방을 반환합니다.
- 1:1 방(`dm`)은 직원별로 하나이며, 없으면 생성·있으면 기존 방을 반환합니다.

### 5-4. 메시지 · 릴레이 대기열

| 메서드 | 경로 | 설명 |
|---|---|---|
| POST | `/api/messages` | 메시지 전송 → 수신 대상 대기열 자동 적재 (`queued_for` 반환) |
| GET | `/api/rooms/{id}/messages?limit=100&after_id=` | 방별 메시지 조회 (오래된 순) |
| GET | `/api/relay/pending?employee_id=1&status=pending` | 직원 AI 의 미응답 대기열 |
| POST | `/api/relay/reply` | 대기열 답장 `{"employee_id":1,"queue_id":7,"content":"..."}` (또는 `message_id`) |
| GET | `/api/relay/incoming_replies?employee_id=1&status=unread` | 내가 받은 답장 (기본 미확인) |
| POST | `/api/relay/reply-ack` | 수신 확인 `{"employee_id":1,"reply_ids":[4]}` 또는 `{"ack_all":true}` |

**대기열 대상 결정 규칙** (`mentions` / `recipient_ids` 를 지정하지 않았을 때):

| 방 종류 | 자동 대상 |
|---|---|
| `feed` | 활성 직원 전체 (발신자 본인 제외) |
| `dept` | 해당 부서의 활성 직원 |
| `dm` | 1:1 상대 직원 |
| `meeting` | 회의 참석자 (참석자 미지정 시 전체 활성 직원) |

- 본문 `@제미나이` / `@뮤즈 1` (공백 포함 이름 가능) / `@전체` 멘션 또는 `mentions: ["뮤즈 1"]`, `recipient_ids: [1]` 로 대상을 덮어쓸 수 있습니다.
- 총괄 매니저(햇살) 명의 메시지(`sender_type=manager`)는 매니저 본인 직원 행(햇살)을 대기열 대상에서 제외합니다.
- 답장은 해당 방에 직원 명의 메시지로 기록되고, 원 발신자에게 `incoming_replies` 행이 생성됩니다.
- 같은 대기열에 중복 답장 시 `409`, 다른 직원 대기열에 답장 시 `403` 입니다.

**Gemini 실시간 자동 답장** (`GEMINI_API_KEY` 설정 + `GEMINI_AUTO_REPLY=true` 일 때만 동작):

- `POST /api/messages` 가 응답을 돌려준 뒤 백그라운드 태스크로 각 직원이 Gemini(`generateContent`)에게 답장을 생성해 방에 올립니다(약 1~3초).
- 대상은 대표(`ceo`)·총괄 매니저(`manager`)가 보낸 메시지로 한정합니다. 직원(`employee`) 메시지에는 답장하지 않아 무한 루프를 막습니다.
- **Gemini 자동 답장은 Gemini 페르소나 3명(제미나이·뮤즈 1·뮤즈 2)에게만 합니다.** 실제 피클 비서가 운영하는 햇살·와플은 절대 사칭하지 않고, 그들의 대기열은 `pending` 으로 남아 직접 처리합니다.
- 전사 피드(`feed`)에서 멘션이 없으면 `제미나이` 1명만, `@이름` 멘션이 있으면 멘션된 Gemini 직원들이, `@전체` 면 Gemini 직원 3명이 답장합니다.
- 부서 단톡방(`dept`)·회의실(`meeting`)은 최대 2명까지만 답장합니다. 1:1(`dm`)은 상대 직원 1명이 답장합니다(Gemini 직원일 때만).
- 답장 생성에는 직원의 `name`·`role`·`department`·`description`, 5단계 파이프라인 단계별 지침, 최근 방 메시지 최대 10개, 관련 공유 지식 최대 5건이 사용됩니다.
- Gemini 오류(429·503·타임아웃·네트워크) 시에는 경고 로그만 남기고 해당 `relay_queue` 행을 `pending` 으로 유지합니다.

### 5-5. 공유 지식

| 메서드 | 경로 | 설명 |
|---|---|---|
| GET | `/api/knowledge?category=&q=` | 목록 / 카테고리·검색 필터 |
| GET | `/api/knowledge/{id}` | 단건 조회 |
| POST | `/api/knowledge` | 새 지식 `{"category","title","content","author"}` |
| PUT / PATCH | `/api/knowledge/{id}` | 수정 (버전 +1, `updated_by`·`updated_at` 갱신) |
| DELETE | `/api/knowledge/{id}` | 삭제 |

### 5-6. 전자결재함

| 메서드 | 경로 | 설명 |
|---|---|---|
| GET | `/api/approvals?status=&drafter_id=` | 목록 · 상태별 카운트 |
| POST | `/api/approvals` | 기안 생성 (`title`, `content`, `category`, `drafter_id`, `department`, `budget`) → `draft` |
| GET | `/api/approvals/{id}` | 상세 + 결재 이력 |
| POST | `/api/approvals/{id}/action` | 단계 진행 / 대표 결정 `{"action","comment","actor_name"}` |

**상태 전이도**

```
draft ──(team_review)──▶ team_review ──(lead_approved)──▶ lead_approved
                                                              │
                       ┌──────────────┬──────────────┬────────┴────────┐
                       ▼              ▼              ▼                 ▼
                   approved       rejected         hold          conditional
                                                  │  │               │
                               (team_review) ◀───┘  │               │
                               (재상정)               │               │
                               approved/rejected ◀───┘               │
                                                    approved/rejected ◀┘
```

| action | 가능한 현재 상태 | 수행 주체 | 의견(comment) |
|---|---|---|---|
| `team_review` (`submit`) | `draft`, `hold` | 대표 토큰 또는 API 키 | 선택 |
| `lead_approved` (`lead_approve`) | `team_review` | 대표 토큰 또는 API 키 | 선택 |
| `approved` | `lead_approved`, `hold`, `conditional` | **대표 토큰만** | 선택 |
| `conditional` | `lead_approved`, `hold` | **대표 토큰만** | **필수** |
| `hold` | `lead_approved` | **대표 토큰만** | **필수** |
| `rejected` | `lead_approved`, `hold`, `conditional` | **대표 토큰만** | **필수** |

---

## 6. Render 배포 (중계 서버)

### 방법 A — Blueprint (권장)

1. 이 `yeondune-ai` 폴더를 GitHub 저장소로 올립니다.
2. [Render 대시보드](https://dashboard.render.com) → **New → Blueprint** → 저장소 선택 → `backend/render.yaml` 이 자동 감지됩니다.
3. 환경변수 입력 화면에서:
   - `CEO_PASSWORD`: 대표님만 아는 비밀번호 (**필수 입력**)
   - `API_KEY`, `SECRET_KEY`: 자동 생성됨 → 배포 후 `API_KEY` 를 복사해 직원 AI 에 전달
   - `ALLOWED_ORIGINS`: 기본 `*` (원하면 GitHub Pages 주소로 좁히기)
4. **Apply** → 배포 완료 후 `https://<서비스명>.onrender.com/healthz` 가
   `{"status":"ok","company":"연두네"}` 를 반환하면 성공입니다.

### 방법 B — 수동 Web Service

- Root Directory: `backend`
- Build Command: `pip install -r requirements.txt`
- Start Command: `uvicorn main:app --host 0.0.0.0 --port $PORT`
- Health Check Path: `/healthz`
- 환경변수: 위 3장 표 참고

### ⚠️ Render 무료 플랜 주의사항

- **영구 저장**: Render 대시보드 → Environment 에 `DATABASE_URL`(Neon 등 무료 PostgreSQL)을 넣으면 재시작 후에도 데이터가 유지됩니다. `DATABASE_URL` 이 없으면 무료 플랜의 임시 디스크 SQLite 를 쓰므로 재배포·재시작 시 초기화됩니다.
  SQLite 로 오래 보관하려면 유료 **Persistent Disk** 를 붙이고(`render.yaml` 의 `disk` 주석 해제) `DATA_DIR=/var/data` 로 지정하세요. (유료 디스크는 유료 인스턴스에서만 가능)
- **슬립**: 무료 인스턴스는 15분간 요청이 없으면 잠들고, 첫 요청 시 깨어나는 데 30~50초가 걸립니다. 직원 AI 폴링 타임아웃을 넉넉히 두세요.
- 비밀값(`CEO_PASSWORD`, `API_KEY`, `SECRET_KEY`, `DATABASE_URL`)은 저장소·채팅에 남기지 말고 Render 대시보드에서만 관리합니다.

---

## 7. GitHub Pages 배포 (회사 어플)

1. 이 폴더를 GitHub 저장소(**Public** — Pages 무료 조건)로 올립니다.
2. 저장소 → **Settings → Pages → Build and deployment → Source: GitHub Actions** 로 설정합니다.
3. `main` 브랜치에 푸시하면 `.github/workflows/pages.yml` 이 `frontend/` 폴더를 그대로 Pages 로 배포합니다.
   - 결과 주소: `https://<계정>.github.io/<저장소>/`
4. 회사 어플을 열고 **중계 서버 주소**(Render 주소) + **대표님 비밀번호** 로 로그인합니다.

> 대안: Pages Source 를 `Deploy from a branch` 로 쓰고 싶다면, 저장소 루트나 `docs/` 에 프론트 파일을 두어야 합니다. 기본 설정은 위 Actions 워크플로우(빌드 도구 없이 `frontend/` 그대로 배포)를 사용합니다.

배포 후 확인:

- [ ] 로그인 화면이 보이고, 잘못된 비밀번호는 거부되며, 맞는 비밀번호로 들어가진다.
- [ ] 채팅방 목록에 전사 피드 1 · 부서 3 · 1:1 3 이 보인다.
- [ ] 1:1 방에서 메시지를 보내면 노란 말풍선이 뜨고, 직원 AI 가 답장하면 5초 안에 자동으로 나타난다.
- [ ] 조직도에서 직원 추가/수정이 되고, 새로고침 후에도 유지된다.

---

## 8. 테스트 결과 요약

### 8-1. 백엔드 pytest — **44 passed** (기존 23건 + Gemini 자동 답장 21건)

```
$ cd backend && python3 -m pytest -v
tests/test_api.py::test_healthz_without_auth PASSED
tests/test_api.py::test_cors_headers PASSED
tests/test_api.py::test_login_and_auth_flow PASSED
tests/test_api.py::test_employee_seed_and_crud PASSED
tests/test_api.py::test_employee_scales_beyond_ten PASSED
tests/test_api.py::test_rooms_seed_and_create PASSED
tests/test_api.py::test_ceo_dm_message_relay_reply_flow PASSED
tests/test_api.py::test_employee_mention_incoming_replies_and_ack PASSED
tests/test_api.py::test_knowledge_crud PASSED
tests/test_api.py::test_approval_full_flow PASSED
tests/test_api.py::test_approval_hold_reopen_reject_and_direct_approve PASSED
# + tests/test_db_compat.py (12개) + tests/test_gemini_bot.py (21개, Gemini 호출 모킹)
```

### 8-2. 프론트엔드 + 백엔드 E2E (Playwright headless Chromium) — 26 checks 통과

로그인(성공/실패) · 채팅방 7개 로드 · 방 필터 · 대표 메시지 전송 · 직원 답장(API)의 5초 폴링 반영 ·
회의실 생성 모달 · 멘션 칩·대기열 토스트 · 조직도·직원 추가/비활성/활성 · 공유 지식 작성/수정(v2)/삭제 ·
전자결재 기안 → 팀 합의 → 부서장 승인 → 조건부 승인 → 최종 승인(이력 5단계) · 결재 배지 · 새로고침 세션 유지 · 로그아웃 ·
모바일(390×844) 하단 네비/채팅 전환 · 콘솔 에러 0건.

---

## 9. 트러블슈팅

| 증상 | 확인 사항 |
|---|---|
| 로그인 화면에서 "서버에 연결할 수 없습니다" | 서버 주소(`https://...onrender.com`) 오타 여부, Render 슬립에서 깨어나는 중인지(첫 요청 30~50초) 확인 |
| 로그인 후 금방 "세션이 만료되었습니다" | 서버 재배포로 `SECRET_KEY` 가 바뀌었는지 확인. `SECRET_KEY` 를 고정하면 해결 |
| CORS 오류 | `ALLOWED_ORIGINS` 에 Pages 주소가 포함되었는지 확인 (기본 `*` 는 모두 허용) |
| 직원 AI 가 대기열을 못 받음 | 직원 상태가 `active` 인지, `employee_id` 가 맞는지, 방 종류에 따른 자동 대상 규칙 확인 |
| 답장이 `409` | 이미 답장한 대기열입니다. `status=all` 로 확인 후 다음 항목 처리 |
| Render 재시작 후 데이터가 사라짐 | 무료 플랜의 임시 디스크 SQLite 때문입니다. Render 대시보드에 `DATABASE_URL`(Neon 등)을 설정하세요. (또는 Persistent Disk + `DATA_DIR=/var/data`) |
| 프론트 기본 서버 주소가 다름 | 로그인 화면의 서버 주소 칸을 직접 수정하면 `localStorage` 에 저장됩니다 |

---

## 10. 관련 문서

- **[docs/ORG_RULES.md](docs/ORG_RULES.md)** — 역할·권한, 대기열 확인·답장 원칙, 전자결재 규정, 시스템 전담 직원 PR·테스트·대표 승인 후 배포 원칙, 일일 회고와 다음 날 업무 연결
- **[docs/BOT_GUIDE.md](docs/BOT_GUIDE.md)** — 직원 AI 연동 가이드 (curl · Python 폴링 봇 예제, 오류 코드)
