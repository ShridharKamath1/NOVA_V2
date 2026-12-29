const { useState, useRef, useEffect } = React;

function resolveApiUrl() {
  const fallback = `http://${window.location.hostname || "127.0.0.1"}:8000`;
  const raw = window.NOVA_API_URL;
  if (!raw || typeof raw !== "string") return fallback;
  try {
    const parsed = new URL(raw, window.location.origin);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return fallback;
    return parsed.origin;
  } catch {
    return fallback;
  }
}

const API = resolveApiUrl();
const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
const PERSONAS = [
  { id: "friendly", label: "Friendly" },
  { id: "professional", label: "Professional" },
  { id: "tutor", label: "Tutor" },
  { id: "witty", label: "Witty" },
];

class ApiError extends Error {}

const sanitizeText = (value, maxLen, allowNewlines = false) => {
  if (typeof value !== "string") return "";
  const cleaned = value.replace(
    allowNewlines ? /[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/g : /[\x00-\x1f\x7f]/g,
    ""
  );
  return cleaned.slice(0, maxLen);
};

const uid = () => {
  const bytes = new Uint8Array(9);
  window.crypto.getRandomValues(bytes);
  return "c_" + Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
};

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
  const sentences = t.match(/[^.!?।]+[.!?।]*\s*/g) || [t];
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

/* ---------- safe markdown renderer (React nodes only, no raw HTML) ---------- */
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
  return String(text || "").split("```").map((b, i) =>
    i % 2 ? <pre key={i}><code>{b.replace(/^[\w-]*\n/, "")}</code></pre> : <TextBlock key={i} text={b} />
  );
}

/* ---------- auth screen ---------- */
function AuthScreen({ setupRequired, signupEnabled, onAuthenticated }) {
  const [mode, setMode] = useState(setupRequired ? "setup" : "login");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    if (setupRequired) setMode("setup");
    else if (mode === "setup") setMode("login");
  }, [setupRequired]);

  const handleSubmit = async (e) => {
    e.preventDefault();
    setError("");
    const cleanUser = sanitizeText(username, 32, false).trim().toLowerCase();
    if (!/^[a-zA-Z0-9_.-]{3,32}$/.test(cleanUser)) {
      setError("Username must be 3-32 characters (letters, numbers, '.', '_', or '-').");
      return;
    }
    if (mode !== "login") {
      if (password.length < 12) {
        setError("Password must be at least 12 characters long.");
        return;
      }
      if (password !== confirmPassword) {
        setError("Passwords do not match.");
        return;
      }
    } else if (!password) {
      setError("Please enter your password.");
      return;
    }

    const endpoint = mode === "setup" ? "/auth/setup" : mode === "register" ? "/auth/register" : "/auth/login";
    setSubmitting(true);
    try {
      const res = await fetch(`${API}${endpoint}`, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username: cleanUser, password }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setError(data.detail || "Authentication failed.");
        return;
      }
      setPassword("");
      setConfirmPassword("");
      onAuthenticated(data.user, data.csrf_token);
    } catch {
      setError("Could not connect to the NOVA backend.");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="auth-shell">
      <div className="auth-card">
        <div className="auth-brand">
          <img src="/public/nova_logo.png" alt="NOVA Logo" className="brand-icon" />
          <span>NOVA</span>
        </div>
        <h1>
          {mode === "setup" ? "Create Admin Account" : mode === "register" ? "Create Account" : "Sign in to NOVA"}
        </h1>
        <p className="auth-sub">
          {mode === "setup"
            ? "Set up your administrator account to secure this assistant. Public sign-up is disabled by default."
            : mode === "register"
            ? "Use a strong password (12+ characters, mixed types)."
            : "Your conversations and memory are private and protected."}
        </p>

        {error && <div className="notice auth-error">{error}</div>}

        <form onSubmit={handleSubmit} className="auth-form" autoComplete="on">
          <label>
            Username
            <input
              type="text"
              value={username}
              onChange={(e) => setUsername(sanitizeText(e.target.value, 32, false))}
              maxLength={32}
              autoComplete="username"
              required
              disabled={submitting}
            />
          </label>
          <label>
            Password
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value.slice(0, 128))}
              maxLength={128}
              autoComplete={mode === "login" ? "current-password" : "new-password"}
              required
              disabled={submitting}
            />
          </label>
          {mode !== "login" && (
            <label>
              Confirm password
              <input
                type="password"
                value={confirmPassword}
                onChange={(e) => setConfirmPassword(e.target.value.slice(0, 128))}
                maxLength={128}
                autoComplete="new-password"
                required
                disabled={submitting}
              />
            </label>
          )}
          <button type="submit" className="auth-submit" disabled={submitting}>
            {submitting ? "Please wait..." : mode === "setup" ? "Create Admin" : mode === "register" ? "Sign Up" : "Sign In"}
          </button>
        </form>

        {!setupRequired && signupEnabled && (
          <button
            type="button"
            className="auth-toggle"
            onClick={() => { setError(""); setMode(mode === "login" ? "register" : "login"); }}
          >
            {mode === "login" ? "Need an account? Sign up" : "Already have an account? Sign in"}
          </button>
        )}
      </div>
    </div>
  );
}

