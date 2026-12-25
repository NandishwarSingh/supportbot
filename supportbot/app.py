"""The two endpoints: POST /connect and POST /chat."""
import asyncio
import logging
import os
import time
from collections import OrderedDict
from contextlib import asynccontextmanager

from cryptography.fernet import Fernet, InvalidToken
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import prompts
from .chat import Session, reply
from .models import from_settings
from .source import Source

CONNECT_SECONDS = 50   # the contest allows 60
CHAT_SECONDS = 25      # the contest allows 30
LONGEST_MESSAGE = 3000  # of a longer one, the start and the end are read
MOST_SOURCES = 20
MOST_SESSIONS = 5000

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("supportbot")
sources: OrderedDict[str, asyncio.Task] = OrderedDict()   # source_id -> the study of that database, done or under way
sessions: OrderedDict[tuple, Session] = OrderedDict()
seal = Fernet(os.environ.get("SOURCE_KEY") or Fernet.generate_key())


class ConnectRequest(BaseModel):
    db_url: str = Field(max_length=2000)


class ConnectReply(BaseModel):
    source_id: str


class ChatRequest(BaseModel):
    source_id: str = Field(max_length=4000)
    session_id: str = Field(max_length=200)
    message: str = Field(max_length=100_000)


class ChatReply(BaseModel):
    answer: str
    handoff: bool


@asynccontextmanager
async def life(app):
    app.state.models = from_settings()
    yield
    for task in sources.values():
        if task.done() and not task.exception():
            await task.result().db.close()
    await app.state.models.close()


app = FastAPI(title="Support bot", lifespan=life)


@app.exception_handler(Exception)
async def unexpected(request: Request, error: Exception):
    # Only the kind of error: its text can hold a customer's data or a password.
    log.error("%s failed: %s", request.url.path, type(error).__name__)
    return JSONResponse({"detail": "Something went wrong."}, 500)


@app.exception_handler(RequestValidationError)
async def wrong_fields(request: Request, error: RequestValidationError):
    # Says which field is wrong without sending back what was in it.
    return JSONResponse({"detail": [f"{'.'.join(map(str, e['loc'][1:]))}: {e['msg']}" for e in error.errors()]}, 422)


@app.get("/health")
async def health():
    return {"status": "ok"}


async def study(url):
    source = Source(url, app.state.models)
    try:
        await source.connect(CONNECT_SECONDS)
    except BaseException:
        await source.db.close()
        raise
    return source


def remember(source_id, url):
    sources[source_id] = asyncio.create_task(study(url))
    while len(sources) > MOST_SOURCES:
        _, old = sources.popitem(last=False)
        if old.done() and not old.exception():
            asyncio.create_task(old.result().db.close())
    return sources[source_id]


@app.post("/connect")
async def connect(body: ConnectRequest) -> ConnectReply:
    """Studies a database. The source_id is its sealed address, so a restart can open it again without a list on disk."""
    if not body.db_url.startswith(("postgres://", "postgresql://")):
        raise HTTPException(400, "db_url must be a postgresql:// address.")
    began, source_id = time.monotonic(), seal.encrypt(body.db_url.encode()).decode()
    task = remember(source_id, body.db_url)
    try:
        source = await asyncio.wait_for(asyncio.shield(task), CONNECT_SECONDS + 5)
        log.info("connected: %d tables in %.1f s", len(source.tables), time.monotonic() - began)
    except TimeoutError:
        log.warning("still studying after %.0f s", time.monotonic() - began)  # it goes on, and the first message waits for it
    except Exception as e:
        sources.pop(source_id, None)
        log.warning("couldn't connect: %s", type(e).__name__)
        raise HTTPException(400, "Couldn't connect to that database.") from None
    return ConnectReply(source_id=source_id)


def known(source_id):
    """The study of a connected database, begun again if this process hasn't seen it."""
    task = sources.get(source_id)
    if task and not (task.done() and task.exception()):
        return task
    try:
        return remember(source_id, seal.decrypt(source_id.encode()).decode())
    except InvalidToken:
        raise HTTPException(404, "Unknown source_id. Call /connect first.") from None


def shortened(message):
    half = LONGEST_MESSAGE // 2
    return message if len(message) <= LONGEST_MESSAGE else f"{message[:half]} ... {message[-half:]}"


@app.post("/chat")
async def chat(body: ChatRequest) -> ChatReply:
    """Answers one message. Whatever goes wrong, the customer gets a reply in time, from a person if need be."""
    began, task = time.monotonic(), known(body.source_id)
    session = sessions.setdefault((body.source_id, body.session_id), Session())
    sessions.move_to_end((body.source_id, body.session_id))
    while len(sessions) > MOST_SESSIONS:
        sessions.popitem(last=False)
    try:
        async with asyncio.timeout(CHAT_SECONDS + 2):
            source = await asyncio.shield(task)
            async with session.busy:
                turn = await reply(source, session, shortened(body.message), app.state.models, CHAT_SECONDS - (time.monotonic() - began))
        answer, handoff = turn.answer, turn.handoff
    except Exception as e:
        log.warning("handed off after %s", type(e).__name__)
        answer, handoff = prompts.HANDOFF, True
    log.info("%s in %.1f s", "handed off" if handoff else "answered", time.monotonic() - began)
    return ChatReply(answer=answer, handoff=handoff)
