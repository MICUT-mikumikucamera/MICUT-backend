# AI v1 GPU 서버 배포

## 대상과 현재 상태

- 백엔드 기준: `c2d4b868ed9272fce6fbf04c1699f42c7c932d92`.
- AI 기준: `micut` 저장소 `9c92831729f3b6f0e45272363c3469f799baa4af`의 `ai/`.
- 예전 `ai-integration/`·Blender 구성이 아니다. 최신 패키지는 CUDA 기하 분석 + MediaPipe/CLIP + Node/Chromium VRM 렌더링이다.
- Runpod 서버 설치와 운영 Render/Supabase 연결은 별도 단계다. 운영 연결에는 기존 프로젝트 관리자의 설정 적용이 필요하다.
- API 회귀 테스트와 작업자 테스트 11개를 통과했다. 작업자 테스트는 SQLite 및 Pod 내부의 독립 PostgreSQL 16(UTF-8)에서 각각 검증했으며, 이 테스트의 AI 호출은 대체 결과를 사용한다.
- RTX 4090에서 CUDA 실제 연산, MediaPipe 모델 로딩, Chromium WebGL2 및 실제 사진의 사람 유무 인식을 확인했다. 운영 Supabase/Render 연결은 관리자 권한이 없어 아직 검증하지 않았다.
- 2026-12-03 KST: 공식 MediaPipe 테스트 사진을 실제 작업자가 처리하여 PostgreSQL 접수 → `awaiting_person` → `p0` 선택 → `done` → 다시 뽑기 `done`을 통과했다. AI 호출은 대체하지 않았으며 PNG 결과도 확인했다. 이 시험은 독립 DB와 로컬 파일 저장소를 사용했고, EXIF가 없는 샘플에만 시험용 `MICUT_DEFAULT_FOCAL35=35`를 명시했다. 운영 기본값에는 적용하지 않았다.
- 저장소의 카페 사진은 원본 sidecar의 초점거리 24mm로 시험했다. 모든 배치 후보가 화면 잘림 기준에 걸려 `NO_VALID_CANDIDATE`가 반환됨을 확인했다. 배치 품질 기준은 완화하지 않았다.
- 일반 Docker 이미지 빌드는 검증하지 않았다. 이번 배포는 아래 Runpod 직접 설치 경로를 사용했다.
- 검증 후 Pod를 중지했다(`EXITED`). 복구 스크립트를 Pod 시작 명령으로 설정했으나, 재가동 요청이 Runpod의 `There are not enough free GPUs on the host machine to start this pod.` 응답으로 거절됐다. 따라서 **중지 후 전체 자동 복구는 아직 실증하지 못했다**. 다시 시작할 때 GPU 검사와 `runtime ready`/`worker ready` 로그를 확인해야 한다.

## 구조

앱 → 기존 FastAPI → 공유 PostgreSQL `jobs`·`ai_tasks` → GPU 작업자 → 공유 Supabase Storage.

API 응답·로그인·crop·컬렉션·사람 선택·재시도 계약은 유지한다. 작업 상태 저장과 대기열 등록은 같은 DB 트랜잭션이다. 별도 Redis나 외부 GPU HTTP API는 필요하지 않다.

`ai_tasks`는 시작할 때 자동 생성한다. PostgreSQL에서는 RLS를 켜고 클라이언트 접근 정책을 만들지 않는다. DB 접속 계정은 테이블 소유자 또는 BYPASSRLS 권한을 가진 기존 서버 계정이어야 하며, 앱의 anon 키로 대기열을 읽고 쓰지 않는다.

- Render 환경: `AI_EXECUTION_MODE=worker`. PostgreSQL/Storage 설정이 없으면 시작 시 실패한다.
- 개발 기본값: `AI_EXECUTION_MODE=local`. 같은 대기열을 만든 뒤 FastAPI 백그라운드 작업에서 소비한다.
- 사람 선택 후 합성과 성공 후 다시 뽑기도 대기열로 전달한다.
- 한 작업은 원자적으로 한 작업자만 가져간다. 최초 배포는 작업자 **한 개**로 운영한다. 여러 GPU로 늘리려면 AI 캐시 공유/작업 라우팅부터 추가해야 한다.
- 작업 제한 기본 900초. 사람 인식과 합성은 같은 제한 시간을 공유한다. 시간 초과 시 파이프라인과 자식 프로세스를 종료한다(Linux 프로세스 그룹).
- 작업자 강제 종료로 남은 작업은 900초 + 300초 유예 이후 다음 작업자 주기에서 실패 처리한다. 다시 뽑기 도중 종료됐다면 이전 성공 결과를 유지한다.
- AI 캐시는 `MICUT_CACHE_NAMESPACE=job_id`로 분리하여 같은 사진을 다른 작업으로 보냈을 때 후보가 섞이지 않게 한다. 재시도는 같은 작업의 캐시를 사용한다.

