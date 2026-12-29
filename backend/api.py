"""NOVA API: hardened FastAPI backend.
Production: python -m uvicorn api:app --host 127.0.0.1 --port 8000
Local dev:  python -m uvicorn api:app --reload --host 127.0.0.1 --port 8000
"""
import json
import queue
import threading
from threading import RLock
from typing import Optional

import groq
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, validator

import config
import tools
from brain import Brain
from database import Database, OwnershipError, UserMemory
from security import (
    RateLimiter,
    constant_time_equals,
    is_allowed_origin,
    sanitize_text,
    validate_conversation_id,
)

EMPTY_REPLY = "Sorry, I didn't get a response. Please try again."

db = Database()
db.bootstrap_admin_from_env()

rate_limiter = RateLimiter()
_stream_lock = threading.Lock()
_active_streams_global = 0
_active_streams_by_user = {}
_user_conv_locks = {}
_conv_locks_guard = RLock()


def _get_conv_lock(conversation_id: str) -> RLock:
    with _conv_locks_guard:
        lock = _user_conv_locks.get(conversation_id)
        if lock is None:
            if len(_user_conv_locks) > 2000:
                _user_conv_locks.clear()
            lock = RLock()
            _user_conv_locks[conversation_id] = lock
        return lock


def _client_ip(request: Request) -> str:
    # Do not trust spoofable X-Forwarded-For headers directly.
    return request.client.host if request.client and request.client.host else "unknown"


def _set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=config.SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        secure=config.COOKIE_SECURE,
        samesite="strict",
        max_age=config.SESSION_TTL_HOURS * 3600,
        path="/",
    )


def _clear_session_cookie(response: Response) -> None:
    response.delete_cookie(
        key=config.SESSION_COOKIE_NAME,
        httponly=True,
        secure=config.COOKIE_SECURE,
        samesite="strict",
        path="/",
    )


def _extract_token(request: Request):
    """Return (token, used_cookie)."""
    cookie_token = request.cookies.get(config.SESSION_COOKIE_NAME)
    if cookie_token:
        return cookie_token, True
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip(), False
    return None, False


def _enforce_rate_limit(scope: str, key: str, limit: int, window_seconds: int) -> None:
    allowed, retry_after = rate_limiter.check(scope, key, limit, window_seconds)
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Too many requests. Please wait and try again.",
            headers={"Retry-After": str(retry_after)},
        )


def _verify_origin(request: Request) -> None:
    origin = request.headers.get("origin", "")
    if origin and not is_allowed_origin(origin, config.CORS_ORIGINS):
        raise HTTPException(status_code=403, detail="Cross-origin request rejected.")


def get_current_session(request: Request):
    token, used_cookie = _extract_token(request)
    if not token:
        raise HTTPException(status_code=401, detail="Authentication required.")
    session = db.get_session(token)
    if not session:
        raise HTTPException(status_code=401, detail="Session expired or invalid. Please sign in again.")
    session["raw_token"] = token
    session["used_cookie"] = used_cookie
    return session


def require_user(request: Request, session=Depends(get_current_session)):
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        _verify_origin(request)
        if session["used_cookie"]:
            csrf = request.headers.get("x-csrf-token", "")
            if not csrf or not constant_time_equals(csrf, session["csrf_token"]):
                raise HTTPException(status_code=403, detail="Invalid or missing CSRF token.")
    return session


def require_admin(request: Request, session=Depends(require_user)):
    if session["user"]["role"] != "admin":
        db.log_event(
            "admin_access_denied",
            user_id=session["user"]["id"],
            ip=_client_ip(request),
            details=request.url.path,
        )
        raise HTTPException(status_code=403, detail="Administrator access required.")
    _enforce_rate_limit("admin", str(session["user"]["id"]), 30, 60)
    return session


def friendly_error(error):
    """Turn any failure into (status, safe message). Never includes secrets or tracebacks."""
    if isinstance(error, OwnershipError):
        return 404, "Conversation not found."
    if isinstance(error, groq.RateLimitError):
        return 429, "AI rate limit or quota has been reached. Please wait a little and try again."
    if isinstance(error, groq.AuthenticationError):
        return 503, "The AI service is temporarily unavailable due to a configuration issue."
    if isinstance(error, groq.APIConnectionError):
        return 503, "Could not reach the AI service. Please check connectivity."
    if isinstance(error, ValueError):
        if "GROQ_API_KEY" in str(error):
            return 503, "The AI service is not configured yet."
        if "limit reached" in str(error).lower():
            return 429, sanitize_text(str(error), 120, allow_newlines=False)
        return 400, "Invalid request."
    return 500, "NOVA ran into an unexpected error."


