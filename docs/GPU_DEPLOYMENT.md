# 데모 전용 Runpod Serverless 운영

## 현재 구성

앱 → Render FastAPI → PostgreSQL 작업 대기열 → Runpod Serverless → Supabase Storage.

- 브랜치: `gpu-worker`. AI 소스는 `micut` 저장소 `main`의 `3987ea4d2ea96673eb18006aa3ba78782e1138a6`이다.
- Endpoint: `micut-demo-ai` / `i2ao99il0bhi7w`, Queue 방식.
- Template: `micut-ai-serverless-v1` / `ta7s8wapbo`.
- GPU: RTX 4090 24GB (`ADA_24`), 1개/worker, EU-RO-1, CUDA 12.8 이상.
- 기본 설정: active/min 0, max 1, idle timeout 30초, 초기화 제한 900초, 요청 실행 제한 930초, FlashBoot ON.
- 운영 연결 전에는 max 0으로 잠근다. 데모 때 max 1로 바꿔도 min은 0으로 유지한다.
- 지속 저장 공간: `micut-ai-workspace` / `loq6cfb3un`, 50GB. 모델과 다시 뽑기 캐시는 worker가 교체되어도 유지한다.
- 기존 Pod `c0gphknmrb4tjv`는 정지 상태를 유지한다. Serverless와 동시에 시작하지 않는다.

운영 Render·Supabase는 팀원 소유다. 아래 환경 변수 적용과 실제 앱 검증 전까지 운영 연결 완료로 간주하지 않는다.

## 팀원이 한 번 적용할 설정

1. 이 브랜치를 검토하여 기존 Render 백엔드에 배포한다. 앱의 API 주소와 기존 로그인 설정은 그대로 사용한다.
2. Render의 기존 `DATABASE_URL`, `SUPABASE_URL`, `SUPABASE_KEY`, `SUPABASE_BUCKET`을 유지하고 다음을 추가한다.

```dotenv
AI_EXECUTION_MODE=serverless
RUNPOD_ENDPOINT_ID=i2ao99il0bhi7w
RUNPOD_API_KEY=<해당 endpoint 호출 권한의 Runpod API key>
AI_DEMO_UNTIL=
AI_TIMEOUT_SECONDS=900
```

3. Runpod endpoint의 환경 변수에 동일한 운영 `DATABASE_URL`, `SUPABASE_URL`, `SUPABASE_KEY`, `SUPABASE_BUCKET`을 설정한다. `AI_TIMEOUT_SECONDS=900`, `PYTHONUNBUFFERED=1`도 유지한다. `MICUT_DEPLOYMENT_CHECK`는 삭제하거나 `0`으로 둔다. Runpod에는 `RUNPOD_API_KEY`를 복사하지 않는다.
4. Runpod API key는 계정 관리자가 생성하여 Render의 비밀 환경 변수에만 입력한다. 키·DB 비밀번호·service_role 값을 Git/문서/채팅에 넣지 않는다. 가능하면 Runpod Secrets로 DB/Storage 값을 참조한다.
5. DB 계정은 `ai_tasks`, `ai_deliveries` 생성·접근 권한이 있는 서버 계정이어야 한다. 앱의 anon key가 아니다. 두 테이블은 자동 생성하고 RLS를 활성화한다.

Runpod MCP 로그인은 관리 도구 인증이며 Render에서 사용할 API key를 대신하지 않는다.

## 데모 시작과 종료

1. Runpod endpoint의 max workers를 **1**, min workers를 **0**으로 설정한다.
2. Render의 `AI_DEMO_UNTIL`을 실제 데모 종료 시각으로 설정하고 배포한다. 형식 예: `2026-12-10T18:00:00+09:00` (예시 날짜를 그대로 쓰지 말 것).
3. 발표 전에 실제 촬영 원본으로 업로드 → 사람 선택 → 합성 → 다시 뽑기를 한 번 확인한다. 첫 요청은 환경 복원·모델 로딩 때문에 수 분 걸릴 수 있다.
4. 종료 시각이 지나면 새 업로드·인물 선택·다시 뽑기는 `503 DEMO_CLOSED`로 거절된다. 기존 결과·컬렉션 조회는 가능하다. 이미 실행 중인 작업은 제한 시간 안에서 마무리한다.
5. 일찍 종료하려면 `AI_DEMO_UNTIL`을 비우고 Render에 적용한다. Runpod의 실행 중/대기 작업이 끝나고 실행 중 worker가 0인지 확인한 뒤 max도 **0**으로 잠근다. 진행 중에 강제로 max 0으로 바꾸면 작업이 중단될 수 있다.