## 준비할 계정과 설정

### 이번 Runpod 설치 인계

- Pod: `micut-ai-worker` / `c0gphknmrb4tjv`, NVIDIA RTX 4090 24GB, EU-RO-1.
- 이미지: 공식 PyTorch 템플릿에서 확인한 `runpod/pytorch:1.0.2-cu1281-torch280-ubuntu2404`.
- 지속 볼륨: `micut-ai-workspace` / `loq6cfb3un`, 50GB, `/workspace`.
- 서버 소스: `/workspace/MICUT-backend`; 설치 경로: `/workspace/micut`.
- 시작 시 운영 설정이 없으면 `MICUT runtime ready; worker waiting for Pod settings`를 기록하고 작업자는 실행하지 않는다.
- 실행 중 GPU 요금: Pod 조회 기준 **$0.89/시간**. 컨테이너 디스크 30GB와 네트워크 볼륨은 별도 과금이다. 네트워크 볼륨은 $0.07/GB/월 기준 **$3.50/월**이며 Pod를 중지해도 유지·과금된다.

운영 Render·Supabase는 팀원이 관리하므로 다음 적용이 남아 있다.

1. 팀원이 백엔드 변경 브랜치 `codex/gpu-worker`를 검토해 기존 Render 서비스에 배포한다. 기존 로그인 설정은 유지한다.
2. Runpod Pod 환경 변수에 운영 백엔드와 같은 `DATABASE_URL`, `SUPABASE_URL`, `SUPABASE_KEY`, `SUPABASE_BUCKET`을 입력한다. 현재 `PUBLIC_KEY`, `PYTHONUNBUFFERED`도 유지한다. 비밀 값은 채팅·Git·문서에 남기지 않는다.
3. Runpod에서 Pod를 Start하고 로그의 `AI v1 worker ready`를 확인한다. DB 계정은 `ai_tasks` 생성 및 서버 접근 권한이 있어야 한다.
4. Render에 `AI_EXECUTION_MODE=worker`를 설정해 재배포한다. 실제 촬영 원본으로 업로드 → 사람 선택 → 결과 이미지 → 다시 뽑기를 확인한다. 이것이 끝나야 운영 연결 완료다.

Pod가 중지된 상태에서는 GPU를 다시 할당받아야 한다. 재개 시 재고가 없으면 기다렸다가 다시 시작하거나 같은 네트워크 볼륨을 사용하는 Pod로 이전해야 한다. 직접 SSH 주소와 포트는 재시작 후 Runpod Connect 화면에서 다시 확인한다. 현재 PC의 전용 개인 키는 `~/.ssh/micut_runpod_ed25519`이며 Git에 포함하지 않는다.

### 공통 준비 항목

1. Runpod 등 NVIDIA GPU를 대여할 서비스 계정과 결제 수단.
2. 기존 백엔드의 Render 배포 권한.
3. 백엔드와 동일한 `DATABASE_URL`, `SUPABASE_URL`, `SUPABASE_KEY`, `SUPABASE_BUCKET`.

비밀번호·API 키를 채팅이나 Git에 넣지 않는다. GPU 서비스의 비밀 환경 변수 설정에 입력한다. Render와 GPU 작업자가 반드시 같은 DB와 버킷을 사용해야 한다. 로그인용 `GOOGLE_CLIENT_ID`는 기존 백엔드에 유지한다.

NVIDIA VRAM 24GB급 한 대를 초기 검증 대상으로 잡는다. 최저 사양·처리 시간은 실측 전 확정하지 않는다. 모델/캐시를 위해 지속 디스크 50GB 이상을 시작점으로 잡고 사용량을 관찰한다. 대여 화면의 실제 요금·저장소 과금을 확인하고 영수증을 보관한다.