app = FastAPI(
    title="NOVA Assistant API",
    debug=config.API_DEBUG,
    docs_url="/docs" if config.API_DEBUG else None,
    redoc_url="/redoc" if config.API_DEBUG else None,
    openapi_url="/openapi.json" if config.API_DEBUG else None,
)


def _apply_security_headers(response: Response) -> Response:
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
    response.headers["Cross-Origin-Resource-Policy"] = "same-site"
    response.headers["Cache-Control"] = "no-store"
    if config.COOKIE_SECURE:
        response.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains"
    if "server" in response.headers:
        del response.headers["server"]
    return response


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    # Do not echo raw request inputs (which could include passwords).
    fields = []
    for err in exc.errors()[:5]:
        loc = ".".join(str(p) for p in err.get("loc", []) if p != "body")
        msg = err.get("msg", "Invalid value")
        fields.append(f"{loc}: {msg}" if loc else msg)
    resp = JSONResponse(status_code=422, content={"detail": "; ".join(fields) or "Invalid request payload."})
    return _apply_security_headers(resp)


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    resp = JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail},
        headers=dict(exc.headers or {}),
    )
    return _apply_security_headers(resp)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    print(f"NOVA unhandled error: {type(exc).__name__}")
    resp = JSONResponse(status_code=500, content={"detail": "Internal server error."})
    return _apply_security_headers(resp)


@app.middleware("http")
async def security_headers_and_limits(request: Request, call_next):
    # Enforce global IP rate limit (OPTIONS preflight exempted).
    if request.method != "OPTIONS":
        ip = _client_ip(request)
        allowed, retry_after = rate_limiter.check("global", ip, 120, 60)
        if not allowed:
            return _apply_security_headers(
                JSONResponse(
                    status_code=429,
                    content={"detail": "Too many requests. Please slow down."},
                    headers={"Retry-After": str(retry_after)},
                )
            )

    # Enforce request body size limit (both declared Content-Length and chunked/actual body).
    if request.method in ("POST", "PUT", "PATCH"):
        content_length = request.headers.get("content-length")
        if content_length:
            try:
                if int(content_length) > config.MAX_REQUEST_BYTES:
                    return _apply_security_headers(
                        JSONResponse(status_code=413, content={"detail": "Request body too large."})
                    )
            except ValueError:
                return _apply_security_headers(
                    JSONResponse(status_code=400, content={"detail": "Invalid Content-Length header."})
                )
        body = await request.body()
        if len(body) > config.MAX_REQUEST_BYTES:
            return _apply_security_headers(
                JSONResponse(status_code=413, content={"detail": "Request body too large."})
            )

    response = await call_next(request)
    return _apply_security_headers(response)


# Added after HTTP middleware so CORS headers wrap even 413/429 responses.
app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-CSRF-Token"],
    max_age=600,
)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=config.ALLOWED_HOSTS)


# ------------------------------------------------------------------ schemas (Pydantic v1)
class AuthCredentials(BaseModel):
    username: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=1, max_length=128)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=12, max_length=128)


class AdminCreateUserRequest(BaseModel):
    username: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=12, max_length=128)
    role: str = "user"

    @validator("role")
    def valid_role(cls, v):
        if v not in ("user", "admin"):
            raise ValueError("Role must be 'user' or 'admin'.")
        return v


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=5000)
    conversation_id: str = Field(min_length=1, max_length=64)
    persona: Optional[str] = None

    @validator("message")
    def clean_message(cls, v):
        cleaned = sanitize_text(v, 5000, allow_newlines=True)
        if not cleaned:
            raise ValueError("Message cannot be empty.")
        return cleaned

    @validator("conversation_id")
    def valid_cid(cls, v):
        return validate_conversation_id(v)

    @validator("persona")
    def valid_persona(cls, v):
        if v is None:
            return None
        if v not in config.PERSONAS:
            raise ValueError("Invalid persona.")
        return v


class RenameConversationRequest(BaseModel):
    title: str = Field(min_length=1, max_length=100)

    @validator("title")
    def clean_title(cls, v):
        cleaned = sanitize_text(v, 100, allow_newlines=False)
        if not cleaned:
            raise ValueError("Conversation name cannot be empty.")
        return cleaned


