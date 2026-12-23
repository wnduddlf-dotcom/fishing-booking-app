import html as H
import json
import os
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlparse

import requests
from flask import Flask, jsonify, request

app = Flask(__name__, static_folder="static", static_url_path="")


@app.get("/")
def serve_index():
    return app.send_static_file("index.html")


@app.get("/healthz")
def healthz():
    return jsonify(ok=True)

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
CACHE_TTL = 180  # 3 minutes
DB_PATH = os.path.join(os.getcwd(), "live_cache.db")


def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=5)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS cache (
            k TEXT PRIMARY KEY,
            ts REAL,
            val TEXT
        )
        """
    )
    return conn


def cache_get(key):
    try:
        conn = get_db()
        row = conn.execute("SELECT ts, val FROM cache WHERE k = ?", (key,)).fetchone()
        conn.close()
        if row and (time.time() - row[0]) < CACHE_TTL:
            data = json.loads(row[1])
            data["cached"] = True
            return data
    except Exception:
        pass
    return None


def cache_set(key, data):
    try:
        conn = get_db()
        conn.execute(
            "INSERT OR REPLACE INTO cache (k, ts, val) VALUES (?, ?, ?)",
            (key, time.time(), json.dumps(data, ensure_ascii=False)),
        )
        conn.close()
    except Exception:
        pass


def strip_tags(s):
    if not s:
        return ""
    s = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", s, flags=re.S | re.I)
    s = re.sub(r"<br\s*/?>", " ", s, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = H.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def norm_base_url(url):
    u = (url or "").strip()
    if not u:
        return ""
    if not u.startswith(("http://", "https://")):
        u = "https://" + u
    p = urlparse(u)
    if not p.netloc:
        return ""
    return f"{p.scheme}://{p.netloc}"


def norm_ship_name(s):
    return re.sub(r"[\s()·\-호]+", "", (s or "").lower())


def extract_price(text):
    if not text:
        return None
    # Remove common rental/accessory/deposit phrases so gear rental fees (e.g. 전동릴 대여 2만원) aren't picked as boat fare
    cleaned = re.sub(
        r"(?:전동릴|릴|로드|낚싯대|낚시대|장비|대여|렌탈|채비|미끼|주차|보증금|구명조끼|아이스박스|얼음|컵라면|점심|중식|식사|도시락|에기|봉돌|추가|어린이|여성|초등|학생)[^0-9]{0,10}(?:\d{1,2}(?:\.\d)?\s*만\s*(?:\d\s*천\s*)?원?|\d{1,3},\d{3}\s*원?)",
        " ",
        text,
    )
    # 1) e.g. "9만5천원", "12만 5천원"
    m = re.search(r"(\d{1,2})\s*만\s*(\d)\s*천\s*원?", cleaned)
    if m:
        val = int(m.group(1)) * 10000 + int(m.group(2)) * 1000
        if 30000 <= val <= 1000000:
            return val
    # 2) e.g. "9.5만원", "12만원"
    m = re.search(r"(\d{1,2}(?:\.\d)?)\s*만\s*원", cleaned)
    if m:
        val = int(round(float(m.group(1)) * 10000))
        if 30000 <= val <= 1000000:
            return val
    # 3) e.g. "120,000원", "50,000 원"
    vals = []
    for raw in re.findall(r"(\d{2,3},\d{3})\s*원", cleaned):
        v = int(raw.replace(",", ""))
        if 30000 <= v <= 1000000:
            vals.append(v)
    if vals:
        return vals[0]
    return None


def fetch_ss_ready_price(book_url, headers):
    if not book_url or "/mypage/reservation_ready/" not in book_url:
        return None
    try:
        r = requests.get(book_url, headers=headers, timeout=3.5)
        r.encoding = "utf-8"
        if r.status_code != 200:
            return None
        txt = strip_tags(r.text)
        # Prefer explicit fare labels on reservation_ready page
        for pat in (
            r"(?:승선료|선비|요금|1인(?:기준)?|참가비|이용요금)\s*[:：]?\s*(\d{2,3},\d{3})\s*원",
            r"(\d{2,3},\d{3})\s*원",
        ):
            for raw in re.findall(pat, txt):
                v = int(raw.replace(",", ""))
                if 20000 <= v <= 1000000:
                    return v
    except Exception:
        pass
    return None


def parse_sunsang24(html_text, target_date, base_url):
    marker = f'id="d{target_date}"'
    start = html_text.find(marker)
    if start == -1:
        return {"ok": True, "status": "일정 없음", "tide": "", "units": [], "source_url": base_url}

    end = html_text.find('class="_visible shipsinfo_daywarp', start + 40)
    if end == -1:
        end = html_text.find("<!-- 날짜 리스트 끝", start + 40)
    block = html_text[start:end] if end != -1 else html_text[start : start + 45000]

    # tide
    m_tide = re.search(r'<td class="date_info2"[^>]*>(.*?)</td>', block, flags=re.S)
    tide = strip_tags(m_tide.group(1)) if m_tide else ""

    # split by ship unit
    unit_starts = [m.start() for m in re.finditer(r'<table class="ship_unit_', block)]
    units = []
    for i, u_start in enumerate(unit_starts):
        u_end = unit_starts[i + 1] if i + 1 < len(unit_starts) else len(block)
        seg = block[u_start:u_end]
        plain = strip_tags(seg)

        m_name = re.search(r'<td class="ship_info".*?<div class="title">(.*?)</div>', seg, flags=re.S)
        name = strip_tags(m_name.group(1)) if m_name else ""

        m_sno = re.search(r'data-schedule_no="(\d+)"', seg)
        sno = m_sno.group(1) if m_sno else "0"

        # remain & reserved
        remain = None
        reserved = None
        m_rem = re.search(r"남은\s*자리\s*(\d+)\s*명?", plain)
        if m_rem:
            remain = int(m_rem.group(1))
        m_res = re.search(r"예약\s*/?\s*(\d+)\s*명?", plain)
        if m_res:
            reserved = int(m_res.group(1))

        # status
        if "기상악화" in plain:
            status = "기상악화"
        elif "점검일" in plain or "휴항" in plain:
            status = "휴항/점검"
        elif "예약완료" in plain or "예약마감" in plain or remain == 0:
            status = "마감"
        elif "출항확정" in plain:
            status = "출항확정"
        elif "대기하기" in plain:
            status = "대기"
        elif "예약가능" in plain or (remain is not None and remain > 0) or "바로예약" in plain or "예약하기" in plain:
            status = "예약가능"
        else:
            status = "확인필요"

        # species/notice short snippet
        m_notice = re.search(r'<div class="editor_memo_pc">(.*?)</div>\s*</li>', seg, flags=re.S)
        species = strip_tags(m_notice.group(1))[:60] if m_notice else ""
        if not species:
            m_fish = re.search(r"(주꾸미|쭈꾸미|갑오징어|쭈갑|갈치|광어|우럭|참돔|문어|농어|삼치|부시리|방어|감성돔|돌돔|타이라바|지깅|외수질|한치|백조기|다잡아)", plain)
            species = m_fish.group(1) if m_fish else ""

        book_url = f"{base_url}/mypage/reservation_ready/{sno}" if sno and sno != "0" else f"{base_url}/ship/schedule_fleet/{target_date[:7].replace('-', '')}"
        price = extract_price(plain)
        units.append({
            "name": name,
            "status": status,
            "remain": remain,
            "reserved": reserved,
            "species": species,
            "price": price,
            "schedule_no": sno,
            "book_url": book_url,
        })

    return {
        "ok": True,
        "tide": tide,
        "units": units,
        "status": units[0]["status"] if len(units) == 1 else ("정상" if units else "일정 없음"),
    }


def parse_thefishing(html_text, target_date, base_url):
    y, m, d = target_date.split("-")
    date_kr = f"{y}년 {m}월 {d}일"
    date_kr2 = f"{y}년 {int(m)}월 {int(d)}일"

    idx = html_text.find(date_kr)
    if idx == -1:
        idx = html_text.find(date_kr2)
    if idx == -1:
        return {"ok": True, "status": "일정 없음", "tide": "", "units": []}

    # Slice block until next date header or reasonable cap
    next_m = re.search(r"\d{4}년\s*\d{1,2}월\s*\d{1,2}일,\s*[월화수목금토일]요일", html_text[idx + 20 :])
    block = html_text[idx : idx + 20 + next_m.start()] if next_m else html_text[idx : idx + 25000]

    # tide from header like "2027년 09월 23일, 목요일, 14물"
    m_tide = re.search(r",\s*([0-9]+물|사리|조금|무시|한객기|대객기)", block[:200])
    tide = m_tide.group(1) if m_tide else ""

    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", block, flags=re.S | re.I)
    units = []
    for row in rows:
        tds = re.findall(r"<td[^>]*>(.*?)</td>", row, flags=re.S | re.I)
        if len(tds) < 3:
            continue
        col0_raw, col1_raw, col2_raw = tds[0], tds[1], tds[2]
        c0 = strip_tags(col0_raw)
        c1 = strip_tags(col1_raw)
        c2 = strip_tags(col2_raw)
        if not c0 or "선박명" in c0:
            continue

        # ship name (remove button text)
        ship_name = re.sub(r"(예약하기|대기하기|예약완료|예약마감|휴항|점검일|출항확정).*$", "", c0).strip()
        if not ship_name:
            continue

        remain = None
        m_rem = re.search(r"(\d+)\s*명", c2)
        if m_rem:
            remain = int(m_rem.group(1))

        if "예약완료" in c2 or "예약마감" in c2 or "예약완료" in c0 or remain == 0:
            status = "마감"
        elif "기상악화" in (c0 + c1 + c2):
            status = "기상악화"
        elif "휴항" in (c0 + c1 + c2) or "점검" in (c0 + c1 + c2):
            status = "휴항/점검"
        elif "대기하기" in c0:
            status = "대기"
        elif "예약하기" in c0 or (remain is not None and remain > 0):
            status = "예약가능"
        else:
            status = "일정 없음" if not c2 and not c1 else "확인필요"

        book_url = f"{base_url}/index.php?mid=bk&year={y}&month={m}&day={d}#list"
        m_pop = re.search(r"f_popup\('([^']+)'", col0_raw)
        if m_pop:
            book_url = urljoin(base_url + "/", m_pop.group(1))

        price = extract_price(c0 + " " + c1 + " " + c2)
        units.append({
            "name": ship_name,
            "status": status,
            "remain": remain,
            "reserved": None,
            "species": c1[:60],
            "price": price,
            "schedule_no": "",
            "book_url": book_url,
        })

    return {
        "ok": True,
        "tide": tide,
        "units": units,
        "status": units[0]["status"] if len(units) == 1 else ("정상" if units else "일정 없음"),
    }


def fetch_one(url, date_str, platform, ship_name=""):
    base = norm_base_url(url)
    if not base:
        return {"ok": False, "error": "유효하지 않은 URL", "url": url}
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", date_str or ""):
        return {"ok": False, "error": "날짜 형식 오류", "url": base}

    is_ss = platform == "선상24" or "sunsang24.com" in base
    key = f"v3|{base}|{date_str}|{'ss' if is_ss else 'tf'}"
    headers = {"User-Agent": UA, "Accept-Language": "ko-KR,ko;q=0.9"}
    res = cache_get(key)
    if res is None:
        try:
            if is_ss:
                ym = date_str[:7].replace("-", "")
                page_url = f"{base}/ship/schedule_fleet/{ym}"
                r = requests.get(page_url, headers=headers, timeout=5.5)
                r.encoding = "utf-8"
                if r.status_code != 200:
                    res = {"ok": False, "error": f"HTTP {r.status_code}", "source_url": page_url}
                else:
                    res = parse_sunsang24(r.text, date_str, base)
                    res["source_url"] = page_url
            else:
                y, m, d = date_str.split("-")
                page_url = f"{base}/index.php?mid=bk&year={y}&month={m}&day={d}#list"
                r = requests.get(page_url, headers=headers, timeout=5.5)
                if r.encoding is None or r.encoding.lower() in ("iso-8859-1", "latin-1"):
                    r.encoding = r.apparent_encoding or "utf-8"
                if r.status_code != 200:
                    res = {"ok": False, "error": f"HTTP {r.status_code}", "source_url": page_url}
                else:
                    res = parse_thefishing(r.text, date_str, base)
                    res["source_url"] = page_url
        except requests.Timeout:
            res = {"ok": False, "error": "응답 지연(타임아웃)", "source_url": base}
        except Exception:
            res = {"ok": False, "error": "접속 실패", "source_url": base}

        kst = timezone(timedelta(hours=9))
        res["checked_at"] = datetime.now(kst).strftime("%H:%M")
        res["cached"] = False
        if res.get("ok"):
            cache_set(key, res)

    # Match specific ship inside fleet
    units = res.get("units") or []
    matched = None
    if ship_name and units:
        target_n = norm_ship_name(ship_name)
        for u in units:
            un = norm_ship_name(u.get("name"))
            if un and target_n and (un == target_n or un in target_n or target_n in un):
                matched = u
                break
        if matched is None and len(units) == 1:
            matched = units[0]

    if matched is not None and is_ss and (matched.get("price") is None or matched.get("price", 0) < 40000):
        burl = matched.get("book_url") or ""
        p = fetch_ss_ready_price(burl, headers)
        if p is not None:
            matched["price"] = p
            if res.get("ok"):
                cache_set(key, res)

    out = dict(res)
    out["url"] = base
    out["ship"] = ship_name
    out["matched"] = matched
    out["date"] = date_str
    return out


@app.get("/api/load")
def load():
    return jsonify(ready=True, version="2.0")


@app.get("/api/live")
def live():
    date_str = request.args.get("date", "")
    url = request.args.get("url", "")
    platform = request.args.get("platform", "")
    ship = request.args.get("ship", "")
    return jsonify(fetch_one(url, date_str, platform, ship))


@app.post("/api/live_batch")
def live_batch():
    body = request.get_json(silent=True) or {}
    date_str = body.get("date", "")
    items = (body.get("items") or [])[:6]
    if not items:
        return jsonify(ok=True, results={})

    results = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {
            ex.submit(
                fetch_one,
                it.get("url", ""),
                date_str,
                it.get("platform", ""),
                it.get("ship", ""),
            ): it.get("n") or it.get("url", "")
            for it in items
        }
        try:
            for fut in as_completed(futs, timeout=8.0):
                k = futs[fut]
                try:
                    results[str(k)] = fut.result()
                except Exception:
                    results[str(k)] = {"ok": False, "error": "조회 실패"}
        except Exception:
            pass

    return jsonify(ok=True, date=date_str, results=results)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port)
