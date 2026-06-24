import sqlite3
import secrets
import requests
from pathlib import Path
from fastapi import FastAPI, Query, Request, Form
from fastapi.responses import FileResponse, RedirectResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

app = FastAPI()

DB_PATH = Path(__file__).parent / "notices.db"
STATIC_DIR = Path(__file__).parent / "static"

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

SCC_LOGIN_URL = "https://scc.sogang.ac.kr/loginprocess.do"


def init_app_tables():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""CREATE TABLE IF NOT EXISTS user_sessions (
        token TEXT PRIMARY KEY, user_id TEXT NOT NULL,
        created_at TEXT DEFAULT (datetime('now')))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS bookmarks (
        user_id TEXT NOT NULL, source TEXT NOT NULL, pk_id INTEGER NOT NULL,
        created_at TEXT DEFAULT (datetime('now')),
        PRIMARY KEY (user_id, source, pk_id))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS read_notices (
        user_id TEXT NOT NULL, source TEXT NOT NULL, pk_id INTEGER NOT NULL,
        PRIMARY KEY (user_id, source, pk_id))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS subscriptions (
        user_id TEXT NOT NULL, keyword TEXT NOT NULL,
        PRIMARY KEY (user_id, keyword))""")
    conn.commit()
    conn.close()


init_app_tables()


def verify_saint(user_id: str, user_pw: str) -> bool:
    if not user_id or not user_pw:
        return False
    session = requests.Session()
    res = session.post(SCC_LOGIN_URL, data={
        "userID": user_id, "userPW": user_pw,
        "LOGIN_URL": "/loginprocess.do", "Refer": "",
    }, timeout=10, allow_redirects=True)
    if res.status_code != 200:
        return False
    return "일치하지 않습니다" not in res.text and "로그인이 필요합니다" not in res.text


def get_user(request: Request):
    token = request.cookies.get("session_token")
    if not token:
        return None
    conn = get_db()
    row = conn.execute("SELECT user_id FROM user_sessions WHERE token = ?", (token,)).fetchone()
    conn.close()
    if row:
        return {"user_id": row["user_id"]}
    return None


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


# ── Auth ──

@app.get("/")
def index(request: Request):
    if not get_user(request):
        return RedirectResponse("/login")
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/login")
def login_page(request: Request, error: str = ""):
    if get_user(request):
        return RedirectResponse("/")
    error_html = f'<p class="error">{error}</p>' if error else ""
    return HTMLResponse(f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>로그인 - 서강대 공지 모아보기</title>
<link rel="manifest" href="/static/manifest.json">
<meta name="theme-color" content="#8b0000">
<style>
  * {{ margin: 0; padding: 0; box-sizing: border-box; }}
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
         background: #f5f5f5; display: flex; justify-content: center; align-items: center;
         min-height: 100vh; position: relative; }}
  body::before {{ content: ""; position: fixed; top: 0; left: 0; width: 100%; height: 100%;
         background: url("/static/bg.jpg") center/cover no-repeat; opacity: 0.3; z-index: -1; }}
  .login-box {{ background: rgba(255,255,255,0.95); padding: 40px; border-radius: 12px;
               box-shadow: 0 4px 24px rgba(0,0,0,0.15); width: 360px; z-index: 1; }}
  h1 {{ color: #8b0000; font-size: 1.3rem; text-align: center; margin-bottom: 8px; }}
  .subtitle {{ text-align: center; color: #888; font-size: 0.85rem; margin-bottom: 28px; }}
  label {{ font-size: 0.85rem; color: #555; display: block; margin-bottom: 4px; }}
  input {{ width: 100%; padding: 10px 12px; border: 1px solid #ddd; border-radius: 6px;
          font-size: 0.9rem; margin-bottom: 16px; outline: none; }}
  input:focus {{ border-color: #8b0000; }}
  button {{ width: 100%; padding: 12px; background: #8b0000; color: white; border: none;
           border-radius: 6px; font-size: 0.95rem; cursor: pointer; }}
  button:hover {{ background: #a00000; }}
  .error {{ color: #d32f2f; font-size: 0.85rem; text-align: center; margin-bottom: 16px; }}
  @media (max-width: 400px) {{ .login-box {{ width: 90%; padding: 28px; }} }}
</style>
</head>
<body>
<div class="login-box">
  <h1>서강대 공지 모아보기</h1>
  <p class="subtitle">SAINT 계정으로 로그인</p>
  {error_html}
  <form method="post" action="/login">
    <label>학번</label>
    <input type="text" name="user_id" placeholder="학번 입력" required>
    <label>비밀번호</label>
    <input type="password" name="user_pw" placeholder="비밀번호 입력" required>
    <button type="submit">로그인</button>
  </form>
</div>
</body>
</html>""")


@app.post("/login")
def login_submit(user_id: str = Form(...), user_pw: str = Form(...)):
    if verify_saint(user_id, user_pw):
        token = secrets.token_hex(32)
        conn = get_db()
        conn.execute("INSERT INTO user_sessions (token, user_id) VALUES (?, ?)", (token, user_id))
        conn.commit()
        conn.close()
        response = RedirectResponse("/", status_code=303)
        response.set_cookie("session_token", token, httponly=True, max_age=86400)
        return response
    return RedirectResponse("/login?error=학번 또는 비밀번호가 올바르지 않습니다", status_code=303)