# ------------------------------------------------------------------ chat engine helper
def run_chat(user_id: int, req: ChatRequest, on_text=None, on_tool=None):
    conv_lock = _get_conv_lock(req.conversation_id)
    with conv_lock:
        # Raises OwnershipError if this conversation_id belongs to another user.
        existing = db.get_conversation_for_user(user_id, req.conversation_id)
        persona = existing["persona"] if existing else "friendly"
        if req.persona in config.PERSONAS:
            persona = req.persona
        history = existing["history"] if existing else []
        title = existing["title"] if existing else (req.message[:35] + ("..." if len(req.message) > 35 else ""))

        holder = {}

        def set_persona(name):
            name = sanitize_text(name, 30, allow_newlines=False).lower()
            if name not in config.PERSONAS:
                return f"Unknown persona. Options: {', '.join(config.PERSONAS)}."
            holder["brain"].persona = name
            return f"Switched to the {name} persona."

        user_memory = UserMemory(db, user_id)
        ctx = tools.ToolContext(
            memory=user_memory,
            notify=lambda message: print("NOVA timer alert triggered."),
            set_persona=set_persona,
        )
        brain = Brain(user_memory, ctx, persona=persona)
        brain.history = list(history)
        holder["brain"] = brain

        reply = brain.respond(
            req.message,
            on_sentence=lambda s: None,
            on_text=on_text,
            on_tool=on_tool,
        )
        db.save_conversation(user_id, req.conversation_id, brain.persona, brain.history, title=title)
        return (reply or EMPTY_REPLY), brain.persona


def _acquire_stream_slot(user_id: int) -> bool:
    global _active_streams_global
    with _stream_lock:
        user_count = _active_streams_by_user.get(user_id, 0)
        if _active_streams_global >= config.MAX_CONCURRENT_STREAMS_GLOBAL:
            return False
        if user_count >= config.MAX_CONCURRENT_STREAMS_PER_USER:
            return False
        _active_streams_global += 1
        _active_streams_by_user[user_id] = user_count + 1
        return True


def _release_stream_slot(user_id: int) -> None:
    global _active_streams_global
    with _stream_lock:
        _active_streams_global = max(0, _active_streams_global - 1)
        remaining = _active_streams_by_user.get(user_id, 1) - 1
        if remaining <= 0:
            _active_streams_by_user.pop(user_id, None)
        else:
            _active_streams_by_user[user_id] = remaining


# ------------------------------------------------------------------ public health routes
@app.get("/")
def home():
    return {"message": "NOVA API"}


@app.get("/status")
def status():
    # Minimal public health check only — no model, API key state, or counts exposed.
    return {"status": "ok"}


# ------------------------------------------------------------------ authentication routes
@app.get("/auth/status")
def auth_status(request: Request):
    token, _ = _extract_token(request)
    session = db.get_session(token) if token else None
    return {
        "setup_required": db.count_users() == 0,
        "signup_enabled": config.ALLOW_SIGNUP,
        "authenticated": session is not None,
    }


@app.post("/auth/setup")
def auth_setup(req: AuthCredentials, request: Request, response: Response):
    _verify_origin(request)
    ip = _client_ip(request)
    _enforce_rate_limit("setup", ip, 5, 3600)
    try:
        user = db.create_initial_admin(req.username, req.password)
    except PermissionError:
        raise HTTPException(status_code=403, detail="Initial setup has already been completed.")
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err))

    token, csrf_token, _ = db.create_session(user["id"], ip=ip, user_agent=request.headers.get("user-agent", ""))
    _set_session_cookie(response, token)
    db.log_event("admin_setup_complete", user_id=user["id"], ip=ip, details="Initial admin account created")
    return {"user": {"id": user["id"], "username": user["username"], "role": user["role"]}, "csrf_token": csrf_token}


@app.post("/auth/register")
def auth_register(req: AuthCredentials, request: Request, response: Response):
    _verify_origin(request)
    ip = _client_ip(request)
    _enforce_rate_limit("register", ip, 5, 3600)
    if db.count_users() == 0:
        raise HTTPException(status_code=403, detail="Complete initial admin setup first.")
    if not config.ALLOW_SIGNUP:
        raise HTTPException(status_code=403, detail="Public sign-up is disabled.")
    try:
        user = db.create_user(req.username, req.password, role="user")
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err))

    token, csrf_token, _ = db.create_session(user["id"], ip=ip, user_agent=request.headers.get("user-agent", ""))
    _set_session_cookie(response, token)
    db.log_event("user_registered", user_id=user["id"], ip=ip)
    return {"user": {"id": user["id"], "username": user["username"], "role": user["role"]}, "csrf_token": csrf_token}