## Runpod Pod: Docker 안에 Docker 없이 설치

GPU 한 개, Linux x86_64 PyTorch 템플릿, 지속 볼륨 `/workspace`, SSH 접속을 설정한다. NVIDIA 드라이버가 제공되는 Pod를 사용한다. 아래 코드는 이 백엔드 변경사항이 들어 있는 체크아웃을 `/workspace/MICUT-backend`에 올린 뒤 실행한다. 아직 원격에 게시되지 않은 로컬 변경은 SSH/SCP로 전송하거나 검토 후 브랜치를 게시해야 한다.

```bash
cd /workspace/MICUT-backend
python deploy/bootstrap_runpod.py /workspace/micut
```

AI 저장소가 비공개라 서버에서 clone할 수 없으면, 접근 가능한 로컬 체크아웃에서 `git bundle create micut-ai.bundle HEAD`로 고정 소스를 묶어 SCP로 전송한다. 서버에서는 `MICUT_AI_SOURCE=/workspace/micut-ai.bundle python deploy/bootstrap_runpod.py /workspace/micut`로 설치한다. GitHub 토큰을 서버에 복사할 필요가 없으며, 설치기는 bundle도 동일한 AI 커밋/모델 해시로 검사한다.

설치기는 Python 3.12 환경을 작업자·기하·사람 인식으로 분리한다. 기하용 CUDA PyTorch와 사람 인식용 CPU PyTorch 버전이 서로 다르기 때문이다. Node 22, Chromium, UV, 공식 MediaPipe 모델 3개도 설치한다. VRM은 AI 패키지에 포함된 파일의 SHA-256을 검사한다.

작은 파일이 많은 실행 라이브러리는 `/opt/micut-runtime` 로컬 디스크에 설치하고, `/workspace/micut/runtime.tar.gz`에 복구용 압축본을 만든다. AI 소스·모델·작업 캐시는 `/workspace`에 유지한다. 재시작 스크립트는 압축본을 복원하고 Chromium 운영체제 라이브러리를 설치한 뒤 작업자를 시작한다. 패키지를 변경했다면 설치기를 다시 실행하여 압축본도 갱신해야 한다.

Pod 환경 변수에 공유 DB·Storage 값을 넣고 실행한다.

```bash
/workspace/micut/start-worker.sh --check
/opt/micut-runtime/tools/bin/supervisord -c /workspace/micut/supervisord.conf
/opt/micut-runtime/tools/bin/supervisorctl -c /workspace/micut/supervisord.conf status
```

Supervisor가 작업자 프로세스를 유지하고 비정상 종료 시 다시 시작한다. Pod 시작 명령은 다음 JSON을 `args`로 설정한다. 기본 이미지의 `/start.sh`도 실행하여 SSH를 유지한다.

```json
{"entrypoint":["/bin/bash"],"cmd":["/workspace/MICUT-backend/deploy/runpod_start.sh"]}
```

공유 DB·Storage 환경 변수가 아직 없으면 GPU 실행 환경만 검사하고 작업자는 시작하지 않는다. 수동으로 실행 환경만 점검하려면 `/workspace/micut/start-worker.sh --check-runtime`을 쓴다. 이는 운영 DB·Storage 연결 검증을 대신하지 않는다. 일반 `--check`와 작업자 시작은 추가로 DB 테이블 준비·대기열 조회 권한을 검사한다. Storage 쓰기·읽기는 실제 사진 업로드와 결과 조회로 확인한다.

`--check`는 CUDA 실제 텐서 연산, 사람 인식 모델 로딩, VRM·MediaPipe 파일, Chromium WebGL2 실행을 확인한다. MediaPipe에는 Chromium 설치와 별개로 `libegl1`, `libgles2`가 필요하며 설치기와 재시작 스크립트에 포함했다. 현재 원본 렌더러는 SwiftShader 소프트웨어 WebGL을 사용한다. 기하 분석은 GPU를 사용하며, 렌더링까지 GPU를 쓴다고 가정하지 않는다.

## 일반 GPU VM: Docker Compose 설치

