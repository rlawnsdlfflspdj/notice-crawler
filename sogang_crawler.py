import os
import requests
import sqlite3
import re
from datetime import datetime
import time
from bs4 import BeautifulSoup

SOGANG_API_URL = "https://www.sogang.ac.kr/api/api/v1/mainKo/BbsData/boardList"
SOGANG_HEADERS = {
    "Accept": "application/json",
    "Referer": "https://www.sogang.ac.kr/ko/academic-support/notices",
    "User-Agent": "Mozilla/5.0 (compatible; SogangNoticeBot/1.0)",
}
DEFAULT_BBS_CONFIG_FK = 2

CS_BASE_URL = "https://cs.sogang.ac.kr"
CS_LIST_URL = f"{CS_BASE_URL}/front/cmsboardlist.do"
CS_BBS_CONFIG_FK = 1745
CS_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; SogangNoticeBot/1.0)",
}

SCC_BASE_URL = "https://scc.sogang.ac.kr"
SCC_LOGIN_URL = f"{SCC_BASE_URL}/loginprocess.do"
SCC_LIST_URL = f"{SCC_BASE_URL}/front/boardlist.do"
SCC_BBS_CONFIG_FK_ASSISTANT = 27
SCC_BBS_CONFIG_FK_PARTTIME = 29

DISCORD_WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL", "")

SOURCES = {
    "sogang_main": "서강대 학사공지",
    "cs_dept": "컴공 학부공지",
    "scc_assistant": "교내조교모집",
    "scc_parttime": "교내아르바이트",
}

def init_db(path="notices.db"):
    conn = sqlite3.connect(path)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS notices (
            source TEXT NOT NULL,
            pk_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            writer TEXT,
            reg_date TEXT,
            view_count INTEGER,
            is_top INTEGER DEFAULT 0,
            content TEXT,
            crawled_at TEXT DEFAULT (datetime('now')),
            PRIMARY KEY (source, pk_id)
        )
    """)
    try:
        conn.execute("ALTER TABLE notices ADD COLUMN content TEXT")
    except sqlite3.OperationalError:
        pass
    conn.commit()
    return conn

def save_notices(conn, items, source):
    new_items = []
    for item in items:
        cur = conn.execute(
            """INSERT OR IGNORE INTO notices
               (source, pk_id, title, writer, reg_date, view_count, is_top)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (source, item["pk_id"], item["title"], item["writer"],
             item["reg_date"], item["view_count"], item["is_top"]),
        )
        if cur.rowcount > 0:
            new_items.append(item)
    conn.commit()
    return new_items

def fetch_sogang_page(page_num=1, page_size=15, bbs_config_fk=DEFAULT_BBS_CONFIG_FK):
    params = {"pageNum": page_num, "pageSize": page_size, "bbsConfigFk": bbs_config_fk}
    res = requests.get(SOGANG_API_URL, params=params, headers=SOGANG_HEADERS, timeout=10)
    res.raise_for_status()
    raw_list = res.json()["data"]["list"]
    items = []
    for r in raw_list:
        items.append({
            "pk_id": r["pkId"],
            "title": r["title"],
            "writer": r["userName"],
            "reg_date": datetime.strptime(r["regDate"], "%Y%m%d%H%M%S").isoformat(),
            "view_count": r["viewCount"],
            "is_top": r["isTop"] == "Y",
        })
    return items

def fetch_cs_page(page_num=1):
    params = {"siteId": "cs", "bbsConfigFK": CS_BBS_CONFIG_FK, "currentPage": page_num}
    res = requests.get(CS_LIST_URL, params=params, headers=CS_HEADERS, timeout=10)
    res.raise_for_status()
    soup = BeautifulSoup(res.text, "html.parser")
    items = []
    for li in soup.select(".board_list_wrap .list_box ul > li"):
        a_tag = li.select_one("a.title")
        if not a_tag:
            continue
        href = a_tag.get("href", "")
        pk_match = re.search(r"pkid=(\d+)", href)
        if not pk_match:
            continue
        pk_id = int(pk_match.group(1))
        title = a_tag.get_text(strip=True)
        is_top = title.startswith("[공지]")
        info_spans = li.select(".info span")
        writer = info_spans[0].get_text(strip=True) if len(info_spans) > 0 else ""
        date_str = info_spans[1].get_text(strip=True) if len(info_spans) > 1 else ""
        view_str = info_spans[2].get_text(strip=True) if len(info_spans) > 2 else "0"
        view_count = int(view_str.replace(",", "")) if view_str else 0
        reg_date = datetime.strptime(date_str, "%Y.%m.%d").isoformat() if date_str else None
        items.append({"pk_id": pk_id, "title": title, "writer": writer,
                       "reg_date": reg_date, "view_count": view_count, "is_top": is_top})
    return items

