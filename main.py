from fastapi import FastAPI
from contextlib import asynccontextmanager
import asyncio
from fastapi.middleware.cors import CORSMiddleware

import errors
import files
from ai_dispatch import validate_mode
from routers import ai, auth, collection, jobs

validate_mode()


@asynccontextmanager
async def lifespan(app):
    dispatcher = None
    if validate_mode() == "serverless":
        from serverless_dispatch import start_dispatcher
        dispatcher = start_dispatcher()
    try:
        yield
    finally:
        if dispatcher:
            stop, thread = dispatcher
            stop.set()
            await asyncio.to_thread(thread.join, 20)


app = FastAPI(title="MiCut Backend", lifespan=lifespan)
# Flutter 웹(브라우저)에서 다른 주소의 이 서버를 부를 수 있게 허용한다.
# 로그인은 쿠키가 아니라 Authorization 헤더라서, 다른 사이트가 사용자 대신 요청을 보낼 수 없어 모든 출처를 허용해도 된다.
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
errors.register(app)
app.include_router(jobs.router)
app.include_router(collection.router)
app.include_router(auth.router)
app.include_router(ai.router)
files.mount(app)


@app.get("/health")
def health():
    return {"status": "ok"}