/* ---------- admin & security modal ---------- */
function AdminModal({ apiFetch, currentUser, onClose }) {
  const [overview, setOverview] = useState(null);
  const [users, setUsers] = useState([]);
  const [logs, setLogs] = useState([]);
  const [tab, setTab] = useState("overview");
  const [error, setError] = useState("");
  const [newUser, setNewUser] = useState("");
  const [newPass, setNewPass] = useState("");
  const [newRole, setNewRole] = useState("user");
  const [msg, setMsg] = useState("");

  const loadAll = async () => {
    setError("");
    try {
      const [ovRes, uRes, lRes] = await Promise.all([
        apiFetch("/admin/overview"),
        apiFetch("/admin/users"),
        apiFetch("/admin/audit-logs?limit=40"),
      ]);
      if (!ovRes.ok || !uRes.ok || !lRes.ok) throw new Error("Failed to load admin data.");
      setOverview(await ovRes.json());
      setUsers((await uRes.json()).users || []);
      setLogs((await lRes.json()).logs || []);
    } catch (err) {
      setError(err.message || "Could not load admin panel.");
    }
  };

  useEffect(() => { loadAll(); }, []);

  const createUser = async (e) => {
    e.preventDefault();
    setError(""); setMsg("");
    const res = await apiFetch("/admin/users", {
      method: "POST",
      body: JSON.stringify({ username: sanitizeText(newUser, 32, false).trim().toLowerCase(), password: newPass, role: newRole }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) { setError(data.detail || "Could not create user."); return; }
    setNewUser(""); setNewPass(""); setMsg(`Created user "${data.user.username}".`);
    loadAll();
  };

  const deleteUser = async (id) => {
    setError(""); setMsg("");
    const res = await apiFetch(`/admin/users/${encodeURIComponent(id)}`, { method: "DELETE" });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) { setError(data.detail || "Could not delete user."); return; }
    setMsg("User deleted.");
    loadAll();
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-card" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <h2>Admin Security Panel</h2>
          <button className="modal-close" onClick={onClose} aria-label="Close">×</button>
        </div>
        <div className="modal-tabs">
          <button className={tab === "overview" ? "active" : ""} onClick={() => setTab("overview")}>Overview</button>
          <button className={tab === "users" ? "active" : ""} onClick={() => setTab("users")}>Users</button>
          <button className={tab === "logs" ? "active" : ""} onClick={() => setTab("logs")}>Audit Logs</button>
        </div>

        {error && <div className="notice">{error}</div>}
        {msg && <div className="notice ok">{msg}</div>}

        {tab === "overview" && overview && (
          <div className="modal-body">
            <div className="stat-grid">
              <div className="stat-box"><span>Users</span><strong>{overview.stats.users}</strong></div>
              <div className="stat-box"><span>Admins</span><strong>{overview.stats.admins}</strong></div>
              <div className="stat-box"><span>Conversations</span><strong>{overview.stats.conversations}</strong></div>
              <div className="stat-box"><span>Active Sessions</span><strong>{overview.stats.active_sessions}</strong></div>
            </div>
            <div className="sec-list">
              <p>Debug mode: <strong>{overview.security.debug_mode ? "ON (unsafe)" : "OFF"}</strong></p>
              <p>Secure cookies (HTTPS): <strong>{overview.security.cookie_secure ? "ON" : "OFF (local HTTP)"}</strong></p>
              <p>Public sign-up: <strong>{overview.security.signup_enabled ? "ON" : "OFF"}</strong></p>
              <p>Server browser tools: <strong>{overview.security.browser_tools_enabled ? "ON" : "OFF"}</strong></p>
              <p>Groq API key configured: <strong>{overview.has_api_key ? "Yes" : "No"}</strong></p>
            </div>
          </div>
        )}

        {tab === "users" && (
          <div className="modal-body">
            <form className="inline-form" onSubmit={createUser}>
              <input placeholder="Username" value={newUser} onChange={(e) => setNewUser(sanitizeText(e.target.value, 32, false))} maxLength={32} required />
              <input type="password" placeholder="Password (12+ chars)" value={newPass} onChange={(e) => setNewPass(e.target.value.slice(0, 128))} maxLength={128} required />
              <select value={newRole} onChange={(e) => setNewRole(e.target.value)}>
                <option value="user">user</option>
                <option value="admin">admin</option>
              </select>
              <button type="submit">Add</button>
            </form>
            <div className="table-wrap">
              {users.map((u) => (
                <div className="list-row" key={u.id}>
                  <div>
                    <strong>{u.username}</strong> <span className="pill">{u.role}</span>
                    <span className="muted"> · {u.conversation_count} chats{u.locked ? " · locked" : ""}</span>
                  </div>
                  {u.id !== currentUser.id && (
                    <button className="danger-btn" onClick={() => deleteUser(u.id)}>Delete</button>
                  )}
                </div>
              ))}
            </div>
          </div>
        )}

        {tab === "logs" && (
          <div className="modal-body table-wrap">
            {logs.length === 0 ? <p className="muted">No audit events yet.</p> : logs.map((l) => (
              <div className="list-row" key={l.id}>
                <div>
                  <strong>{l.event}</strong>
                  <span className="muted"> · {l.username || "anon"} · {l.ip || "?"}</span>
                  {l.details && <div className="muted small">{l.details}</div>}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

/* ---------- change password modal ---------- */
function PasswordModal({ apiFetch, onClose }) {
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [error, setError] = useState("");
  const [ok, setOk] = useState("");

  const submit = async (e) => {
    e.preventDefault();
    setError(""); setOk("");
    if (newPassword.length < 12) { setError("New password must be at least 12 characters."); return; }
    if (newPassword !== confirmPassword) { setError("Passwords do not match."); return; }
    const res = await apiFetch("/auth/change-password", {
      method: "POST",
      body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) { setError(data.detail || "Could not update password."); return; }
    setCurrentPassword(""); setNewPassword(""); setConfirmPassword("");
    setOk(data.message || "Password updated.");
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-card small" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <h2>Change Password</h2>
          <button className="modal-close" onClick={onClose} aria-label="Close">×</button>
        </div>
        {error && <div className="notice">{error}</div>}
        {ok && <div className="notice ok">{ok}</div>}
        <form onSubmit={submit} className="auth-form">
          <label>Current password
            <input type="password" value={currentPassword} onChange={(e) => setCurrentPassword(e.target.value.slice(0, 128))} maxLength={128} required autoComplete="current-password" />
          </label>
          <label>New password (12+ chars)
            <input type="password" value={newPassword} onChange={(e) => setNewPassword(e.target.value.slice(0, 128))} maxLength={128} required autoComplete="new-password" />
          </label>
          <label>Confirm new password
            <input type="password" value={confirmPassword} onChange={(e) => setConfirmPassword(e.target.value.slice(0, 128))} maxLength={128} required autoComplete="new-password" />
          </label>
          <button type="submit" className="auth-submit">Update Password</button>
        </form>
      </div>
    </div>
  );
}

/* ---------- app ---------- */
function App() {
  const [authState, setAuthState] = useState({ loading: true, setupRequired: false, signupEnabled: false, user: null });
  const csrfRef = useRef("");

  const [chats, setChats] = useState([createChat()]);
  const [activeChatId, setActiveChatId] = useState(null);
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
  const [renamingId, setRenamingId] = useState(null);
  const [renameDraft, setRenameDraft] = useState("");
  const [confirmDeleteId, setConfirmDeleteId] = useState(null);
  const [showAdmin, setShowAdmin] = useState(false);
  const [showPassword, setShowPassword] = useState(false);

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

  const clearSessionState = () => {
    csrfRef.current = "";
    const fresh = createChat();
    setChats([fresh]);
    setActiveChatId(fresh.id);
    setShowAdmin(false);
    setShowPassword(false);
  };

  const apiFetch = async (path, options = {}) => {
    const method = (options.method || "GET").toUpperCase();
    const headers = { ...(options.headers || {}) };
    if (options.body && !headers["Content-Type"]) {
      headers["Content-Type"] = "application/json";
    }
    if (["POST", "PUT", "PATCH", "DELETE"].includes(method) && csrfRef.current) {
      headers["X-CSRF-Token"] = csrfRef.current;
    }
    const res = await fetch(`${API}${path}`, {
      ...options,
      method,
      headers,
      credentials: "include",
    });
    if (res.status === 401 && path !== "/auth/me" && path !== "/auth/login") {
      clearSessionState();
      setAuthState((s) => ({ ...s, user: null, loading: false }));
    }
    return res;
  };

  const loadConversations = async () => {
    try {
      const res = await apiFetch("/conversations");
      if (!res.ok) return;
      const data = await res.json();
      const list = Array.isArray(data.conversations) ? data.conversations : [];
      if (list.length > 0) {
        setChats(list);
        setActiveChatId(list[0].id);
      } else {
        const fresh = createChat();
        setChats([fresh]);
        setActiveChatId(fresh.id);
      }
    } catch { /* ignore */ }
  };

  useEffect(() => {
    (async () => {
      try {
        const statusRes = await fetch(`${API}/auth/status`, { credentials: "include" });
        const st = await statusRes.json();
        setOnline(statusRes.ok);
        if (st.authenticated) {
          const meRes = await fetch(`${API}/auth/me`, { credentials: "include" });
          if (meRes.ok) {
            const me = await meRes.json();
            csrfRef.current = me.csrf_token || "";
            setAuthState({ loading: false, setupRequired: false, signupEnabled: !!st.signup_enabled, user: me.user });
            await loadConversations();
            return;
          }
        }
        setAuthState({ loading: false, setupRequired: !!st.setup_required, signupEnabled: !!st.signup_enabled, user: null });
      } catch {
        setOnline(false);
        setAuthState({ loading: false, setupRequired: false, signupEnabled: false, user: null });
      }
    })();
  }, []);

  useEffect(() => { bottomRef.current?.scrollIntoView({ behavior: "auto" }); }, [messages, loading]);
  useEffect(() => {
    speakRepliesRef.current = speakReplies;
    localStorage.setItem("nova_speak", speakReplies ? "on" : "off");
  }, [speakReplies]);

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

  const handleAuthenticated = async (user, csrfToken) => {
    csrfRef.current = csrfToken || "";
    setAuthState({ loading: false, setupRequired: false, signupEnabled: authState.signupEnabled, user });
    await loadConversations();
  };

  const handleLogout = async () => {
    resetVoice();
    try {
      await apiFetch("/auth/logout", { method: "POST" });
    } catch { /* ignore */ }
    clearSessionState();
    setAuthState((s) => ({ ...s, user: null }));
  };

  /* ----- chat state helpers ----- */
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
      setMessage(sanitizeText((finalText + interim).trim(), 5000, true));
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
      const text = sanitizeText(finalText.trim(), 5000, true);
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
    const text = sanitizeText(spoken ?? message, 5000, true).trim();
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
      const res = await apiFetch("/chat/stream", {
        method: "POST",
        body: JSON.stringify({ message: text, conversation_id: chatId, persona }),
      });
      if (!res.ok || !res.body) {
        const errData = await res.json().catch(() => ({}));
        throw new ApiError(errData.detail || "Request failed.");
      }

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
            setActivity(`Using ${sanitizeText(String(ev.name || ""), 60, false).replace(/_/g, " ")}...`);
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
      if (conversationModeRef.current) endHandsFree();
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

  const startRename = (chat) => {
    setConfirmDeleteId(null);
    setRenamingId(chat.id);
    setRenameDraft(chat.title);
  };

  const saveRename = async (id) => {
    const clean = sanitizeText(renameDraft, 100, false).trim();
    if (!clean) { setNotice("Conversation name cannot be empty."); return; }
    const target = chats.find((c) => c.id === id);
    if (target && target.messages.length > 0) {
      const res = await apiFetch(`/conversations/${encodeURIComponent(id)}`, {
        method: "PATCH",
        body: JSON.stringify({ title: clean }),
      });
      if (!res.ok) {
        const d = await res.json().catch(() => ({}));
        setNotice(d.detail || "Could not rename conversation.");
        return;
      }
    }
    setChats((prev) => prev.map((c) => (c.id === id ? { ...c, title: clean } : c)));
    setRenamingId(null);
  };

  const deleteChat = async (id) => {
    const target = chats.find((c) => c.id === id);
    if (!target) return;
    if (target.messages.length > 0) {
      try {
        const res = await apiFetch(`/conversations/${encodeURIComponent(id)}`, { method: "DELETE" });
        if (!res.ok && res.status !== 404) throw new Error("delete failed");
      } catch {
        setNotice("Could not delete the conversation. Please check that NOVA's backend is running.");
        return;
      }
    }
    setConfirmDeleteId(null);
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

  if (authState.loading) {
    return (
      <div className="auth-shell">
        <div className="auth-card"><p className="auth-sub">Loading NOVA...</p></div>
      </div>
    );
  }

  if (!authState.user) {
    return (
      <AuthScreen
        setupRequired={authState.setupRequired}
        signupEnabled={authState.signupEnabled}
        onAuthenticated={handleAuthenticated}
      />
    );
  }

  const sorted = chats.slice().sort((a, b) => b.updatedAt - a.updatedAt);
  const lastIsEmptyStreaming = (m) => m.streaming && !m.text;

  return (
    <div className="app">
      {drawer && <div className="overlay" onClick={() => setDrawer(false)} />}
      {showAdmin && authState.user.role === "admin" && (
        <AdminModal apiFetch={apiFetch} currentUser={authState.user} onClose={() => setShowAdmin(false)} />
      )}
      {showPassword && (
        <PasswordModal apiFetch={apiFetch} onClose={() => setShowPassword(false)} />
      )}

      <aside className={`sidebar ${drawer ? "open" : ""}`}>
        <div className="brand">
          <img src="/public/nova_logo.png" alt="NOVA Logo" className="brand-icon" />
          <span>NOVA</span>
        </div>
        <button className="new-chat" onClick={newChat}><span>＋</span> New chat</button>

        <p className="sidebar-heading">RECENT CHATS</p>
        <div className="chat-history">
          {sorted.map((chat) => (
            <div
              key={chat.id}
              className={`history-item ${chat.id === activeChat.id ? "selected" : ""}`}
              onClick={() => renamingId !== chat.id && openChat(chat.id)}
            >
              {renamingId === chat.id ? (
                <div className="rename-inline" onClick={(e) => e.stopPropagation()}>
                  <input
                    value={renameDraft}
                    onChange={(e) => setRenameDraft(sanitizeText(e.target.value, 100, false))}
                    maxLength={100}
                    autoFocus
                    onKeyDown={(e) => {
                      if (e.key === "Enter") saveRename(chat.id);
                      if (e.key === "Escape") setRenamingId(null);
                    }}
                  />
                  <button onClick={() => saveRename(chat.id)} title="Save">✓</button>
                  <button onClick={() => setRenamingId(null)} title="Cancel">×</button>
                </div>
              ) : (
                <>
                  <span className="history-title">{chat.title}</span>
                  <div className="history-actions">
                    {confirmDeleteId === chat.id ? (
                      <>
                        <button className="del" title="Confirm delete" onClick={(e) => { e.stopPropagation(); deleteChat(chat.id); }}>Delete</button>
                        <button title="Cancel" onClick={(e) => { e.stopPropagation(); setConfirmDeleteId(null); }}>No</button>
                      </>
                    ) : (
                      <>
                        <button title="Rename conversation" onClick={(e) => { e.stopPropagation(); startRename(chat); }}>✎</button>
                        <button className="del" title="Delete conversation" onClick={(e) => { e.stopPropagation(); setConfirmDeleteId(chat.id); }}>×</button>
                      </>
                    )}
                  </div>
                </>
              )}
            </div>
          ))}
        </div>

        <div className="sidebar-bottom">
          <div className="profile">
            <div className="profile-avatar">{authState.user.username.slice(0, 1).toUpperCase()}</div>
            <div className="profile-info">
              <p>{authState.user.username}</p>
              <span>{authState.user.role === "admin" ? "Administrator" : "User"}</span>
            </div>
          </div>
          <div className="sidebar-links">
            {authState.user.role === "admin" && (
              <button onClick={() => setShowAdmin(true)}>Admin Panel</button>
            )}
            <button onClick={() => setShowPassword(true)}>Password</button>
            <button className="logout-btn" onClick={handleLogout}>Sign Out</button>
          </div>
        </div>
      </aside>

      <main className="main">
        <header className="topbar">
          <button className="menu" onClick={() => setDrawer(true)} aria-label="Open conversations">☰</button>
          <span className="model-name">NOVA</span>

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
              maxLength={5000}
              onChange={(e) => setMessage(sanitizeText(e.target.value, 5000, true))}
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
