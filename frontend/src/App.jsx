const { useState, useRef, useEffect } = React;


const API = window.NOVA_API_URL || "http://127.0.0.1:8000";
const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
const PERSONAS = [
  { id: "friendly", label: "Friendly" },
  { id: "professional", label: "Professional" },
  { id: "tutor", label: "Tutor" },
  { id: "witty", label: "Witty" },
];

class ApiError extends Error {}

const uid = () => Date.now().toString(36) + Math.random().toString(36).slice(2, 7);
const clip = (t) => (t.length > 35 ? t.slice(0, 35) + "..." : t);
const createChat = () => ({
  id: uid(),
  title: "New chat",
  messages: [],
  updatedAt: Date.now(),
  persona: "friendly",
});

/* ---------- speech helpers ---------- */
const isIN = (v) => v.lang.replace("_", "-") === "en-IN";

function pickVoice() {
  const v = window.speechSynthesis.getVoices();
  return (
    v.find((x) => x.name.includes("Neerja") && isIN(x)) ||
    v.find((x) => x.name.includes("Neerja")) ||
    v.find(isIN) ||
    v.find((x) => x.lang.startsWith("en")) ||
    null
  );
}

function stripMarkdown(t) {
  return t
    .replace(/```[\s\S]*?```/g, " code block. ")
    .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
    .replace(/[`*_#>]/g, "")
    .replace(/\s+/g, " ")
    .trim();
}

// Chrome stops long utterances after ~15s, so speak in sentence-sized chunks.
function splitForSpeech(t) {
  const sentences = t.match(/[^.!?à¥¤]+[.!?à¥¤]*\s*/g) || [t];
  const chunks = [];
  let cur = "";
  for (const s of sentences) {
    if ((cur + s).length > 180 && cur) {
      chunks.push(cur.trim());
      cur = s;
    } else cur += s;
  }
  if (cur.trim()) chunks.push(cur.trim());
  return chunks;
}

/* ---------- tiny markdown renderer (no dependency) ---------- */
function inline(text) {
  return text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g).map((p, i) => {
    if (p.length > 4 && p.startsWith("**") && p.endsWith("**")) return <strong key={i}>{p.slice(2, -2)}</strong>;
    if (p.length > 2 && p.startsWith("`") && p.endsWith("`")) return <code key={i}>{p.slice(1, -1)}</code>;
    return p;
  });
}

function TextBlock({ text }) {
  const out = [];
  let list = null;
  text.split("\n").forEach((line) => {
    const m = line.match(/^\s*(?:[-*]|\d+\.)\s+(.*)/);
    if (m) {
      if (!list) {
        list = [];
        out.push({ list });
      }
      list.push(m[1]);
    } else {
      list = null;
      if (line.trim()) out.push({ p: line.replace(/^#{1,6}\s+/, "") });
    }
  });
  return out.map((b, i) =>
    b.list ? (
      <ul key={i}>{b.list.map((li, j) => <li key={j}>{inline(li)}</li>)}</ul>
    ) : (
      <p key={i}>{inline(b.p)}</p>
    )
  );
}

function Markdown({ text }) {
  return text.split("```").map((b, i) =>
    i % 2 ? <pre key={i}><code>{b.replace(/^[\w-]*\n/, "")}</code></pre> : <TextBlock key={i} text={b} />
  );
}

/* ---------- app ---------- */
function App() {
  const [chats, setChats] = useState(() => {
    try {
      const saved = JSON.parse(localStorage.getItem("nova_chats"));
      if (Array.isArray(saved) && saved.length > 0) return saved;
    } catch { /* fall through */ }
    return [createChat()];
  });
  const [activeChatId, setActiveChatId] = useState(() => localStorage.getItem("nova_active_chat"));
  const [message, setMessage] = useState("");
  const [loading, setLoading] = useState(false);
  const [listening, setListening] = useState(false);
  const [speaking, setSpeaking] = useState(false);
  const [conversationMode, setConversationMode] = useState(false);
  const [speakReplies, setSpeakReplies] = useState(() => localStorage.getItem("nova_speak") !== "off");
  const [notice, setNotice] = useState("");
  const [activity, setActivity] = useState("");
  const [online, setOnline] = useState(true);
  const [drawer, setDrawer] = useState(false);

  const bottomRef = useRef(null);
  const inputRef = useRef(null);
  const recRef = useRef(null);
  const busyRef = useRef(false);
  const speakingRef = useRef(false);
  const speechIdRef = useRef(0);
  const conversationModeRef = useRef(false);
  const speakRepliesRef = useRef(speakReplies);
  const sendRef = useRef(null);
  const listenRef = useRef(null);

  const activeChat = chats.find((c) => c.id === activeChatId) || chats[0];
  const messages = activeChat?.messages || [];
  const persona = activeChat?.persona || "friendly";

  useEffect(() => { localStorage.setItem("nova_chats", JSON.stringify(chats)); }, [chats]);
  useEffect(() => { if (activeChat) localStorage.setItem("nova_active_chat", activeChat.id); }, [activeChat]);
  useEffect(() => { bottomRef.current?.scrollIntoView({ behavior: "auto" }); }, [messages, loading]);
  useEffect(() => {
    speakRepliesRef.current = speakReplies;
    localStorage.setItem("nova_speak", speakReplies ? "on" : "off");
  }, [speakReplies]);

  // Warm up the browser voice list and check the backend.
  useEffect(() => {
    window.speechSynthesis?.getVoices();
    const ping = () =>
      fetch(`${API}/status`).then((r) => setOnline(r.ok)).catch(() => setOnline(false));
    ping();
    const t = setInterval(ping, 15000);
    return () => { clearInterval(t); window.speechSynthesis?.cancel(); };
  }, []);

  useEffect(() => {
    const el = inputRef.current;
    if (el) { el.style.height = "auto"; el.style.height = Math.min(el.scrollHeight, 140) + "px"; }
  }, [message]);

  /* ----- chat state helpers (by id, so switching chats mid-reply is safe) ----- */
  const patchChat = (id, fn) =>
    setChats((prev) => prev.map((c) => (c.id === id ? { ...fn(c), updatedAt: Date.now() } : c)));
  const patchLast = (id, patch) =>
    patchChat(id, (c) => {
      const msgs = c.messages.slice();
      msgs[msgs.length - 1] = { ...msgs[msgs.length - 1], ...patch };
      return { ...c, messages: msgs };
    });

  /* ----- speech output ----- */
  const stopSpeaking = () => {
    speechIdRef.current++;
    window.speechSynthesis?.cancel();
    speakingRef.current = false;
    setSpeaking(false);
  };

  const speak = (text) =>
    new Promise((resolve) => {
      const synth = window.speechSynthesis;
      const clean = stripMarkdown(text);
      if (!synth || !clean) return resolve();
      synth.cancel();
      const id = ++speechIdRef.current;
      const chunks = splitForSpeech(clean);
      const voice = pickVoice();
      speakingRef.current = true;
      setSpeaking(true);

      const finish = () => {
        if (id === speechIdRef.current) { speakingRef.current = false; setSpeaking(false); }
        resolve();
      };
      const next = (i) => {
        if (id !== speechIdRef.current || i >= chunks.length) return finish();
        const u = new SpeechSynthesisUtterance(chunks[i]);
        if (voice) u.voice = voice;
        u.lang = "en-IN";
        u.onend = () => next(i + 1);
        u.onerror = finish;
        synth.speak(u);
      };
      next(0);
    });

  /* ----- speech input ----- */
  const cancelListening = () => {
    const r = recRef.current;
    if (r) { r.onend = null; r.onresult = null; r.onerror = null; try { r.abort(); } catch { /* ignore */ } }
    recRef.current = null;
    setListening(false);
  };

  const endHandsFree = () => {
    conversationModeRef.current = false;
    setConversationMode(false);
    cancelListening();
  };

  const startListening = () => {
    if (!SR) { setNotice("Speech recognition isn't supported in this browser. Please use Chrome or Edge."); return; }
    // Never listen while NOVA is speaking or thinking, and never run two sessions.
    if (recRef.current || busyRef.current || speakingRef.current) return;

    const rec = new SR();
    rec.lang = "en-IN";
    rec.continuous = false;
    rec.interimResults = true;
    let finalText = "";

    rec.onstart = () => setListening(true);
    rec.onresult = (e) => {
      let interim = "";
      for (let i = e.resultIndex; i < e.results.length; i++) {
        if (e.results[i].isFinal) finalText += e.results[i][0].transcript;
        else interim += e.results[i][0].transcript;
      }
      setMessage((finalText + interim).trim());
    };
    rec.onerror = (e) => {
      if (e.error === "not-allowed" || e.error === "service-not-allowed") {
        setNotice("Microphone permission was denied. Allow it in the address bar and try again.");
        endHandsFree();
      } else if (e.error === "audio-capture") {
        setNotice("No microphone was found.");
        endHandsFree();
      } else if (e.error !== "no-speech" && e.error !== "aborted") {
        setNotice(`Speech recognition error: ${e.error}`);
      }
    };
    rec.onend = () => {
      recRef.current = null;
      setListening(false);
      const text = finalText.trim();
      if (text) { sendRef.current(text); return; }
      if (conversationModeRef.current) {
        if (!busyRef.current && !speakingRef.current) setTimeout(() => listenRef.current(), 400);
      } else {
        setNotice("I didn't catch that. Please try again.");
      }
    };

    recRef.current = rec;
    try { rec.start(); } catch { recRef.current = null; }
  };

  const toggleHandsFree = () => {
    if (conversationModeRef.current) {
      endHandsFree();
      stopSpeaking();
      return;
    }
    conversationModeRef.current = true;
    setConversationMode(true);
    setNotice("");
    if (!busyRef.current) { stopSpeaking(); startListening(); }
  };

  /* ----- sending ----- */
  const sendMessage = async (spoken) => {
    const text = (spoken ?? message).trim();
    if (!text || busyRef.current || !activeChat) return;
    const chatId = activeChat.id;

    busyRef.current = true;
    setLoading(true);
    setNotice("");
    setActivity("");
    setMessage("");
    stopSpeaking();
    patchChat(chatId, (c) => ({
      ...c,
      title: c.title === "New chat" ? clip(text) : c.title,
      messages: [...c.messages, { text, sender: "user" }, { text: "", sender: "assistant", streaming: true }],
    }));

    let reply = "";
    let failed = false;
    try {
      const res = await fetch(`${API}/chat/stream`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: text, conversation_id: chatId, persona }),
      });
      if (!res.ok || !res.body) throw new Error("request failed");

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        let idx;
        while ((idx = buf.indexOf("\n\n")) >= 0) {
          const raw = buf.slice(0, idx);
          buf = buf.slice(idx + 2);
          if (!raw.startsWith("data: ")) continue;
          const ev = JSON.parse(raw.slice(6));
          if (ev.type === "token") {
            reply += ev.text;
            patchLast(chatId, { text: reply });
          } else if (ev.type === "tool") {
            setActivity(`Using ${ev.name.replace(/_/g, " ")}...`);
          } else if (ev.type === "done") {
            reply = ev.reply;
            patchLast(chatId, { text: reply });
            if (ev.persona) patchChat(chatId, (c) => ({ ...c, persona: ev.persona }));
          } else if (ev.type === "error") {
            throw new ApiError(ev.message);
          }
        }
      }
    } catch (err) {
      failed = true;
      reply = "";
      patchLast(chatId, {
        text: err instanceof ApiError ? err.message : "I couldn't connect to my brain. Please check that the backend is running.",
        error: true,
      });
    } finally {
      patchLast(chatId, { streaming: false });
      busyRef.current = false;
      setLoading(false);
      setActivity("");
    }

    if (failed) {
      if (conversationModeRef.current) endHandsFree(); // don't loop on a failing request
      return;
    }
    if (speakRepliesRef.current || conversationModeRef.current) {
      await speak(reply);
    }
    if (conversationModeRef.current) listenRef.current();
  };

  sendRef.current = sendMessage;
  listenRef.current = startListening;

  /* ----- conversation management ----- */
  const resetVoice = () => {
    endHandsFree();
    stopSpeaking();
  };

  const newChat = () => {
    resetVoice();
    setMessage("");
    const chat = createChat();
    setChats((prev) => [chat, ...prev]);
    setActiveChatId(chat.id);
    setDrawer(false);
  };

  const openChat = (id) => {
    resetVoice();
    setMessage("");
    setActiveChatId(id);
    setDrawer(false);
  };

  const renameChat = (id) => {
    const chat = chats.find((c) => c.id === id);
    if (!chat) return;
    const name = window.prompt("Enter a new conversation name:", chat.title);
    if (name === null) return;
    if (!name.trim()) { alert("Conversation name cannot be empty."); return; }
    setChats((prev) => prev.map((c) => (c.id === id ? { ...c, title: name.trim() } : c)));
  };

  const deleteChat = async (id) => {
    const chat = chats.find((c) => c.id === id);
    if (!chat || !window.confirm(`Delete "${chat.title}"?`)) return;
    try {
      const res = await fetch(`${API}/conversations/${encodeURIComponent(id)}`, { method: "DELETE" });
      if (!res.ok) throw new Error("delete failed");
    } catch {
      alert("Could not delete the conversation. Please check that NOVA's backend is running.");
      return;
    }
    if (id === activeChat.id) resetVoice();
    const remaining = chats.filter((c) => c.id !== id);
    if (remaining.length === 0) {
      const fresh = createChat();
      setChats([fresh]);
      setActiveChatId(fresh.id);
    } else {
      setChats(remaining);
      if (id === activeChat.id) setActiveChatId(remaining[0].id);
    }
  };

  const changePersona = (id) => patchChat(activeChat.id, (c) => ({ ...c, persona: id }));

  const sorted = chats.slice().sort((a, b) => b.updatedAt - a.updatedAt);
  const lastIsEmptyStreaming = (m) => m.streaming && !m.text;

  return (
    <div className="app">
      {drawer && <div className="overlay" onClick={() => setDrawer(false)} />}

      <aside className={`sidebar ${drawer ? "open" : ""}`}>
        <div className="brand">
          <img src="\public\nova_logo.png" alt="NOVA Logo" className="brand-icon"/>
          <span>NOVA</span>
        </div>
        <button className="new-chat" onClick={newChat}><span>＋</span> New chat</button>

        <p className="sidebar-heading">RECENT CHATS</p>
        <div className="chat-history">
          {sorted.map((chat) => (
            <div
              key={chat.id}
              className={`history-item ${chat.id === activeChat.id ? "selected" : ""}`}
              onClick={() => openChat(chat.id)}
            >
              <span className="history-title">{chat.title}</span>
              <div className="history-actions">
                <button title="Rename conversation" onClick={(e) => { e.stopPropagation(); renameChat(chat.id); }}>✎</button>
                <button className="del" title="Delete conversation" onClick={(e) => { e.stopPropagation(); deleteChat(chat.id); }}>×</button>
              </div>
            </div>
          ))}
        </div>

        <div className="sidebar-bottom">
          <div className="profile">
            <div className="profile-avatar">N</div>
            <div><p>NOVA Assistant</p><span>Personal AI</span></div>
          </div>
        </div>
      </aside>

      <main className="main">
        <header className="topbar">
          <button className="menu" onClick={() => setDrawer(true)} aria-label="Open conversations">â˜°</button>
          <span className="model-name">NOVA </span>

          <div className="top-controls">
            <label className="persona">
              <span>Persona</span>
              <select value={persona} onChange={(e) => changePersona(e.target.value)}>
                {PERSONAS.map((p) => <option key={p.id} value={p.id}>{p.label}</option>)}
              </select>
            </label>
            <button
              className={`top-btn ${speakReplies ? "on" : ""}`}
              onClick={() => { if (speakReplies) stopSpeaking(); setSpeakReplies(!speakReplies); }}
              title={speakReplies ? "Spoken replies on" : "Spoken replies off"}
            >
              {speakReplies ? "🔊" : "🔇"}
            </button>
            <div className="online-status"><span className={online ? "" : "off"}></span>{online ? "Online" : "Offline"}</div>
          </div>
        </header>

        <section className="chat-area">
          {messages.length === 0 ? (
            <div className="welcome">
              <div className="welcome-icon">✳</div>
              <h1>What can I help you with?</h1>
              <p>Type a message, or tap the microphone to talk to NOVA.</p>
            </div>
          ) : (
            <div className="messages">
              {messages.map((msg, i) => (
                <div key={i} className={`message-row ${msg.sender}`}>
                  {msg.sender === "assistant" && <div className="assistant-avatar">✳</div>}
                  <div className={`message ${msg.sender} ${msg.error ? "error" : ""}`}>
                    {msg.sender === "assistant" && <div className="message-label">NOVA</div>}
                    {msg.sender === "user" ? msg.text : lastIsEmptyStreaming(msg) ? (
                      <div className="typing"><span></span><span></span><span></span></div>
                    ) : (
                      <Markdown text={msg.text} />
                    )}
                    {msg.sender === "assistant" && lastIsEmptyStreaming(msg) && activity && (
                      <div className="activity">{activity}</div>
                    )}
                  </div>
                </div>
              ))}
              <div ref={bottomRef} />
            </div>
          )}
        </section>

        <footer className="composer-section">
          {notice && <div className="notice" onClick={() => setNotice("")}>{notice}</div>}

          {(conversationMode || speaking) && (
            <div className="listening-status">
              <span className={listening ? "pulse" : ""}></span>
              {speaking ? "Speaking..." : listening ? "Listening to you..." : loading ? "Thinking..." : "Hands-free mode is on"}
              {speaking && <button onClick={stopSpeaking}>Stop speaking</button>}
              {conversationMode && <button className="end" onClick={toggleHandsFree}>End hands-free</button>}
            </div>
          )}

          <div className="composer">
            <textarea
              ref={inputRef}
              rows={1}
              value={message}
              onChange={(e) => setMessage(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); sendMessage(); }
              }}
              placeholder={listening ? "Listening..." : "Message NOVA..."}
              disabled={loading}
            />
            <div className="composer-actions">
              <button
                className={`tool-button ${listening && !conversationMode ? "active" : ""}`}
                onClick={() => (listening ? recRef.current?.stop() : startListening())}
                disabled={loading || conversationMode}
                title={listening ? "Stop listening" : "Voice input"}
              >🎙</button>
              <button
                className={`tool-button ${conversationMode ? "active" : ""}`}
                onClick={toggleHandsFree}
                title="Hands-free conversation"
              >♾</button>
              <button className="send-button" onClick={() => sendMessage()} disabled={loading || !message.trim()} title="Send">↑</button>
            </div>
          </div>
          <p className="composer-note">NOVA can make mistakes. Check important information.</p>
        </footer>
      </main>
    </div>
  );
}

ReactDOM.createRoot(document.getElementById("root")).render(<React.StrictMode><App /></React.StrictMode>);

