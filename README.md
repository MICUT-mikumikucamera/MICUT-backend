# MICUT-backend

미컷 앱 연결 백엔드 (FastAPI). 사진 접수, 상태 조회, 재시도, discard API를 제공해요.

- **데모 전용 GPU 서버리스**: [Runpod 설정·백엔드 연결·데모 켜기/끄기](docs/GPU_DEPLOYMENT.md). Render는 `AI_EXECUTION_MODE=serverless`로 실행하고, `AI_DEMO_UNTIL`까지 새 AI 요청을 받아요. GPU 작업자는 요청이 없으면 0개로 줄어들어요.

- API 명세: [docs/API.md](docs/API.md)
- 데이터 계약: [contracts/](contracts/) (작업 상태, 응답 예시, 에러 코드)

## 공유 서버

`main` 브랜치가 Render 무료 플랜에 올라가 있어요. 설치 없이 바로 쓸 수 있어요.

- 서버 주소: https://micut-backend.onrender.com
- Swagger: https://micut-backend.onrender.com/docs

무료 플랜이라 15분 동안 요청이 없으면 잠들고, 깨어나는 데 약 1분 걸려요. 시연 전에 `/health`를 한 번 열어 두세요.

**저장 위치:** 아래 환경 변수가 있으면 작업 기록은 Supabase PostgreSQL에, 사진은 Supabase Storage에 저장돼서 서버가 재시작돼도 남아요. 없으면 서버 디스크(SQLite, 폴더)에 저장되고, 재시작하면 초기화돼요. 항목은 [.env.example](.env.example)에 있어요.

| 환경 변수 | 내용 |
| --- | --- |
| `DATABASE_URL` | Supabase Session pooler 연결 문자열 |
| `SUPABASE_URL`, `SUPABASE_KEY` | Supabase 프로젝트 주소와 service_role 키 (서버 전용, 앱에 넣지 않기) |
| `SUPABASE_BUCKET` | Storage 공개 버킷 이름 (기본 `micut`) |
| `GOOGLE_CLIENT_ID` | 구글 로그인 토큰을 검증할 Web OAuth 클라이언트 ID (앱의 `serverClientId`와 같은 값) |

## 처음 한 번: 설치

Python 3.13이 필요해요. PowerShell에서 저장소 폴더로 이동한 뒤 실행해요.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## 서버 실행

새 터미널을 열 때마다 가상환경부터 켜요. 프롬프트 앞에 `(.venv)`가 보이면 켜진 상태예요.

```powershell
.\.venv\Scripts\Activate.ps1
```

**내 PC에서만 개발할 때** (코드를 저장하면 자동 재시작)

```powershell
fastapi dev main.py
```

- Swagger: http://127.0.0.1:8000/docs
- 서버 확인: http://127.0.0.1:8000/health

**폰이나 다른 PC에서 접속할 때** (같은 와이파이)

```powershell
fastapi run main.py
```

- `ipconfig`의 IPv4 주소로 접속해요. 예: `http://192.168.0.10:8000/docs`
- 처음 실행할 때 Windows 방화벽 창이 뜨면 "개인 네트워크" 허용을 눌러요.
- 서버를 켠 PC가 꺼지면 다른 사람도 접속할 수 없어요.

**Flutter 앱을 서버에 연결할 때** (MICUT-frontend 폴더에서)

```bash
flutter run --dart-define=API_BASE_URL=https://micut-backend.onrender.com
```

- `API_BASE_URL`이 없으면 앱은 서버 없이 가짜 응답으로 동작해요.
- 브라우저(`flutter run -d chrome`)에서도 접속할 수 있어요 (서버가 CORS를 허용).
- 폰 앱은 기본적으로 HTTPS 서버만 접속해요. 내 PC 서버(`http://192.168.0.10:8000`, Android 에뮬레이터는 `http://10.0.2.2:8000`)에 붙이려면 FE에서 개발용 HTTP 허용 설정이 필요해요.

## 확인

### 촬영 시 GPU 예열

앱의 촬영 화면에서 `POST /api/v1/ai/warmup`을 호출하면 사진 작업과 별도로 GPU와 모델을
미리 준비합니다. 기존 `X-Device-Id` 또는 로그인 인증을 사용하며, `AI_EXECUTION_MODE=serverless`와
`AI_DEMO_UNTIL` 설정을 그대로 따릅니다. 데모 OFF이면 `503 DEMO_CLOSED`입니다.
앱 시작·복귀 시의 `/health` 호출만으로는 GPU가 켜지지 않습니다.

예열은 DB의 `ai_warmup_state` 한 행으로 전역 중복을 방지하고 최소 60초 간격으로 제한합니다.
테이블은 시작 시 자동 생성하고 RLS를 활성화하므로 기존과 동일하게 테이블 소유자 또는
BYPASSRLS 서버 계정이 필요합니다. 사진 작업이 대기·실행 중이면 예열을 생략합니다.
예열 요청은 최대 180초의 유효 기간과 60초의 실행 제한을 가지며 자동 재시도하지 않습니다.
꺼진 GPU를 깨우기 위해 일반 우선순위를 사용하며, 데모 종료까지 10초 미만이면 제출하지 않습니다.
사진·결과·AI 작업 레코드는 만들지 않습니다. GPU 이미지의 예열 handler를 먼저 배포한 후 이 API와 앱을 배포합니다.

Runpod Min 0 / Max 1 / 유휴 120초를 유지합니다. 촬영을 취소해도 시작된 GPU의 초기화·예열·유휴 비용은
발생할 수 있습니다. 이는 촬영·사진 선택 시간과 GPU 기동을 겹치는 개선이며 GPU 배정 시간을 없애지는 않습니다.

```powershell
python test_flow.py
```

접수 → 처리 → 재시도 → discard 흐름을 임시 폴더에서 확인하고, 통과하면 `ok`를 출력해요.

## 데이터

| 위치 | 내용 |
| --- | --- |
| `micut.db` | 작업 기록 (SQLite) |
| `uploads/` | 원본 사진. 처리가 끝나면 삭제돼요 |
| `results/` | 결과 이미지 |

셋 다 Git에 올라가지 않아요. 서버를 끄고 지우면 초기화돼요.

## 파일 구성

| 파일 | 역할 |
| --- | --- |
| `main.py` | 서버 시작점. 라우터, 에러 처리, 이미지 경로 등록 |
| `routers/jobs.py` | 작업 API 4개 (접수, 조회, 재시도, discard) |
| `schemas.py` | 작업(Job) 응답 모양 |
| `store.py` | 작업 기록 저장 (Supabase PostgreSQL, 없으면 SQLite) |
| `files.py` | 사진 저장 (Supabase Storage, 없으면 `uploads/`·`results/` 폴더) |
| `errors.py` | 모든 실패 응답을 `contracts/error_codes.json` 모양으로 통일 |
| `fake_ai.py` | AI v1 사람 인식·합성·다시 뽑기 실행 및 결과 저장 |
| `worker.py` | 공유 DB 대기열에서 AI 작업을 가져오는 GPU 작업자 |
| `ai_dispatch.py` | 로컬 실행과 별도 GPU 작업자 실행 전환 |
| `serverless_dispatch.py` | 접수한 작업을 Runpod에 전달하고 재시작·GPU 실패를 복구 |
| `serverless_handler.py` | Runpod 요청 하나당 정확히 해당 AI 작업 한 개 실행 |