@app.post("/auth/login")
def auth_login(req: AuthCredentials, request: Request, response: Response):
    _verify_origin(request)
    ip = _client_ip(request)
    _enforce_rate_limit("login", ip, 5, 60)

    user, err = db.authenticate_user(req.username, req.password)
    if err == "locked":
        db.log_event("login_locked", ip=ip, details=f"Locked account attempt for {sanitize_text(req.username, 32, False)}")
        raise HTTPException(status_code=429, detail="Account temporarily locked due to repeated failed attempts. Try again later.")
    if not user:
        db.log_event("login_failed", ip=ip, details=f"Failed login for {sanitize_text(req.username, 32, False)}")
        raise HTTPException(status_code=401, detail="Invalid username or password.")

    token, csrf_token, _ = db.create_session(user["id"], ip=ip, user_agent=request.headers.get("user-agent", ""))
    _set_session_cookie(response, token)
    db.log_event("login_success", user_id=user["id"], ip=ip)
    return {"user": user, "csrf_token": csrf_token}


@app.post("/auth/logout")
def auth_logout(request: Request, response: Response, session=Depends(require_user)):
    db.revoke_session(session["raw_token"])
    _clear_session_cookie(response)
    db.log_event("logout", user_id=session["user"]["id"], ip=_client_ip(request))
    return {"message": "Signed out."}


@app.get("/auth/me")
def auth_me(session=Depends(get_current_session)):
    return {"user": session["user"], "csrf_token": session["csrf_token"]}


@app.post("/auth/change-password")
def auth_change_password(req: ChangePasswordRequest, request: Request, session=Depends(require_user)):
    ip = _client_ip(request)
    _enforce_rate_limit("change_pw", str(session["user"]["id"]), 5, 300)
    try:
        changed = db.change_password(
            session["user"]["id"],
            req.current_password,
            req.new_password,
            keep_token_hash=session["token_hash"],
        )
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err))
    if not changed:
        db.log_event("password_change_failed", user_id=session["user"]["id"], ip=ip)
        raise HTTPException(status_code=401, detail="Current password is incorrect.")
    db.log_event("password_changed", user_id=session["user"]["id"], ip=ip)
    return {"message": "Password updated. Other active sessions have been signed out."}


# ------------------------------------------------------------------ authenticated user routes
@app.get("/status/details")
def status_details(session=Depends(require_user)):
    user_id = session["user"]["id"]
    return {
        "status": "NOVA is running",
        "model": config.LLM_MODEL,
        "has_api_key": bool(config.GROQ_KEY),
        "personas": {k: v["label"] for k, v in config.PERSONAS.items()},
        "saved_conversations": db.count_user_conversations(user_id),
    }


@app.get("/conversations")
def list_conversations(session=Depends(require_user)):
    return {"conversations": db.list_conversations(session["user"]["id"])}


@app.patch("/conversations/{conversation_id}")
def rename_conversation(conversation_id: str, req: RenameConversationRequest, session=Depends(require_user)):
    try:
        updated = db.rename_conversation(session["user"]["id"], conversation_id, req.title)
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err))
    if not updated:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    return {"message": "Conversation renamed."}


