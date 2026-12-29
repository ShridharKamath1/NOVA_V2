"""Automated security verification suite for NOVA V2.
Runs completely offline using an isolated temporary data directory.
"""
import os
import sys
import tempfile

TMP_DIR = tempfile.mkdtemp(prefix="nova_sec_test_")
os.environ["ASSISTANT_DATA_DIR"] = TMP_DIR
os.environ["API_DEBUG"] = "false"
os.environ["ALLOW_SIGNUP"] = "false"
os.environ["ENABLE_BROWSER_TOOLS"] = "false"
os.environ["CORS_ORIGINS"] = "http://localhost:5173,http://127.0.0.1:5173"
os.environ["ALLOWED_HOSTS"] = "localhost,127.0.0.1,testserver"

sys.path.insert(0, os.path.dirname(__file__))

from fastapi.testclient import TestClient

import api
import config
import security
import tools
from database import UserMemory

passed = 0
failed = 0


def check(name: str, condition: bool, detail: str = ""):
    global passed, failed
    if condition:
        passed += 1
        print(f"PASS  {name}")
    else:
        failed += 1
        print(f"FAIL  {name}" + (f" ({detail})" if detail else ""))


def run_all():
    # 1. Password hashing & policy
    h1 = security.hash_password("Str0ng!Pass#2026")
    h2 = security.hash_password("Str0ng!Pass#2026")
    check("scrypt hash format", h1.startswith("scrypt$16384$8$1$"))
    check("salted hashes differ", h1 != h2)
    check("verify correct password", security.verify_password("Str0ng!Pass#2026", h1))
    check("reject wrong password", not security.verify_password("Wrong!Pass#2026", h1))
    check("reject corrupted hash", not security.verify_password("Str0ng!Pass#2026", "scrypt$bad"))

    weak_rejected = False
    try:
        security.validate_password_policy("password123")
    except ValueError:
        weak_rejected = True
    check("reject weak password", weak_rejected)

    # 2. Tool security
    mem = UserMemory(api.db, 99999)
    ctx = tools.ToolContext(memory=mem, notify=lambda m: None, set_persona=lambda n: n)
    check("19 tools registered", len(tools.REGISTRY) == 19)
    check("open_website disabled by default", "disabled" in tools.run_tool("open_website", {"url": "https://example.com"}, ctx).lower())
    check("search_in_browser disabled by default", "disabled" in tools.run_tool("search_in_browser", {"site": "google", "query": "hi"}, ctx).lower())
    check("reject unexpected tool kwargs", "unexpected" in tools.run_tool("calculate", {"expression": "1+1", "ctx": "evil"}, ctx).lower())
    check("calculate basic math", tools.run_tool("calculate", {"expression": "125*48"}, ctx) == "6000")
    check("calculate blocks power bomb", "error" in tools.run_tool("calculate", {"expression": "(10**50)**50"}, ctx).lower())
    check("calculate blocks __import__", "error" in tools.run_tool("calculate", {"expression": "__import__('os').system('id')"}, ctx).lower())
    check("calculate blocks huge AST", "error" in tools.run_tool("calculate", {"expression": "+".join(["1"] * 60)}, ctx).lower())
    check("roll_dice bounds sides", "error" in tools.run_tool("roll_dice", {"sides": 100000, "count": 1}, ctx).lower())
    check("roll_dice bounds count", "error" in tools.run_tool("roll_dice", {"sides": 6, "count": 999}, ctx).lower())
    check("set_timer blocks negative", "error" in tools.run_tool("set_timer", {"seconds": -5}, ctx).lower())
    check("set_timer blocks huge", "error" in tools.run_tool("set_timer", {"seconds": 9999999}, ctx).lower())
    check("set_timer blocks NaN", "error" in tools.run_tool("set_timer", {"seconds": float("nan")}, ctx).lower())
    check("XML unsafe pattern detected", bool(tools.UNSAFE_XML_RE.search(b"<!DOCTYPE foo [<!ENTITY x 'y'>]>")))

    for bad_url in [
        "file:///etc/passwd",
        "javascript:alert(1)",
        "http://127.0.0.1:8000/admin/users",
        "http://localhost/secret",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/",
        "https://user:pass@example.com/",
    ]:
        blocked = False
        try:
            tools._validate_safe_external_url(bad_url)
        except ValueError:
            blocked = True
        check(f"URL validator blocks {bad_url}", blocked)

    # 3. API security tests
    client = TestClient(api.app, base_url="http://127.0.0.1:8000")

    # Debug mode / docs disabled
    for doc_path in ("/docs", "/redoc", "/openapi.json"):
        r = client.get(doc_path)
        check(f"docs endpoint disabled: {doc_path}", r.status_code == 404, f"got {r.status_code}")

    # Security headers & minimal public /status
    r = client.get("/status")
    check("public /status returns 200 ok", r.status_code == 200 and r.json() == {"status": "ok"})
    check("no model/key leak on /status", "model" not in r.json() and "has_api_key" not in r.json())
    check("X-Content-Type-Options header", r.headers.get("x-content-type-options") == "nosniff")
    check("X-Frame-Options header", r.headers.get("x-frame-options") == "DENY")
    check("Referrer-Policy header", r.headers.get("referrer-policy") == "no-referrer")
    check("CSP header present", "default-src 'none'" in r.headers.get("content-security-policy", ""))
    check("Cache-Control no-store", r.headers.get("cache-control") == "no-store")
    check("server header stripped", "server" not in r.headers)

    # Unauthenticated access blocked
    for method, path in [
        ("GET", "/auth/me"),
        ("GET", "/status/details"),
        ("GET", "/conversations"),
        ("GET", "/memory"),
        ("DELETE", "/conversations/c_test123"),
        ("POST", "/chat"),
        ("POST", "/chat/stream"),
        ("GET", "/admin/overview"),
        ("GET", "/admin/users"),
        ("GET", "/admin/audit-logs"),
    ]:
        r = client.request(method, path, json={"message": "hi", "conversation_id": "c_test123"} if method == "POST" else None)
        check(f"unauth blocked: {method} {path}", r.status_code == 401, f"got {r.status_code}")

    # Setup required initially
    r = client.get("/auth/status")
    check("setup_required is true initially", r.json().get("setup_required") is True)

    # Create first admin via /auth/setup
    admin_pw = "Adm1n!Secure#2026"
    r = client.post(
        "/auth/setup",
        json={"username": "admin_owner", "password": admin_pw},
        headers={"Origin": "http://127.0.0.1:5173"},
    )
    check("initial admin setup succeeds", r.status_code == 200, f"got {r.status_code} {r.text}")
    admin_csrf = r.json()["csrf_token"]
    admin_cookie = r.cookies.get(config.SESSION_COOKIE_NAME)
    check("session cookie is set", bool(admin_cookie))
    set_cookie_hdr = r.headers.get("set-cookie", "").lower()
    check("cookie has HttpOnly", "httponly" in set_cookie_hdr)
    check("cookie has SameSite=strict", "samesite=strict" in set_cookie_hdr)

    # Second setup attempt rejected
    r = client.post("/auth/setup", json={"username": "hacker", "password": "Hack3r!Pass#2026"})
    check("second /auth/setup blocked", r.status_code == 403, f"got {r.status_code}")

    # Public signup disabled
    r = client.post("/auth/register", json={"username": "stranger", "password": "Strang3r!Pass#2026"})
    check("public /auth/register blocked", r.status_code == 403, f"got {r.status_code}")

    # CSRF enforced on state-changing requests
    r = client.post("/admin/users", json={"username": "bob_user", "password": "B0b!SecurePass#2026", "role": "user"})
    check("missing CSRF token blocked (403)", r.status_code == 403, f"got {r.status_code}")
    r = client.post(
        "/admin/users",
        json={"username": "bob_user", "password": "B0b!SecurePass#2026", "role": "user"},
        headers={"X-CSRF-Token": "wrong-token"},
    )
    check("invalid CSRF token blocked (403)", r.status_code == 403, f"got {r.status_code}")

    # Disallowed Origin blocked
    r = client.post(
        "/admin/users",
        json={"username": "bob_user", "password": "B0b!SecurePass#2026", "role": "user"},
        headers={"X-CSRF-Token": admin_csrf, "Origin": "http://evil.example"},
    )
    check("disallowed Origin blocked (403)", r.status_code == 403, f"got {r.status_code}")

    # CORS preflight strict allowlist
    r = client.options(
        "/chat",
        headers={"Origin": "http://evil.example", "Access-Control-Request-Method": "POST"},
    )
    check("CORS rejects evil origin", "access-control-allow-origin" not in r.headers)
    r = client.options(
        "/chat",
        headers={"Origin": "http://127.0.0.1:5173", "Access-Control-Request-Method": "POST"},
    )
    check("CORS allows configured origin", r.headers.get("access-control-allow-origin") == "http://127.0.0.1:5173")

    # Admin creates standard user 'alice'
    admin_hdrs = {"X-CSRF-Token": admin_csrf, "Origin": "http://127.0.0.1:5173"}
    r = client.post(
        "/admin/users",
        json={"username": "alice_user", "password": "Al1ce!Secure#2026", "role": "user"},
        headers=admin_hdrs,
    )
    check("admin creates user alice", r.status_code == 200, f"got {r.status_code} {r.text}")
    alice_id = r.json()["user"]["id"]

    # Admin cannot delete self
    me_id = client.get("/auth/me").json()["user"]["id"]
    r = client.delete(f"/admin/users/{me_id}", headers=admin_hdrs)
    check("admin cannot delete self", r.status_code == 400, f"got {r.status_code}")

    # Admin routes return no password hashes
    r = client.get("/admin/users")
    check("admin /admin/users omits password_hash", r.status_code == 200 and all("password_hash" not in u for u in r.json()["users"]))
    r = client.get("/admin/overview")
    check("admin /admin/overview succeeds", r.status_code == 200)
    r = client.get("/admin/audit-logs")
    check("admin /admin/audit-logs succeeds", r.status_code == 200)

    # Admin saves a conversation & fact
    api.db.save_conversation(me_id, "c_admin_secret", "friendly", [{"role": "user", "content": "top secret"}], title="Admin Secret")
    admin_mem = UserMemory(api.db, me_id)
    admin_mem.remember("Admin private fact")
    admin_fact_id = admin_mem.list_facts_with_ids()[0]["id"]

    # Oversized payload rejected (413)
    r = client.post("/chat", content=b"{" + b"a" * 70000 + b"}", headers={**admin_hdrs, "Content-Type": "application/json"})
    check("oversized payload returns 413", r.status_code == 413, f"got {r.status_code}")

    # Switch to non-admin client (alice)
    alice_client = TestClient(api.app, base_url="http://127.0.0.1:8000")
    r = alice_client.post(
        "/auth/login",
        json={"username": "alice_user", "password": "Al1ce!Secure#2026"},
        headers={"Origin": "http://127.0.0.1:5173"},
    )
    check("alice login succeeds", r.status_code == 200, f"got {r.status_code}")
    alice_csrf = r.json()["csrf_token"]
    alice_hdrs = {"X-CSRF-Token": alice_csrf, "Origin": "http://127.0.0.1:5173"}

    # Non-admin blocked from admin routes
    for path in ("/admin/overview", "/admin/users", "/admin/audit-logs"):
        r = alice_client.get(path)
        check(f"non-admin blocked from {path}", r.status_code == 403, f"got {r.status_code}")
    r = alice_client.delete(f"/admin/users/{me_id}", headers=alice_hdrs)
    check("non-admin blocked from DELETE /admin/users", r.status_code == 403, f"got {r.status_code}")

    # Cross-user IDOR protection
    r = alice_client.get("/conversations")
    check("alice cannot list admin conversations", r.status_code == 200 and len(r.json()["conversations"]) == 0)
    r = alice_client.patch("/conversations/c_admin_secret", json={"title": "Hacked"}, headers=alice_hdrs)
    check("alice cannot rename admin conversation", r.status_code == 404, f"got {r.status_code}")
    r = alice_client.delete("/conversations/c_admin_secret", headers=alice_hdrs)
    check("alice cannot delete admin conversation", r.status_code == 404, f"got {r.status_code}")
    r = alice_client.post(
        "/chat/stream",
        json={"message": "steal history", "conversation_id": "c_admin_secret"},
        headers=alice_hdrs,
    )
    check("alice cannot hijack admin conversation stream", r.status_code == 404, f"got {r.status_code}")
    r = alice_client.get("/memory")
    check("alice cannot read admin memory facts", r.status_code == 200 and len(r.json()["facts"]) == 0)
    r = alice_client.delete(f"/memory/facts/{admin_fact_id}", headers=alice_hdrs)
    check("alice cannot delete admin memory fact", r.status_code == 404, f"got {r.status_code}")

    # SQL injection payload safely handled
    r = alice_client.post(
        "/chat/stream",
        json={"message": "hi", "conversation_id": "c_x' OR '1'='1"},
        headers=alice_hdrs,
    )
    check("invalid conversation_id rejected (422)", r.status_code == 422, f"got {r.status_code}")
    sqli_mem = UserMemory(api.db, alice_id)
    sqli_mem.remember("'; DROP TABLE users; --")
    check("SQLi payload does not harm DB", api.db.count_users() == 2)

    # Account lockout + login rate limit
    api.rate_limiter.reset()
    lock_client = TestClient(api.app, base_url="http://127.0.0.1:8000")
    statuses = []
    for _ in range(5):
        rr = lock_client.post("/auth/login", json={"username": "alice_user", "password": "wrong-password-123"})
        statuses.append(rr.status_code)
    check("5th failed login locks account (429)", statuses[-1] == 429, f"statuses={statuses}")

    # Rate limit triggers 429 on 6th login attempt per IP
    rr = lock_client.post("/auth/login", json={"username": "admin_owner", "password": "wrong-password-123"})
    check("login rate limit triggers 429 + Retry-After", rr.status_code == 429 and "retry-after" in rr.headers, f"got {rr.status_code}")

    # Verify DB password_hash is never plaintext
    conn = api.db._connect()
    hashes = [row["password_hash"] for row in conn.execute("SELECT password_hash FROM users").fetchall()]
    conn.close()
    check("all DB passwords hashed with scrypt", all(h.startswith("scrypt$") and admin_pw not in h for h in hashes))

    print(f"\nResults: {passed} passed, {failed} failed.")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    run_all()