def scc_login():
    saint_id = os.environ.get("SAINT_ID", "")
    saint_pw = os.environ.get("SAINT_PW", "")
    if not saint_id or not saint_pw:
        print("  ⚠ SAINT_ID / SAINT_PW 환경변수 미설정, 건너뜀")
        return None
    session = requests.Session()
    session.headers.update({"User-Agent": "Mozilla/5.0 (compatible; SogangNoticeBot/1.0)"})
    res = session.post(SCC_LOGIN_URL, data={
        "userID": saint_id,
        "userPW": saint_pw,
        "LOGIN_URL": "/loginprocess.do",
        "Refer": "",
    }, timeout=10, allow_redirects=True)
    if "로그인이 필요합니다" in res.text or res.status_code != 200:
        print("  ⚠ 청년광장 로그인 실패")
        return None
    return session

def fetch_scc_page(session, page_num=1, bbs_config_fk=SCC_BBS_CONFIG_FK_ASSISTANT):
    params = {"bbsConfigFK": bbs_config_fk, "currentPage": page_num}
    res = session.get(SCC_LIST_URL, params=params, timeout=10)
    res.raise_for_status()
    if "로그인이 필요합니다" in res.text:
        print("  ⚠ 세션 만료")
        return []
    soup = BeautifulSoup(res.text, "html.parser")
    items = []
    for tr in soup.select(".bbs-list table tbody tr"):
        tds = tr.find_all("td")
        if len(tds) < 6:
            continue
        a_tag = tds[1].select_one(".subject a")
        if not a_tag:
            continue
        href = a_tag.get("href", "")
        pk_match = re.search(r"pkid=(\d+)", href)
        if not pk_match:
            continue
        pk_id = int(pk_match.group(1))
        title = a_tag.get_text(strip=True)
        writer = tds[2].get_text(strip=True)
        date_str = tds[4].get_text(strip=True)
        view_str = tds[5].get_text(strip=True)
        view_count = int(view_str.replace(",", "")) if view_str else 0
        reg_date = datetime.strptime(date_str, "%Y.%m.%d").isoformat() if date_str else None
        items.append({"pk_id": pk_id, "title": title, "writer": writer,
                       "reg_date": reg_date, "view_count": view_count, "is_top": False})
    return items

# ── 상세 내용 크롤링 ──

def fetch_sogang_detail(pk_id):
    import json
    url = f"https://www.sogang.ac.kr/ko/detail/{pk_id}"
    try:
        res = requests.get(url, headers=SOGANG_HEADERS, timeout=10)
        res.raise_for_status()
        soup = BeautifulSoup(res.text, "html.parser")
        script = soup.find("script", id="__NUXT_DATA__")
        if not script or not script.string:
            return None
        data = json.loads(script.string)
        if len(data) > 10 and isinstance(data[10], str):
            return data[10]
        return None
    except Exception:
        return None


def fetch_cs_detail(pk_id):
    url = f"{CS_BASE_URL}/front/cmsboardview.do?bbsConfigFK={CS_BBS_CONFIG_FK}&siteId=cs&pkid={pk_id}"
    try:
        res = requests.get(url, headers=CS_HEADERS, timeout=10)
        res.raise_for_status()
        soup = BeautifulSoup(res.text, "html.parser")
        cont = soup.select_one(".post_cont")
        return str(cont) if cont else None
    except Exception:
        return None


def fetch_scc_detail(session, pk_id, bbs_config_fk):
    url = f"{SCC_BASE_URL}/front/boardview.do?bbsConfigFK={bbs_config_fk}&pkid={pk_id}"
    try:
        res = session.get(url, timeout=10)
        res.raise_for_status()
        soup = BeautifulSoup(res.text, "html.parser")
        cont = soup.select_one(".substance")
        return str(cont) if cont else None
    except Exception:
        return None


def fetch_detail_content(source, pk_id, session=None):
    if source == "sogang_main":
        return fetch_sogang_detail(pk_id)
    if source == "cs_dept":
        return fetch_cs_detail(pk_id)
    if source in ("scc_assistant", "scc_parttime") and session:
        bbs_fk = SCC_BBS_CONFIG_FK_ASSISTANT if source == "scc_assistant" else SCC_BBS_CONFIG_FK_PARTTIME
        return fetch_scc_detail(session, pk_id, bbs_fk)
    return None


