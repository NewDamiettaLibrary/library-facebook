# =====================================================================
# post_agent.py — ينشر أنشطة المكتبة على صفحة الفيسبوك تلقائيًا
#
# التدفق: Google Sheet (إجابات الفورم) -> اختيار الأنشطة -> كتابة البوست -> نشر
#
# القواعد:
#   1) نشاط تاريخه لسه جاي      -> إعلان "قريبًا" بصورته (أولوية، لحد MAX_PER_RUN في المرة)
#   2) نشاط اتسجّل بعد أول تشغيل -> ينزل (إعلان لو تاريخه جاي، وإلا "من أنشطتنا السابقة")
#   3) الأنشطة القديمة (قبل أول تشغيل) -> بوست واحد في اليوم، بصيغة "من أنشطتنا السابقة"
#   * ما يتنشرش نفس النشاط مرتين: المنشور بيتسجّل في posted.json
#   * أي خانة "لم يذكر" أو فاضية بتتشال من البوست
#
# الإعدادات (متغيرات بيئة / GitHub Secrets):
#   FB_PAGE_ID, FB_PAGE_TOKEN   مطلوبين للنشر الفعلي
#   DRY_RUN=1                   يطبع البوستات من غير ما ينشر (للتجربة)
#   CSV_PATH                    ملف CSV محلي بدل الـ Sheet (للتجربة)
# =====================================================================
import csv
import hashlib
import io
import json
import os
import re
import sys
from datetime import date, datetime
from zoneinfo import ZoneInfo

import requests

SHEET_ID = "1tyWJPls_HErmRxtlLry3Q-J_Cf0x-7bHZ94Aeqz4-U8"
CSV_URL = f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/export?format=csv"
STATE_FILE = "posted.json"
GRAPH = "https://graph.facebook.com/v21.0"
TZ = ZoneInfo("Africa/Cairo")

LIBRARY = "مكتبة مصر العامة بدمياط الجديدة"
HASHTAGS = "#مكتبة_مصر_العامة #دمياط_الجديدة"
MAX_PER_RUN = 3          # أقصى عدد بوستات جديدة/قادمة في التشغيل الواحد
MAX_AHEAD_DAYS = 60      # الإعلان "قريبًا" بس لو الموعد خلال المدة دي (غير كده غالبًا غلط في التاريخ)
MAX_SUMMARY = 3000       # أقصى طول للملخص في البوست
EMPTY = {"", "لم يذكر", "لم يُذكر", "لا يوجد", "-", "nan", "none"}


# ------------------------- أدوات نصوص -------------------------
def norm(s):
    """توحيد الحروف العربية عشان أسماء الأعمدة تتطابق حتى لو اتغيرت ة/ه أو ى/ي."""
    s = re.sub(r"[أإآ]", "ا", str(s)).replace("ى", "ي").replace("ة", "ه").replace("ؤ", "و").replace("ئ", "ي")
    return re.sub(r"\s+", " ", s).strip()


def clean(v):
    v = (v or "").strip()
    return "" if norm(v).lower() in {norm(x) for x in EMPTY} else v


def shorten(text, limit):
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    for sep in ("۔", ".", "،", " "):          # نقص عند آخر جملة/كلمة كاملة
        i = cut.rfind(sep)
        if i > limit * 0.6:
            return cut[:i].rstrip("،, ") + "…"
    return cut + "…"


def parse_date(s):
    m = re.search(r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})", s or "")
    if not m:
        return None
    try:
        return date(int(m[1]), int(m[2]), int(m[3]))
    except ValueError:
        return None


# ------------------------- قراية الـ Sheet -------------------------
COLS = {  # اسم داخلي -> كلمة مميزة في عنوان العمود
    "ts": "طابع زمني", "audience": "الجمهور", "image": "صوره", "name": "اسم النشاط",
    "who": "المسئول عنه", "role": "وظيفه", "summary": "ملخص", "join": "كيفيه الاشتراك",
    "when": "تاريخ انعقاد",
}


def load_rows():
    path = os.environ.get("CSV_PATH")
    if path:
        text = open(path, encoding="utf-8-sig").read()
    else:
        r = requests.get(CSV_URL, timeout=60)
        r.raise_for_status()
        if "text/csv" not in r.headers.get("content-type", ""):
            sys.exit("الـ Sheet مش مشارك بصلاحية 'أي شخص لديه الرابط' (Viewer)")
        text = r.content.decode("utf-8-sig")
    reader = csv.reader(io.StringIO(text))
    header = next(reader)
    idx = {}
    for key, word in COLS.items():
        for i, h in enumerate(header):
            if norm(word) in norm(h):
                idx[key] = i
                break
    missing = [k for k in ("ts", "name") if k not in idx]
    if missing:
        sys.exit(f"ما لقيتش أعمدة: {missing} — راجع أسماء الأعمدة في الـ Sheet")
    rows = []
    for line in reader:
        row = {k: clean(line[i]) if i < len(line) else "" for k, i in idx.items()}
        if not row.get("name"):
            continue
        row["id"] = hashlib.sha1((row["ts"] + "|" + row["name"]).encode()).hexdigest()[:16]
        row["reg_date"] = parse_date(row["ts"])
        row["event_date"] = parse_date(row.get("when", ""))
        rows.append(row)
    return rows


