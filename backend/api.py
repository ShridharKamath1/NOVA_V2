"""NOVA API: FastAPI backend. Run:  python -m uvicorn api:app --reload --port 8000"""
import json
import queue
import threading
from threading import RLock
from typing import Optional

import groq
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

import config
import tools
from brain import Brain
from memory import Memory

# Personal memory is shared by every conversation.
memory = Memory()

# Each conversation gets its own Brain (its own history).
brains = {}
CONVERSATIONS_FILE = config.DATA_DIR / "conversations.json"
lock = RLock()

EMPTY_REPLY = "Sorry, I didn't get a response. Please try again."


def load_conversations():
    if not CONVERSATIONS_FILE.exists():
        return {}
    try:
        data = json.loads(CONVERSATIONS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (ValueError, OSError):
        print("NOVA: could not load saved conversations.")
        return {}


saved_conversations = load_conversations()


def save_conversations():
    """Atomic save: write a .tmp file, then replace the real one."""
    data = dict(saved_conversations)
    for cid, brain in brains.items():
        data[cid] = {"persona": brain.persona, "history": brain.history}
    tmp = CONVERSATIONS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(CONVERSATIONS_FILE)


def get_brain(conversation_id):
    if conversation_id in brains:
        return brains[conversation_id]

    saved = saved_conversations.get(conversation_id, {})
    persona = saved.get("persona", "friendly")
    if persona not in config.PERSONAS:
        persona = "friendly"

    holder = {}

    def set_persona(name):
        name = name.lower().strip()
        if name not in config.PERSONAS:
            return f"Unknown persona. Options: {', '.join(config.PERSONAS)}."
        holder["brain"].persona = name
        return f"Switched to the {name} persona."

    ctx = tools.ToolContext(
        memory=memory,
        notify=lambda message: print(f"NOVA alert: {message}"),
        set_persona=set_persona,
    )
    brain = Brain(memory, ctx, persona=persona)
    history = saved.get("history", [])
    if isinstance(history, list):
        brain.history = history
    holder["brain"] = brain
    brains[conversation_id] = brain
    return brain


def friendly_error(error):
    """Turn any failure into (status, safe message). Never includes secrets."""
    if isinstance(error, groq.RateLimitError):
        return 429, "Groq's rate limit or quota has been reached. Please wait a little and try again. Your conversation is safe."
    if isinstance(error, groq.AuthenticationError):
        return 401, "The Groq API key is missing or invalid. Check GROQ_API_KEY in backend/.env."
    if isinstance(error, groq.APIConnectionError):
        return 503, "I couldn't reach Groq. Please check your internet connection."
    if isinstance(error, ValueError):
        return 500, str(error)  # e.g. "GROQ_API_KEY is missing"
    return 500, "NOVA ran into an unexpected error."


app = FastAPI(title="NOVA Assistant API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=5000)
    conversation_id: str = Field(min_length=1, max_length=100)
    persona: Optional[str] = None


def run_chat(req, on_text=None, on_tool=None):
    with lock:
        brain = get_brain(req.conversation_id)
        if req.persona in config.PERSONAS:
            brain.persona = req.persona
        reply = brain.respond(
            req.message.strip(),
            on_sentence=lambda s: None,
            on_text=on_text,
            on_tool=on_tool,
        )
        save_conversations()
        return (reply or EMPTY_REPLY), brain.persona


def check_message(req):
    if not req.message.strip():
        raise HTTPException(status_code=400, detail="Message cannot be empty.")


@app.get("/")
def home():
    return {"message": "Welcome to NOVA API!"}


@app.get("/status")
def status():
    return {
        "status": "NOVA is running",
        "model": config.LLM_MODEL,
        "has_api_key": bool(config.GROQ_KEY),  # a yes/no only, never the key
        "personas": {k: v["label"] for k, v in config.PERSONAS.items()},
        "saved_conversations": len(saved_conversations) + len(set(brains) - set(saved_conversations)),
    }


@app.post("/chat")
def chat(req: ChatRequest):
    check_message(req)
    try:
        reply, persona = run_chat(req)
        return {"reply": reply, "persona": persona}
    except Exception as error:
        status_code, message = friendly_error(error)
        print(f"NOVA error: {type(error).__name__}")
        raise HTTPException(status_code=status_code, detail=message)


@app.post("/chat/stream")
def chat_stream(req: ChatRequest):
    """Server-Sent Events: token, tool, done, error."""
    check_message(req)
    events = queue.Queue()

    def worker():
        try:
            reply, persona = run_chat(
                req,
                on_text=lambda t: events.put({"type": "token", "text": t}),
                on_tool=lambda name, args: events.put({"type": "tool", "name": name}),
            )
            events.put({"type": "done", "reply": reply, "persona": persona})
        except Exception as error:
            status_code, message = friendly_error(error)
            print(f"NOVA error: {type(error).__name__}")
            events.put({"type": "error", "status": status_code, "message": message})
        finally:
            events.put(None)

    threading.Thread(target=worker, daemon=True).start()

    def stream():
        while True:
            event = events.get()
            if event is None:
                break
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.delete("/conversations/{conversation_id}")
def delete_conversation(conversation_id: str):
    with lock:
        brains.pop(conversation_id, None)
        saved_conversations.pop(conversation_id, None)
        try:
            save_conversations()
        except Exception as error:
            print(f"NOVA delete error: {type(error).__name__}")
            raise HTTPException(status_code=500, detail="Could not delete saved conversation.")
    return {"message": "Conversation deleted successfully."}


@app.get("/memory")
def get_memory():
    """Shared personal facts (for a future memory-management UI)."""
    return {"facts": memory.facts}