@app.get("/logout")
def logout(request: Request):
    token = request.cookies.get("session_token")
    if token:
        conn = get_db()
        conn.execute("DELETE FROM user_sessions WHERE token = ?", (token,))
        conn.commit()
        conn.close()
    response = RedirectResponse("/login")
    response.delete_cookie("session_token")
    return response


# ── Notice Detail ──

@app.get("/api/notice/{source}/{pk_id}")
def get_notice_detail(request: Request, source: str, pk_id: int):
    user = get_user(request)
    if not user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    conn = get_db()
    row = conn.execute(
        "SELECT source, pk_id, title, writer, reg_date, view_count, content FROM notices WHERE source=? AND pk_id=?",
        (source, pk_id)).fetchone()
    conn.close()
    if not row:
        return JSONResponse({"error": "not found"}, status_code=404)
    return dict(row)


# ── Notices API ──

@app.get("/api/notices")
def list_notices(
    request: Request,
    source: str = Query("all"),
    search: str = Query(""),
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
    bookmarked: bool = Query(False),
):
    user = get_user(request)
    if not user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)

    conn = get_db()
    uid = user["user_id"]
    conditions = []
    params = []

    if bookmarked:
        conditions.append("EXISTS (SELECT 1 FROM bookmarks b WHERE b.source=n.source AND b.pk_id=n.pk_id AND b.user_id=?)")
        params.append(uid)

    if source != "all":
        conditions.append("n.source = ?")
        params.append(source)

    if search:
        conditions.append("n.title LIKE ?")
        params.append(f"%{search}%")

    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""

    total = conn.execute(f"SELECT COUNT(*) FROM notices n {where}", params).fetchone()[0]

    rows = conn.execute(
        f"""SELECT n.source, n.pk_id, n.title, n.writer, n.reg_date, n.view_count, n.is_top,
                   EXISTS(SELECT 1 FROM bookmarks b WHERE b.source=n.source AND b.pk_id=n.pk_id AND b.user_id=?) as is_bookmarked,
                   EXISTS(SELECT 1 FROM read_notices r WHERE r.source=n.source AND r.pk_id=n.pk_id AND r.user_id=?) as is_read
            FROM notices n {where}
            ORDER BY n.is_top DESC, n.reg_date DESC
            LIMIT ? OFFSET ?""",
        [uid, uid] + params + [size, (page - 1) * size],
    ).fetchall()

    conn.close()

    return {
        "total": total, "page": page, "size": size,
        "pages": (total + size - 1) // size,
        "items": [dict(r) for r in rows],
    }


# ── Bookmarks ──

@app.post("/api/bookmark")
async def toggle_bookmark(request: Request):
    user = get_user(request)
    if not user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    body = await request.json()
    conn = get_db()
    uid = user["user_id"]
    source, pk_id = body["source"], body["pk_id"]
    exists = conn.execute("SELECT 1 FROM bookmarks WHERE user_id=? AND source=? AND pk_id=?",
                          (uid, source, pk_id)).fetchone()
    if exists:
        conn.execute("DELETE FROM bookmarks WHERE user_id=? AND source=? AND pk_id=?", (uid, source, pk_id))
        bookmarked = False
    else:
        conn.execute("INSERT INTO bookmarks (user_id, source, pk_id) VALUES (?, ?, ?)", (uid, source, pk_id))
        bookmarked = True
    conn.commit()
    conn.close()
    return {"bookmarked": bookmarked}


# ── Read/Unread ──

@app.post("/api/read")
async def mark_read(request: Request):
    user = get_user(request)
    if not user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    body = await request.json()
    conn = get_db()
    conn.execute("INSERT OR IGNORE INTO read_notices (user_id, source, pk_id) VALUES (?, ?, ?)",
                 (user["user_id"], body["source"], body["pk_id"]))
    conn.commit()
    conn.close()
    return {"ok": True}


# ── Subscriptions ──

@app.get("/api/subscriptions")
def get_subscriptions(request: Request):
    user = get_user(request)
    if not user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    conn = get_db()
    rows = conn.execute("SELECT keyword FROM subscriptions WHERE user_id=?", (user["user_id"],)).fetchall()
    conn.close()
    return {"keywords": [r["keyword"] for r in rows]}


@app.post("/api/subscriptions")
async def update_subscriptions(request: Request):
    user = get_user(request)
    if not user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    body = await request.json()
    conn = get_db()
    uid = user["user_id"]
    if body.get("action") == "add" and body.get("keyword"):
        conn.execute("INSERT OR IGNORE INTO subscriptions (user_id, keyword) VALUES (?, ?)",
                     (uid, body["keyword"].strip()))
    elif body.get("action") == "remove" and body.get("keyword"):
        conn.execute("DELETE FROM subscriptions WHERE user_id=? AND keyword=?",
                     (uid, body["keyword"]))
    conn.commit()
    conn.close()
    return await get_subscriptions_data(uid)


async def get_subscriptions_data(uid):
    conn = get_db()
    rows = conn.execute("SELECT keyword FROM subscriptions WHERE user_id=?", (uid,)).fetchall()
    conn.close()
    return {"keywords": [r["keyword"] for r in rows]}
