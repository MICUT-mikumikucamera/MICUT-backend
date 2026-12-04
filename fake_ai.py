import json
import logging
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from httpx import HTTPError

import files
import store
from errors import AppError
from upload_validation import validate_photo
from routers import collection
from errors import CODES
from schemas import MAX_ATTEMPTS, JobError, JobResult, People, Person
from ai_process import execute as execute_process, task_context

KST = timezone(timedelta(hours=9))


# 명세 v0.4 예시와 같은 가짜 사람 목록
FAKE_PEOPLE = {
    "status": "ok",
    "recommended_person_id": "p0",
    "people": [
        {"person_id": "p0", "bbox_norm": [0.10, 0.15, 0.45, 0.80], "eligible": True},
        {"person_id": "p1", "bbox_norm": [0.75, 0.20, 0.82, 0.30], "eligible": False, "reason": "too_small"},
    ],
}


def detect_people(photo: bytes) -> People:
    """AI 사람 인식 결과 (people.json)."""
    with TemporaryDirectory(dir=os.environ.get("MICUT_WORK_DIR", "."), ignore_cleanup_errors=True) as work:
        photo_path = Path(work).resolve() / "photo.jpg"
        photo_path.write_bytes(photo)
        result = execute_process([os.environ.get("MICUT_PYTHON", sys.executable), "-X", "utf8",
            os.environ["MICUT_RUN_SCRIPT"], "--stage", "people", "--photo", photo_path,
            "--out", Path(work).resolve() / "output"])
        if result.returncode:
            log = Path(work) / "output/people.log"
            if log.exists():
                logging.error("AI people failed: %s", log.read_text(encoding="utf-8", errors="replace")[-4000:])
            raise ValueError("people stage failed")
        return People.model_validate_json(result.stdout.strip().splitlines()[-1])


def run_pipeline(photo: Path, out: Path, person: Person) -> JobError | None:
    task = task_context.get()
    return run_ai(out, "--photo", photo, "--job-id", task["job_id"] if task else photo.stem,
                  *(["--person", person.person_id] if person.mode == "human" else ["--solo"]))


def run_retry(photo: Path, out: Path, candidate: str) -> JobError | None:
    """다시 뽑기: 첫 실행이 남긴 후보 하나만 원래 해상도로 렌더한다 (ai/BACKEND.md 8번).

    AI는 같은 사진으로 첫 실행 결과(ai/runs/<사진 id>/)를 찾으므로 원본을 그대로 넘긴다.
    """
    # ponytail: 실패 코드 CANDIDATE_NOT_FOUND도 RENDER_FAILED로 처리. BACKEND.md의 대체 실행(--job-id + --geometry-dir)은 필요해지면 추가
    return run_ai(out, "--photo", photo, "--candidate", candidate)


def run_ai(out: Path, *args) -> JobError | None:
    command = [os.environ.get("MICUT_PYTHON", sys.executable), "-X", "utf8",
               os.environ["MICUT_RUN_SCRIPT"], "--out", out, *args]
    try:
        run = execute_process(command)
    except subprocess.TimeoutExpired:
        return JobError(code="AI_TIMEOUT", message=CODES["AI_TIMEOUT"]["message"], retryable=True)
    if run.returncode == 0:
        return None

    # run.py는 실행 직전에 단계 이름을 출력하고 상세 원인은 해당 단계의 로그에 남긴다.
    stages = run.stdout.splitlines()
    labels = {"geometry": "사진 분석", "model": "모델 준비", "placement": "배치",
              "people": "사람 인식", "candidates": "포즈 준비", "render": "렌더링", "compose": "합성"}
    stage = next((line for line in reversed(stages) if line in labels), "")
    if stage not in labels:
        return JobError(code="INTERNAL_ERROR", message="통합 스크립트를 실행할 수 없어요.", retryable=True)
    if stage in ("geometry", "placement"):
        with (out / f"{stage}.log").open(encoding="utf-8", errors="replace") as log:
            for line in log:
                if stage == "placement" and "NO_VALID_CANDIDATE" in line:
                    return JobError(code="NO_VALID_CANDIDATE", **CODES["NO_VALID_CANDIDATE"])
                if stage == "geometry" and "EXIF에 35mm 환산 초점거리가 없음" in line:
                    return JobError(code="INVALID_REQUEST", message="사진에 초점거리 정보가 없어요. 촬영 원본을 보내주세요.", retryable=False)
    log = out / f"{stage}.log"
    if log.exists():
        logging.error("AI %s failed: %s", stage, log.read_text(encoding="utf-8", errors="replace")[-4000:])
    return JobError(code="RENDER_FAILED", message=f"{labels[stage]} 단계에서 실패했어요.", retryable=True)


def ai_result(out: Path) -> dict:
    """run.py의 result.json (micut.ai_result/0.1). 없으면 빈 dict."""
    f = out / "result.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}


def read_card_id(out: Path) -> str | None:
    """AI가 정한 카드 id (result.json의 card_id). 컬렉션에 없는 포즈면 None."""
    return ai_result(out).get("card_id")