def backfill_content(conn, source, session=None, limit=10):
    rows = conn.execute(
        "SELECT pk_id FROM notices WHERE source=? AND content IS NULL ORDER BY reg_date DESC LIMIT ?",
        (source, limit)).fetchall()
    for row in rows:
        content = fetch_detail_content(source, row[0], session)
        if content:
            conn.execute("UPDATE notices SET content=? WHERE source=? AND pk_id=?",
                         (content, source, row[0]))
            time.sleep(0.3)
    conn.commit()
    return len(rows)


def build_notice_url(item, source):
    if source == "cs_dept":
        return (f"{CS_BASE_URL}/front/cmsboardview.do"
                f"?bbsConfigFK={CS_BBS_CONFIG_FK}&siteId=cs&pkid={item['pk_id']}")
    if source == "scc_assistant":
        return (f"{SCC_BASE_URL}/front/boardview.do"
                f"?bbsConfigFK={SCC_BBS_CONFIG_FK_ASSISTANT}&pkid={item['pk_id']}")
    if source == "scc_parttime":
        return (f"{SCC_BASE_URL}/front/boardview.do"
                f"?bbsConfigFK={SCC_BBS_CONFIG_FK_PARTTIME}&pkid={item['pk_id']}")
    return f"https://www.sogang.ac.kr/ko/detail/{item['pk_id']}"

def send_discord_notification(item, source):
    if not DISCORD_WEBHOOK_URL:
        return
    title = item["title"]
    url = build_notice_url(item, source)
    label = SOURCES.get(source, source)
    payload = {"embeds": [{"title": title, "url": url,
                "description": f"[{label}] 작성자: {item['writer']}",
                "color": {"sogang_main": 3447003, "cs_dept": 15105570, "scc_assistant": 5763719, "scc_parttime": 10181046}.get(source, 3447003)}]}
    try:
        res = requests.post(DISCORD_WEBHOOK_URL, json=payload, timeout=10)
        res.raise_for_status()
    except requests.RequestException as e:
        print(f"디스코드 알림 실패: {e}")

def crawl_source(conn, source, fetch_fn, num_pages=3, notify=True):
    total_new = []
    for page in range(1, num_pages + 1):
        items = fetch_fn(page_num=page)
        new_items = save_notices(conn, items, source)
        total_new.extend(new_items)
        if not new_items and page > 1:
            break
        time.sleep(0.5)
    if notify:
        for item in total_new:
            send_discord_notification(item, source)
            time.sleep(0.3)
    return len(total_new)

def crawl_all(conn, num_pages=3, notify=True):
    total = 0
    print("[ 서강대 학사공지 크롤링 ]")
    n = crawl_source(conn, "sogang_main", fetch_sogang_page, num_pages, notify)
    print(f"  → 새 공지 {n}개")
    total += n
    print("[ 컴공 학부공지 크롤링 ]")
    n = crawl_source(conn, "cs_dept", fetch_cs_page, num_pages, notify)
    print(f"  → 새 공지 {n}개")
    total += n
    session = scc_login()
    if session:
        print("[ 교내조교모집 크롤링 ]")
        fetch_fn = lambda page_num=1: fetch_scc_page(session, page_num, SCC_BBS_CONFIG_FK_ASSISTANT)
        n = crawl_source(conn, "scc_assistant", fetch_fn, num_pages, notify)
        print(f"  → 새 공지 {n}개")
        total += n
        print("[ 교내아르바이트 크롤링 ]")
        fetch_fn = lambda page_num=1: fetch_scc_page(session, page_num, SCC_BBS_CONFIG_FK_PARTTIME)
        n = crawl_source(conn, "scc_parttime", fetch_fn, num_pages, notify)
        print(f"  → 새 공지 {n}개")
        total += n

    print("[ 상세 내용 백필 ]")
    for src in ("sogang_main", "cs_dept", "scc_assistant", "scc_parttime"):
        s = session if src.startswith("scc_") else None
        n = backfill_content(conn, src, s, limit=10)
        if n:
            print(f"  → {SOURCES[src]}: {n}개 본문 수집")

    return total

if __name__ == "__main__":
    conn = init_db()
    total = crawl_all(conn, num_pages=3)
    print(f"\n총 새 공지 {total}개 저장 및 알림 전송됨")
    conn.close()