@app.delete("/conversations/{conversation_id}")
def delete_conversation(conversation_id: str, request: Request, session=Depends(require_user)):
    try:
        cid = validate_conversation_id(conversation_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid conversation ID.")
    deleted = db.delete_conversation(session["user"]["id"], cid)
    if not deleted:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    db.log_event("conversation_deleted", user_id=session["user"]["id"], ip=_client_ip(request), details=cid)
    return {"message": "Conversation deleted successfully."}


@app.get("/memory")
def get_memory(session=Depends(require_user)):
    um = UserMemory(db, session["user"]["id"])
    return {
        "facts": um.list_facts_with_ids(),
        "notes": um.notes(),
        "todos": um.todos(include_done=True),
    }


@app.delete("/memory/facts/{fact_id}")
def delete_memory_fact(fact_id: int, session=Depends(require_user)):
    um = UserMemory(db, session["user"]["id"])
    if not um.delete_fact_by_id(fact_id):
        raise HTTPException(status_code=404, detail="Fact not found.")
    return {"message": "Fact deleted."}


@app.post("/chat")
def chat(req: ChatRequest, request: Request, session=Depends(require_user)):
    user_id = session["user"]["id"]
    ip = _client_ip(request)
    _enforce_rate_limit("chat_user", str(user_id), 20, 60)
    _enforce_rate_limit("chat_ip", ip, 30, 60)
    try:
        reply, persona = run_chat(user_id, req)
        return {"reply": reply, "persona": persona}
    except Exception as error:
        status_code, message = friendly_error(error)
        print(f"NOVA chat error: {type(error).__name__}")
        raise HTTPException(status_code=status_code, detail=message)


@app.post("/chat/stream")
def chat_stream(req: ChatRequest, request: Request, session=Depends(require_user)):
    """Server-Sent Events: token, tool, done, error."""
    user_id = session["user"]["id"]
    ip = _client_ip(request)
    _enforce_rate_limit("chat_user", str(user_id), 20, 60)
    _enforce_rate_limit("chat_ip", ip, 30, 60)

    # Reject hijacking another user's conversation ID before opening a stream.
    try:
        db.get_conversation_for_user(user_id, req.conversation_id)
    except OwnershipError:
        raise HTTPException(status_code=404, detail="Conversation not found.")

    if not _acquire_stream_slot(user_id):
        raise HTTPException(status_code=429, detail="Too many active responses. Please wait for the current one to finish.")

    events = queue.Queue()

    def worker():
        try:
            reply, persona = run_chat(
                user_id,
                req,
                on_text=lambda t: events.put({"type": "token", "text": t}),
                on_tool=lambda name, args: events.put({"type": "tool", "name": sanitize_text(str(name), 60, False)}),
            )
            events.put({"type": "done", "reply": reply, "persona": persona})
        except Exception as error:
            status_code, message = friendly_error(error)
            print(f"NOVA stream error: {type(error).__name__}")
            events.put({"type": "error", "status": status_code, "message": message})
        finally:
            _release_stream_slot(user_id)
            events.put(None)

    threading.Thread(target=worker, daemon=True).start()

    def stream():
        while True:
            try:
                event = events.get(timeout=60)
            except queue.Empty:
                yield f"data: {json.dumps({'type': 'error', 'status': 504, 'message': 'Response timed out.'})}\n\n"
                break
            if event is None:
                break
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ------------------------------------------------------------------ protected admin routes
@app.get("/admin/overview")
def admin_overview(session=Depends(require_admin)):
    return {
        "stats": db.overview_stats(),
        "security": {
            "debug_mode": config.API_DEBUG,
            "cookie_secure": config.COOKIE_SECURE,
            "signup_enabled": config.ALLOW_SIGNUP,
            "browser_tools_enabled": config.ENABLE_BROWSER_TOOLS,
            "cors_origins": config.CORS_ORIGINS,
        },
        "has_api_key": bool(config.GROQ_KEY),
    }


@app.get("/admin/users")
def admin_list_users(session=Depends(require_admin)):
    return {"users": db.list_users()}


@app.post("/admin/users")
def admin_create_user(req: AdminCreateUserRequest, request: Request, session=Depends(require_admin)):
    try:
        user = db.create_user(req.username, req.password, role=req.role)
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err))
    db.log_event(
        "admin_created_user",
        user_id=session["user"]["id"],
        ip=_client_ip(request),
        details=f"Created {user['username']} ({user['role']})",
    )
    return {"user": user}


@app.delete("/admin/users/{user_id}")
def admin_delete_user(user_id: int, request: Request, session=Depends(require_admin)):
    if int(user_id) == int(session["user"]["id"]):
        raise HTTPException(status_code=400, detail="You cannot delete your own administrator account.")
    if not db.delete_user(user_id):
        raise HTTPException(status_code=404, detail="User not found.")
    db.log_event(
        "admin_deleted_user",
        user_id=session["user"]["id"],
        ip=_client_ip(request),
        details=f"Deleted user id={int(user_id)}",
    )
    return {"message": "User deleted."}


@app.get("/admin/audit-logs")
def admin_audit_logs(limit: int = 50, session=Depends(require_admin)):
    return {"logs": db.get_audit_logs(limit=limit)}