def save_result(job_id: str, attempt: int, out: Path) -> tuple[JobResult, str | None] | None:
    """run.py가 만든 합성 사진을 결과로 저장한다. 그 사이 다른 시도가 시작됐으면 None."""
    image = out / "composite" / "composite_depth.png"
    with image.open("rb") as png:
        if png.read(8) != b"\x89PNG\r\n\x1a\n":
            raise ValueError("Invalid composite PNG")
    if store.get_job(job_id).attempt != attempt:
        return None
    name = f"{job_id}-{attempt}.png"
    files.save("results", name, image.read_bytes())
    return JobResult(image_url=f"/results/{name}", tags=ai_result(out).get("tags") or [], card_ids=[]), read_card_id(out)


def run(job_id: str) -> None:
    """접수·재시도 뒤: 사람 인식 → (사람이 있으면 선택 대기) → 합성"""
    with store.atomic():
        task = task_context.get()
        if task and not store.owns_task(job_id, task["token"]):
            return
        job = store.get_job(job_id)
        if job.status != "pending":
            return
        attempt = job.attempt
        job.status = "processing"
        job.updated_at = datetime.now(KST)
        store.save_job(job)
    if job.person is not None:  # 재시도: 고른 사람으로 다시 합성
        compose(job_id, attempt)
        return

    try:
        if job.people:
            people = job.people
        else:
            photo = files.load("uploads", Path(job.photo).name)
            validate_photo(photo, job.capture)
            people = detect_people(photo)
    except AppError as exc:
        finish(job_id, attempt, JobError(code=exc.code, **CODES[exc.code]))
        return
    except (OSError, ValueError, HTTPError):
        finish(job_id, attempt, JobError(code="INTERNAL_ERROR", message="사람 인식을 실행할 수 없어요.", retryable=True))
        return
    with store.atomic():
        task = task_context.get()
        if task and not store.owns_task(job_id, task["token"]):
            return
        job = store.get_job(job_id)
        if job.attempt != attempt or job.status != "processing":
            return
        job.people = people
        if people.people:
            job.status = "awaiting_person"
        else:
            job.person = Person(mode="solo")
        job.updated_at = datetime.now(KST)
        store.save_job(job)
    if job.person is not None:
        compose(job_id, attempt)


def compose(job_id: str, attempt: int) -> None:
    """job.person을 따라 미쿠를 합성한다. 상태는 processing이어야 한다."""
    person = store.get_job(job_id).person
    execute(job_id, attempt, lambda photo, out: run_pipeline(photo, out, person), first=True)


def reroll(job_id: str, attempt: int, candidate: str) -> None:
    """다시 뽑기: AI가 남겨 둔 후보 하나로 결과를 바꾼다. 실패하면 이전 결과로 done에 돌아간다."""
    execute(job_id, attempt, lambda photo, out: run_retry(photo, out, candidate), first=False)


def execute(job_id: str, attempt: int, call, first: bool) -> None:
    """원본을 임시 폴더에 꺼내 call(photo, out)로 AI를 돌리고 결과를 저장한다."""
    job = store.get_job(job_id)
    error = None
    saved = None
    candidates = None  # 첫 합성만 AI가 남긴 후보로 바꾼다. 다시 뽑기는 /retry가 이미 하나 꺼냈다.
    try:
        with TemporaryDirectory(dir=os.environ.get("MICUT_WORK_DIR", "."), ignore_cleanup_errors=True) as work:
            out = Path(work).resolve() / "output"  # run.py가 직접 생성한다.
            photo_name = Path(job.photo).name
            photo = Path(work).resolve() / photo_name
            photo.write_bytes(files.load("uploads", photo_name))
            error = call(photo, out)
            if error is None:
                saved = save_result(job_id, attempt, out)
                if saved is None:
                    return
                if first:
                    candidates = (ai_result(out).get("retry") or {}).get("remaining_candidates", [])
    except KeyError as exc:
        error = JobError(code="INTERNAL_ERROR", message=f"서버에 {exc.args[0]} 설정이 없어요.", retryable=True)
    except (OSError, ValueError, HTTPError):
        error = JobError(code="RENDER_FAILED", message="합성 실행 또는 결과 파일을 확인할 수 없어요.", retryable=True)
    finish(job_id, attempt, error, *(saved or (None, None)), candidates)


def finish(job_id: str, attempt: int, error: JobError | None, result: JobResult | None = None,
           card_id: str | None = None, candidates: list[str] | None = None) -> None:
    with store.atomic():
        task = task_context.get()
        if task and not store.owns_task(job_id, task["token"]):
            return
        job = store.get_job(job_id)
        if job.attempt != attempt or job.status != "processing":
            return
        if result:
            job.result = result
            job.result.card_ids, job.result.new_card_ids = collection.award(job, card_id)
        # 다시 뽑기가 실패하면 job.result(이전 결과)가 그대로 남아 done + error가 된다.
        job.status = "done" if job.result else "failed"
        if error and job.attempt >= MAX_ATTEMPTS:
            error.retryable = False  # 횟수를 다 쓴 실패는 다시 찍기
        job.error = error
        if candidates is not None:
            job.candidates = candidates
        job.updated_at = datetime.now(KST)
        store.save_job(job)
