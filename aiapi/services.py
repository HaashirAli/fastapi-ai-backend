"""Business logic. No FastAPI imports except UploadFile typing: services raise AppError, not HTTP errors."""
import pathlib
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from threading import Lock  # serialize creation of report jobs

from .config import Settings
from .errors import AppError
from .providers import Provider
from .repo import Repo
from .retrieval import Passage, load_passages, search

_pool = ThreadPoolExecutor(max_workers=4)  # lets us put a time limit on provider calls
_job_lock = Lock()  # prevents concurrent duplicate jobs in this process


def find_passages(settings: Settings, question: str, top_k: int) -> list[Passage]:
    """Search the built-in documents and the uploaded ones."""
    return search(question, load_passages(settings.docs_dir, settings.upload_dir), top_k)


def call_provider(settings: Settings, provider: Provider, question: str, passages: list[Passage]) -> str:
    """Call the model with a timeout and a few retries. Failures become clean AppErrors."""
    for attempt in range(1, settings.provider_retries + 1):
        future = _pool.submit(provider.complete, question, passages)  # run the call in a worker thread
        try:  # wait for the provider result
            return future.result(timeout=settings.provider_timeout_seconds)  # enforce timeout
        except TimeoutError:  # try again only for timeouts
            future.cancel()  # discard the attempt if it has not started
            if attempt < settings.provider_retries:  # no delay after the final attempt
                time.sleep(0.1 * attempt)  # short increasing retry delay
        except Exception:  # unexpected provider failure
            raise AppError("PROVIDER_ERROR", "The model provider failed", 502) from None  # hide internals
    raise AppError("PROVIDER_TIMEOUT", "The model took too long", 504)  # all attempts timed out


def answer_question(settings: Settings, repo: Repo, provider: Provider, caller: str, text: str, top_k: int):
    """Search, ask the model, save the result."""
    passages = find_passages(settings, text, top_k)  # retrieval
    answer = call_provider(settings, provider, text, passages)  # model call (may raise AppError)
    sources = sorted({p.source for p in passages})  # unique file names
    return repo.add_question(caller, text, answer, sources, provider.name)  # persist


def save_upload(settings: Settings, repo: Repo, caller: str, filename: str, data: bytes):
    """Validate and store an uploaded file. `data` is already limited in size by the router."""
    filename = filename.replace("\\", "/")  # normalize Windows-style path separators
    ext = pathlib.Path(filename).suffix.lower()  # read the lowercase file extension
    if ext not in settings.allowed_extensions:  # allow only approved text formats
        raise AppError("BAD_FILE_TYPE", "Only .md and .txt files are allowed", 415)  # reject other formats
    if len(data) > settings.max_upload_bytes:  # check the upload limit
        raise AppError("FILE_TOO_LARGE", "File is too large", 413)  # reject oversized files
    if not data:  # reject files with no content
        raise AppError("EMPTY_FILE", "File is empty", 422)  # require readable content
    try:
        data.decode("utf-8")  # must be readable text
    except UnicodeDecodeError:
        raise AppError("NOT_TEXT", "File must be UTF-8 text", 422)
    settings.upload_dir.mkdir(parents=True, exist_ok=True)  # make sure the folder exists
    stored = f"{uuid.uuid4().hex}{ext}"  # our own random name: never trust the client's file name
    (settings.upload_dir / stored).write_bytes(data)  # save inside the upload folder only
    return repo.add_document(caller, pathlib.Path(filename).name[:100], stored, len(data))  # record it


def create_report_job(repo: Repo, caller: str, topic: str, key):
    """Create a job. Returns (job, created). With an Idempotency-Key a repeat returns the old job."""
    with _job_lock:  # check and create as one operation within this process
        if key:  # look up a previously used idempotency key
            existing = repo.find_job_by_key(key)  # search persisted jobs
            if existing is not None:  # duplicate request
                return existing, False  # do not schedule the background task again
        job = repo.add_job("report", topic, caller, key or None)  # save a new queued job
        return job, True  # allow the router to schedule the work


def run_report(engine, settings: Settings, provider: Provider, job_id: int) -> None:
    """The background work. It opens its own database session because the request is already over."""
    from sqlmodel import Session

    with Session(engine) as session:
        repo = Repo(session)
        job = repo.get_job(job_id)
        if not job:
            return
        repo.set_job(job_id, "running")  # queued -> running
        try:
            time.sleep(settings.report_delay_seconds)  # simulated long work
            passages = find_passages(settings, job.topic, 5)  # gather evidence
            summary = call_provider(settings, provider, f"Summarise: {job.topic}", passages)  # model call
            repo.set_job(job_id, "complete", result=summary)  # running -> complete
        except AppError as error:
            repo.set_job(job_id, "failed", error=error.message)  # safe message only
        except Exception:
            repo.set_job(job_id, "failed", error="Unexpected error")  # never leak internals