빈 종료 시각은 항상 OFF이다. min 1은 상시 GPU 과금이므로 평소에는 사용하지 않는다. 브라우저를 닫는 것만으로 데모가 꺼지지는 않는다.

## 비용

2026-12-03 카탈로그 기준 RTX 4090 Serverless는 **$1.34/시간**을 실행 시간에 따라 과금한다. 초기화·작업·유휴 종료 대기 시간도 포함한다. active/min 0이고 worker가 없으면 GPU 실행 요금이 발생하지 않는다.

50GB 네트워크 볼륨은 **약 $3.50/월**이 계속 발생한다. worker 실행 중 컨테이너 디스크 비용은 별도다. 모델·캐시를 지우지 않고 데모를 반복하는 구성으로, 완전한 월 $0 구성은 아니다. max 1은 동시 실행 수 제한이며 총 지출 한도는 아니다.

Runpod Workers 목록의 `Idle`은 이미 중지된 비과금 준비 상태다. 목록 항목 수 자체가 GPU 실행 수는 아니다. `Running`이 0인지 확인한다. 30초 idle timeout 동안에는 아직 `Running`으로 표시되고 과금된다. [Worker 상태 정의](https://docs.runpod.io/serverless/workers/overview)

## 실행 환경과 복원

실제 배포는 공식 `runpod/pytorch:1.0.2-cu1281-torch280-ubuntu2404` 이미지와 기존 볼륨에 저장한 실행 환경을 사용한다. Docker 이미지 빌드/레지스트리 업로드는 이번 배포 경로에 포함되지 않는다.

- 시작 명령: `/bin/bash /runpod-volume/MICUT-serverless/deploy/serverless_start.sh`
- 소스: `/runpod-volume/MICUT-serverless`
- 런타임: `/runpod-volume/micut/runtime-serverless-v2-cuda12.tar.gz`를 worker 로컬 `/opt/micut-runtime`으로 복원.
- SDK: `runpod==2.4.1`.
- 런타임 archive SHA-256: `f989c35cf7b3fb078c0d6b4771980ae475e25f2bedaea981bfc9304e2bca9c2e`. 볼륨의 `micut/runtime-serverless-v2-cuda12.sha256`에도 기록했다. 이전 archive는 롤백용으로 보존한다.
- AI·모델·캐시: `/runpod-volume/micut`; 기존 절대 경로 호환을 위해 `/workspace/micut`으로 연결.
- 임시 파일: `/tmp/micut-jobs`, 각 작업 뒤 정리.
- 별도 SSH/Jupyter·공개 포트·상주 GPU DB 폴링 프로세스를 실행하지 않는다.

새 볼륨에서 재현할 때는 기존 `bootstrap_runpod.py`로 AI 환경을 준비한 뒤 소스를 `MICUT-serverless`에 배치하고 `bash deploy/prepare_serverless_runtime.sh /workspace /workspace/MICUT-serverless`를 실행한다. 이미 존재하는 버전의 archive는 덮어쓰지 않는다.

네트워크 볼륨은 EU-RO-1에 있으므로 endpoint도 해당 리전을 사용한다. 그 리전에 GPU 재고가 없으면 요청이 대기할 수 있다. FlashBoot는 초기화를 줄이는 최적화이며 GPU 확보나 즉시 응답을 보장하지 않는다.

재빌드 대안은 `deploy/Dockerfile.gpu`의 `serverless` target이다. private AI bundle을 `deploy/micut-ai.bundle`에 준비한 후 Linux amd64로 빌드하여 사용 권한이 있는 레지스트리에 올린다. 이 Docker 경로는 아직 이미지 빌드/실행 미검증이다. 기존 Pod/Compose가 필요할 때는 `runtime` target과 `worker.py`를 사용한다.

## 전달 보장과 실패 처리

- 작업 상태와 `ai_tasks`를 같은 트랜잭션에 저장한다. API 재시작 후에도 전달할 작업이 남는다.
- Render의 dispatcher가 Runpod `/run`을 호출하여 GPU를 깨운다. GPU에서 DB만 폴링하는 구조로는 scale-to-zero에서 깨어날 수 없다.
- `ai_deliveries`에 Runpod request ID를 기록한다. 여러 Render 프로세스의 전달은 DB 잠금으로 직렬화한다.
- handler는 `job_id + attempt + kind`가 정확히 같은 작업만 가져간다. 중복·이전 시도 요청이 새 작업을 실행하지 않는다.
- 접수 HTTP 응답이 유실되면 유료 요청을 무한 재전송하지 않고 해당 작업을 재시도 가능한 실패로 처리한다.
- Runpod 실패/취소 및 작업자 lease 만료를 감지한다. 다시 뽑기 실패 시 앞선 성공 이미지를 보존한다.
- Runpod 요청에는 작업 식별자만 포함한다. 사진·키는 queue payload에 넣지 않는다. GPU 작업자가 공유 DB와 Storage에서 읽고 쓴다.
- AI 캐시는 `job_id` namespace를 사용한다. 최대 worker 1로 운영하고, 여러 worker로 확대하기 전 공유 캐시 쓰기 동시성을 검증한다.

## 검증과 남은 운영 확인

로컬 검증:

```bash
python test_flow.py
python test_worker.py
python test_serverless.py
```

테스트는 임시 DB/파일 저장소를 사용한다. `MICUT_TEST_DATABASE_URL`을 별도의 로컬 PostgreSQL `micut_test_*` DB로 설정하면 동일한 대기열 검사를 PostgreSQL에서도 실행한다. 테스트는 그 DB의 테스트 테이블을 비우므로 운영 DB에 연결하지 않는다.

`deploy/serverless_smoke.py`는 명시적으로 켠 배포 시험에서만 실행하며, 운영 DB/Storage 변수가 있으면 실행을 거부한다. 실제 AI와 동일한 handler를 사용하지만 독립 SQLite와 볼륨의 시험 이미지 저장소를 사용하므로 운영 Supabase 검증을 대신하지 않는다.

### 2026-12-03 KST 검증 결과

- 기존 API 회귀 검사 통과. SQLite: 작업자 11개 + 서버리스 12개 통과, PostgreSQL 전용 1개 제외. 독립 PostgreSQL 16 UTF-8: 작업자 11개 + 서버리스 13개 전부 통과. 빠른 worker가 전달 트랜잭션보다 먼저 도착하는 경우도 검증했다.
- Runpod 실제 AI 요청 3건 모두 `COMPLETED`; AI 호출을 대체하지 않았다.

| 작업 | Runpod request ID | 대기/준비 | 실행 | 결과 |
| --- | --- | --- | --- | --- |
| 사람 인식 | `64675224-0b69-4573-9514-14577daed069-u1` | 102.525초 | 12.025초 | `awaiting_person`, p0 감지 |
| 합성 | `f93b2d4c-4789-4ff7-8ac0-2d569688564b-u1` | 0.161초 | 111.256초 | `done`, PNG 563,419바이트 |
| scale-to-zero 후 다시 뽑기 | `b456856a-647a-4b21-87d0-ef5c129eae5b-u2` | 103.275초 | 16.001초 | `done`, PNG 567,849바이트, wave 카드 |

첫 worker `p74uovzxn8jutu`가 합성한 뒤 실행 중 worker 0을 확인했다. 다시 뽑기는 다른 worker `69dzjx524ziabp`가 기존 볼륨의 후보·기하 캐시를 사용해 완료했다. 최초 결과 SHA-256은 `633079a695b628a1e279f8237797a458428b4716f319c56a5a23d8c22ea989c8`, 다시 뽑기 결과는 `d8a723cdd17ca311905589ffa61755a19ec15b49311d7e886032686fc6a356b4`이다.

시험 자료는 볼륨의 `micut/serverless-check/`에 보존했다. 결과 확인 후 endpoint의 시험 환경 변수를 제거하고 min/max 0으로 잠갔다. **운영 Render·Supabase 연결과 실제 앱 전체 흐름은 팀원의 설정 적용 후 확인해야 한다.**

### API 확인

비동기 주소: `https://api.runpod.ai/v2/i2ao99il0bhi7w/run`

동기 주소: `https://api.runpod.ai/v2/i2ao99il0bhi7w/runsync` (긴 AI 작업에는 `/run` 사용)

아래 읽기 전용 명령은 GPU 작업을 생성하지 않는다. 키는 로컬 비밀 환경 변수에 이미 설정되어 있어야 한다.

```bash
curl --fail --silent --show-error \
  -H "Authorization: Bearer $RUNPOD_API_KEY" \
  https://api.runpod.ai/v2/i2ao99il0bhi7w/health
```

일반 앱 요청은 Render가 자동으로 `/run`에 전달한다. 임의의 job ID를 직접 보내지 않는다. 공유 DB에 이미 접수된 해당 시도의 작업만 handler가 실행한다.

운영 인수 기준은 실제 앱에서 결과 PNG 저장·다시 뽑기·데모 시간 종료 후 503·Runpod worker 0을 확인하는 것이다. 기존 운영 서버의 `MICUT_RUN_SCRIPT` 누락 오류는 Render에 AI를 설치하는 방식이 아니라 이 브랜치와 `serverless` 실행 모드를 배포하여 해결한다.

기하 분석에는 EXIF 35mm 환산 초점거리가 필요하다. 운영에 임의의 `MICUT_DEFAULT_FOCAL35` 값을 적용하지 않는다. 테스트 샘플의 35mm 가정은 배포 시험에만 한정한다.

### AI main 업데이트: v2 준비 상태

`3987ea4`는 사람 사진에 v2(따라 하기·상호작용·셀카)를 먼저 적용하고, 설치 전·실패·낮은 점수에는 기존 v1으로 이어진다. API 인자, 결과 PNG 경로, 다시 뽑기 계약은 같다. Render 및 Runpod에 전달한 환경변수 이름과 endpoint ID는 변경하지 않는다.

추가 패키지는 `deploy/requirements-ai-v2.txt`, 공개 모델 준비는 `deploy/prepare_ai_v2.py`가 담당한다. 기존 geo 환경의 PyTorch·NumPy 등 버전을 유지하고 MoGe-2, Multi-HMR, rembg 의존성을 추가한다. 모델은 네트워크 볼륨에 미리 저장하여 요청 중 재다운로드를 피한다. Multi-HMR 초기화 파일은 공식 체크포인트에 포함된 버퍼에서 복원한다.

**현재 볼륨에는 SMPL-X 배치가 완료됐다.** 새 볼륨에서는 사용 권한을 확보한 `SMPLX_NEUTRAL.npz`를 아래 경로에 별도로 배치한다. 모델 파일을 Git이나 런타임 archive에 포함하지 않는다.

```text
/runpod-volume/micut/pipeline/ai/v2/third_party/multi-hmr/models/smplx/SMPLX_NEUTRAL.npz
```

파일이 없으면 최신 코드도 v1으로 동작하며, v2 셀카 기능 활성화 완료로 간주하지 않는다. 파일 배치 후 GPU에서 v2 결과의 `engine: "ai-v2 (person follow)"`와 `v2-cand_` 다시 뽑기 성공을 확인한다. 위의 기존 GPU 요청 3건 검증은 **이전 v1 배포본**의 기록이다. v2는 EXIF가 없으면 자체 기본 초점거리를 사용하지만, v1 대체 실행까지 검증할 때는 촬영 원본을 사용한다.

### 최신 main 최초 배포 검증: SMPL-X 배치 전 (2026-12-03 KST)

네트워크 볼륨의 AI 소스를 `3987ea4`로 교체하고 추가 패키지·공개 모델·v2 런타임을 배치했다. 기존 PyTorch·NumPy 등 핵심 패키지를 유지했고, geo 환경의 패키지 120개 의존성 검사와 MoGe/SMPL-X/rembg import를 통과했다. 이 검사 당시에는 `SMPLX_NEUTRAL.npz`가 없어 v1 대체 실행을 확인했다.

최신 코드의 **v1 대체 실행**으로 실제 RTX 4090 요청 3건을 검증했다. 운영 DB·Storage 대신 격리된 시험 저장소를 사용했으므로 운영 앱 연결 검증과는 구별한다.

| 작업 | Runpod request ID | 대기/준비 | 실행 | 결과 |
| --- | --- | --- | --- | --- |
| 사람 인식 | `824625c9-cbd5-4f63-bcf7-b8bb3a7075c0-u1` | 91.572초 | 9.591초 | `awaiting_person`, p0 감지 |
| 합성 | `28ce7926-c2a7-473a-b891-03d96eb93166-u1` | 0.146초 | 99.926초 | `done`, PNG 562,858바이트 |
| 실행 중 worker 0 확인 후 다시 뽑기 | `c402e59a-474d-468d-b169-4335193e2922-u1` | 1.244초 | 11.620초 | `done`, PNG 578,726바이트, flower_pose 카드 |

이번 다시 뽑기는 FlashBoot로 같은 worker ID `j2pl0j0njuezap`가 재사용됐다. 합성 SHA-256은 `f6831df45e9cc7ea5e02f0f3a47b130ccc018efa38a8cbd8b9e918dd32c6a103`, 다시 뽑기는 `ad49865f37dd59cc322cd59fed5c63bf59391329668e62e6998baf283956e54b`이다. 증빙 JSON·PNG는 볼륨의 `micut/serverless-check-3987ea4/`에 보존했다.

로컬 API 흐름 검사, 작업자 11개·서버리스 12개 검사도 통과했다. 이번 업데이트에서는 별도 PostgreSQL 검사를 재실행하지 않았다. v2의 인물 선택 완화 및 `v2-cand_` 캐시 다시 뽑기 계약은 합성 시험 캐시로 확인했다. 이후 실제 v2 추론 결과는 아래와 같다.

### SMPL-X 배치 후 실제 v2 검증 (2026-12-03 KST)

사용자가 준비한 `SMPLX_NEUTRAL.npz`(108,752,058바이트)를 기존 모델 경로에 배치했다. 원본·업로드 파일 SHA-256이 `376021446ddc86e99acacd795182bbef903e61d33b76b9d8b359c2b0865bd992`로 일치하며 `ready({}) == (True, '')`를 확인했다.

격리된 시험 저장소에서 실제 handler를 사용했고, 합성 결과의 `engine`이 `ai-v2 (person follow)`인지 검증했다. 인물 선택부터 v2 합성·캐시 다시 뽑기까지 통과했다.

| 작업 | Runpod request ID | 대기/준비 | 실행 | 결과 |
| --- | --- | --- | --- | --- |
| 사람 인식 | `c761f665-638c-422e-9814-67f5ac989c60-u2` | 86.423초 | 11.028초 | `awaiting_person`, p0 감지 |
| v2 합성 | `ddbb08a9-bda2-4a7f-be54-0f6dc8cf9457-u1` | 0.137초 | 59.034초 | `v2-cand_02`, PNG 491,353바이트 |
| 실행 중 worker 0 확인 후 v2 다시 뽑기 | `673cfd49-826a-4ae5-ab68-ed53a415aa14-u2` | 1.676초 | 1.114초 | `v2-cand_00`, PNG 493,746바이트 |

두 결과 PNG를 열어 확인했다. 합성 SHA-256은 `bf8fe28c70d6d68d390252c2055c5e30a4403c5f98e88aa40f7d51b8fb6b2653`, 다시 뽑기는 `d9b0a725ea41e96446607287e55f2882e7cdce60f875b2d8e318679a7be37474`이다. 증빙·AI 원본 result.json·v2 로그는 볼륨의 `micut/serverless-check-v2-3987ea4/`에 보존한다.

첫 v2 검사에서 rembg의 ONNX Runtime 1.32가 CUDA 13 라이브러리를 요구해 배경 분리만 CPU로 실행됐다. [공식 CUDA 호환표](https://onnxruntime.ai/docs/execution-providers/CUDA-ExecutionProvider.html)에 맞춰 `onnxruntime-gpu==1.26.0`으로 고정했다. 기존 CUDA 12.8 이미지·PyTorch 및 운영 환경 변수 이름은 유지한다.

수정된 런타임을 새 worker에 복원한 뒤 `phase: matte`로 동일한 U2Net 인물 분리 모델을 실행했다. 요청 `04591f4d-da17-4b49-86a8-1299a05a6167-u1`이 `COMPLETED`(대기/준비 161.935초, 실행 47.863초)였고, 실제 세션의 `CUDAExecutionProvider` 활성화를 확인했다. 분리 마스크는 20,855바이트 PNG, SHA-256은 `456230b4b17e1ce2a551f6dc9511ea1cab7a369bd0a57cc5645119130b11be45`다. 이 시간은 모델 최초 로딩을 포함하며 전체 합성 시간과 별개다.

운영 Render·Supabase 연결과 실제 앱 로그인·업로드·저장은 여전히 팀원의 운영 설정 적용 후 검증해야 한다.

참고: [Serverless 설정](https://docs.runpod.io/serverless/endpoints/endpoint-configurations), [요금](https://docs.runpod.io/serverless/pricing), [handler](https://docs.runpod.io/serverless/workers/handler-functions).