Linux x86_64, NVIDIA 드라이버, Docker, NVIDIA Container Toolkit을 준비한다.

AI 저장소의 고정 버전 체크아웃에서 `git bundle create /path/to/MICUT-backend/deploy/micut-ai.bundle HEAD`를 먼저 실행한다. Docker 빌드는 이 로컬 소스를 사용하며 GitHub 자격 증명을 이미지에 넣지 않는다. 기하 환경은 공식 배포에 존재하는 PyTorch 2.14.1 + torchvision 0.29.1 CUDA 12.6 빌드를 사용한다. 2.14.1의 CUDA 12.8 빌드는 없다. [공식 버전별 설치 명령](https://pytorch.org/get-started/previous-versions/).

```bash
cd MICUT-backend
cp deploy/.gpu.env.example deploy/.gpu.env
# deploy/.gpu.env에 실제 공유 DB/Storage 값을 입력
docker compose -f deploy/compose.gpu.yaml build
docker compose -f deploy/compose.gpu.yaml run --rm worker python worker.py --check
docker compose -f deploy/compose.gpu.yaml up -d
docker compose -f deploy/compose.gpu.yaml logs -f worker
```

GPU 작업자는 수신 포트를 열지 않고 DB/Storage에 접속한다. `ai-runs`에는 다시 뽑기 후보·기하가 남는다. `ai-cache`와 `clip-cache`에는 다운로드 모델이 남는다. `down -v`는 재시도 캐시까지 지우므로 운영 중 사용하지 않는다.

## 백엔드 전환 및 완료 검증

1. GPU `--check`와 DB 연결을 확인한다. 실제 EXIF 촬영 원본으로 AI 단독 합성을 먼저 확인한다.
2. 새 백엔드 코드를 배포하고 Render 환경 변수 `AI_EXECUTION_MODE=worker`를 설정한다. 앱의 API 주소는 유지한다.
3. 사진 접수 후 작업자가 `ai_tasks`를 가져가는지 로그를 확인한다.
4. 사람 있는 사진: `pending → processing → awaiting_person` 후 `/person` 선택, 최종 `done`과 합성 이미지를 확인한다.
5. 사람 없는 사진: 직접 `done`으로 완료되는지 확인한다. `result.json`의 태그·카드가 앱에 전달되는지도 확인한다.
6. `/retry`에서 남은 후보를 사용하는지, 실패 시 이전 이미지가 유지되는지 확인한다.
7. 작업자 재시작 후 대기 작업 처리와 캐시 유지, 시간 초과 시 실패 처리를 확인한다.

기하 분석에는 EXIF 35mm 환산 초점거리가 필요하다. `MICUT_DEFAULT_FOCAL35`로 임의 값을 자동 설정하지 않는다. EXIF가 없는 사진을 받을 정책은 팀에서 정해야 한다.

기존 처리 중 작업이 있을 때는 완료를 기다린 뒤 전환한다. 새 대기열은 이전 버전에서 이미 멈춘 작업을 임의로 실행하지 않는다. 장애 시 작업자를 멈추면 새 작업은 DB에 대기한다. Render에서 `local`로 바꾸면 AI가 없는 Render에서 실행을 시도하므로 GPU 장애 복구 방법으로 사용하지 않는다.

## 로컬 확인

```bash
python test_flow.py
python test_worker.py
docker compose -f deploy/compose.gpu.yaml config --no-env-resolution
```

두 Python 검증은 임시 SQLite/파일 저장소를 사용하고 외부 AI 호출을 테스트 결과로 대체한다. 실제 이미지 생성·GPU 성능·실제 PostgreSQL 동작의 검증을 대신하지 않는다.

PostgreSQL 대기열 검증은 별도로 만든 로컬 테스트 DB에서 `MICUT_TEST_DATABASE_URL`을 지정하여 `test_worker.py`를 실행한다. 안전을 위해 호스트는 localhost/loopback, DB 이름은 `micut_test_`로 시작해야 한다. 테스트는 해당 DB의 작업/컬렉션 테이블을 비우므로 운영 DB를 사용하지 않는다.

참고: [Runpod SSH](https://docs.runpod.io/pods/configuration/use-ssh), [Runpod 요금](https://www.runpod.io/pricing), [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html).