# ------------------------- كتابة البوست -------------------------
def build_post(row, upcoming):
    if upcoming:
        head = f"📢 قريبًا في {LIBRARY}"
    else:
        head = f"📚 من أنشطتنا السابقة في {LIBRARY}"
    lines = [head, "", f"✨ {row['name']}"]
    if row.get("event_date") and upcoming:
        lines.append(f"📅 الموعد: {row['event_date']:%Y/%m/%d}")
    if row.get("audience"):
        lines.append(f"👥 الجمهور: {row['audience']}")
    if row.get("summary"):
        lines += ["", shorten(row["summary"], MAX_SUMMARY)]
    if row.get("who"):
        who = shorten(row["who"], 300)
        lines += ["", f"👤 المسئول: {who}"]
    if row.get("join") and upcoming:
        j = shorten(row["join"], 150)
        lines.append("📞 " + j if j.startswith("للاشتراك") else f"📞 للاشتراك والحجز: {j}")
    lines += ["", HASHTAGS]
    return "\n".join(lines)


# ------------------------- الصورة من Drive -------------------------
def fetch_image(cell):
    """ينزّل أول صورة في الخانة. لو مش متاحة (خاصة/مش صورة) يرجّع None والبوست ينزل نص بس."""
    m = re.search(r"(?:id=|/d/)([\w-]{20,})", cell or "")
    if not m:
        return None
    try:
        r = requests.get("https://drive.usercontent.google.com/download",
                         params={"id": m[1], "export": "download"}, timeout=60)
        if r.ok and r.headers.get("content-type", "").startswith("image/"):
            return r.content
        print("⚠️ الصورة مش متاحة للتحميل (تأكدي إن مجلد الصور مشارك 'أي شخص لديه الرابط'):", m[1])
    except requests.RequestException as e:
        print("⚠️ تعذّر تحميل الصورة:", e)
    return None


# ------------------------- النشر -------------------------
def publish(message, image):
    page, token = os.environ["FB_PAGE_ID"], os.environ["FB_PAGE_TOKEN"]
    if image:
        r = requests.post(f"{GRAPH}/{page}/photos", data={"caption": message, "access_token": token},
                          files={"source": ("activity.jpg", image)}, timeout=120)
    else:
        r = requests.post(f"{GRAPH}/{page}/feed", data={"message": message, "access_token": token}, timeout=60)
    if not r.ok:
        raise RuntimeError(f"فيسبوك رفض النشر: {r.status_code} {r.text[:300]}")
    return r.json().get("id") or r.json().get("post_id")


# ------------------------- الحالة (المنشور) -------------------------
def load_state():
    if os.path.exists(STATE_FILE):
        return json.load(open(STATE_FILE, encoding="utf-8"))
    return {}


def save_state(st):
    json.dump(st, open(STATE_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


# ------------------------- التشغيل -------------------------
def main():
    dry = os.environ.get("DRY_RUN") == "1"
    today = datetime.now(TZ).date()
    st = load_state()
    st.setdefault("start_date", today.isoformat())     # أول تشغيل = بداية "الجديد"
    st.setdefault("posted", {})
    start = date.fromisoformat(st["start_date"])
    rows = [r for r in load_rows() if r["id"] not in st["posted"]]
    print(f"📋 {len(rows)} نشاط لسه ما اتنشرش | بداية الجديد: {start}")

    def is_up(r):
        d = r["event_date"]
        return bool(d) and 0 <= (d - today).days <= MAX_AHEAD_DAYS

    for r in rows:
        d = r["event_date"]
        if d and (d - today).days > MAX_AHEAD_DAYS:
            print(f"⚠️ تاريخ بعيد (غالبًا غلط): {r['name']} -> {d}")
    upcoming = sorted([r for r in rows if is_up(r)], key=lambda r: r["event_date"])
    fresh = [r for r in rows if not is_up(r) and r["reg_date"] and r["reg_date"] >= start]
    backlog = [r for r in rows if r not in upcoming and r not in fresh]
    backlog.sort(key=lambda r: (r["reg_date"] or date.min, r["ts"]))

    queue = (upcoming + fresh)[:MAX_PER_RUN]
    posted_today = any(v.get("date") == today.isoformat() for v in st["posted"].values())
    if not queue and backlog and not posted_today:    # بوست قديم واحد في اليوم
        queue = [backlog[0]]

    if not queue:
        print("مفيش حاجة تتنشر دلوقتي ✅")
        return
    for r in queue:
        up = is_up(r)
        msg = build_post(r, up)
        img = fetch_image(r.get("image")) if not dry or os.environ.get("CSV_PATH") is None else None
        print("\n" + "=" * 50, "\n" + msg, f"\n[صورة: {'نعم' if img else 'لا'}]")
        if dry:
            continue
        post_id = publish(msg, img)
        st["posted"][r["id"]] = {"name": r["name"], "date": today.isoformat(), "fb_id": post_id}
        save_state(st)                                 # نحفظ بعد كل بوست عشان ما يتكررش لو حصل خطأ
        print("✅ اتنشر:", post_id)
    if dry:
        print("\n(تجربة DRY_RUN — ما اتنشرش حاجة ولا اتحفظت حالة)")
    else:
        save_state(st)


if __name__ == "__main__":
    main()
