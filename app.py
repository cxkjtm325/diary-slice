# -*- coding: utf-8 -*-
"""
日记切片 · 后端
------------------------------------------------------------------
只用 Python 自带的标准库，不需要安装任何第三方包。
运行方式：双击「启动日记切片.bat」，或者命令行执行：python app.py
然后在浏览器打开 http://127.0.0.1:8000

代码结构（按顺序读就行）：
  1. 读配置（.env 里的 API Key）
  2. 数据库：建表 + 增删改查
  3. AI：推荐标签 / 找相似事件 / 找缺失感受并给建议
  4. 网页接口：把上面这些暴露成 HTTP 接口
"""
import json
import os
import re
import sqlite3
import sys
import threading
import urllib.error
import urllib.request
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

BASE = Path(__file__).resolve().parent
DB_PATH = BASE / "data.db"
INDEX_PATH = BASE / "index.html"

# 标签的「轴」：一个标签可以同时属于好几类，比如「陪伴」既是关系需求也是正面情绪
AXES = ["正面情绪", "负面情绪", "关系需求", "自我成长", "体验品质", "日常类型"]

# 判断「缺什么感受」时，只看这两根轴
GAP_AXES = ["正面情绪", "关系需求"]


# ---------------------------------------------------------------- 1. 配置
def load_env():
    """把 .env 文件里的内容读进环境变量（Key 只放在本地文件里，不写进代码）"""
    path = BASE / ".env"
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def ensure_env_file():
    """第一次运行、还没有 .env 时，自动从 .env.example 复制一份出来"""
    env_path = BASE / ".env"
    example = BASE / ".env.example"
    if env_path.exists() or not example.exists():
        return False
    env_path.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
    return True


CREATED_ENV = ensure_env_file()
load_env()
API_KEY = os.environ.get("DEEPSEEK_API_KEY", "").strip()
API_BASE = os.environ.get("DEEPSEEK_BASE", "https://api.deepseek.com").rstrip("/")
MODEL = os.environ.get("DEEPSEEK_MODEL", "deepseek-chat")
MOCK = os.environ.get("MOCK_AI", "0").strip() == "1"


class ApiError(Exception):
    """带 HTTP 状态码的错误，会被统一转换成 {"error": "..."} 返回给网页"""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def now_text():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


# ---------------------------------------------------------------- 2. 数据库
def connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = connect()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS entries(
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            text       TEXT NOT NULL,              -- 一件事
            feeling    TEXT NOT NULL DEFAULT '',   -- 这件事带给我的感受
            score      INTEGER NOT NULL DEFAULT 3, -- 1~5 分，越高代表越开心
            deleted    INTEGER NOT NULL DEFAULT 0, -- 软删除：不真删，只是藏起来
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS tags(
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            name       TEXT NOT NULL UNIQUE,
            categories TEXT NOT NULL DEFAULT ''    -- 用逗号分隔的多个类别
        );
        CREATE TABLE IF NOT EXISTS entry_tags(
            entry_id INTEGER NOT NULL,
            tag_id   INTEGER NOT NULL,
            PRIMARY KEY(entry_id, tag_id)
        );
        """
    )
    conn.commit()
    conn.close()


def row_to_entry(conn, row):
    tags = [
        {"name": r["name"], "categories": r["categories"]}
        for r in conn.execute(
            "SELECT t.name, t.categories FROM entry_tags et "
            "JOIN tags t ON t.id = et.tag_id WHERE et.entry_id = ? ORDER BY t.name",
            (row["id"],),
        )
    ]
    return {
        "id": row["id"],
        "text": row["text"],
        "feeling": row["feeling"],
        "score": row["score"],
        "created_at": row["created_at"],
        "tags": tags,
    }


def list_entries(limit=None):
    conn = connect()
    sql = "SELECT * FROM entries WHERE deleted = 0 ORDER BY id DESC"
    if limit:
        sql += " LIMIT %d" % int(limit)
    rows = conn.execute(sql).fetchall()
    result = [row_to_entry(conn, r) for r in rows]
    conn.close()
    return result


def get_entry(entry_id):
    conn = connect()
    row = conn.execute(
        "SELECT * FROM entries WHERE id = ? AND deleted = 0", (entry_id,)
    ).fetchone()
    if not row:
        conn.close()
        raise ApiError(404, "找不到这条记录")
    entry = row_to_entry(conn, row)
    conn.close()
    return entry


def normalize_tags(raw):
    """网页可能传来字符串数组，也可能是 {name, categories} 对象数组"""
    items = []
    for item in raw or []:
        if isinstance(item, dict):
            name = str(item.get("name") or "").strip()
            cats = str(item.get("categories") or "").strip()
        else:
            name = str(item).strip()
            cats = ""
        if name:
            cats = ",".join([c for c in cats.split(",") if c.strip() in AXES])
            items.append((name, cats))
    # 去重，保留先后顺序
    seen, unique = set(), []
    for name, cats in items:
        if name not in seen:
            seen.add(name)
            unique.append((name, cats))
    return unique


def save_entry(payload, entry_id=None):
    text = str(payload.get("text") or "").strip()
    if not text:
        raise ApiError(400, "「今天发生了什么」不能是空的")
    feeling = str(payload.get("feeling") or "").strip()
    try:
        score = int(payload.get("score") or 3)
    except (TypeError, ValueError):
        score = 3
    score = max(1, min(5, score))
    tags = normalize_tags(payload.get("tags"))

    conn = connect()
    if entry_id is None:
        cur = conn.execute(
            "INSERT INTO entries(text, feeling, score, created_at) VALUES(?,?,?,?)",
            (text, feeling, score, now_text()),
        )
        entry_id = cur.lastrowid
    else:
        if not conn.execute(
            "SELECT 1 FROM entries WHERE id = ? AND deleted = 0", (entry_id,)
        ).fetchone():
            conn.close()
            raise ApiError(404, "找不到这条记录")
        conn.execute(
            "UPDATE entries SET text = ?, feeling = ?, score = ? WHERE id = ?",
            (text, feeling, score, entry_id),
        )

    # 先清空这条记录的标签，再重新挂上
    conn.execute("DELETE FROM entry_tags WHERE entry_id = ?", (entry_id,))
    for name, cats in tags:
        conn.execute("INSERT OR IGNORE INTO tags(name) VALUES(?)", (name,))
        row = conn.execute("SELECT id, categories FROM tags WHERE name = ?", (name,)).fetchone()
        # 用户自己新建的标签原本没有类别，如果 AI 给过类别就补上
        if cats and not row["categories"]:
            conn.execute("UPDATE tags SET categories = ? WHERE id = ?", (cats, row["id"]))
        conn.execute(
            "INSERT OR IGNORE INTO entry_tags(entry_id, tag_id) VALUES(?,?)",
            (entry_id, row["id"]),
        )
    conn.commit()
    conn.close()
    return get_entry(entry_id)


def delete_entry(entry_id):
    conn = connect()
    conn.execute("UPDATE entries SET deleted = 1 WHERE id = ?", (entry_id,))
    conn.commit()
    conn.close()
    return {"ok": True}


def tag_pool():
    """标签库：每个标签被用过几次、平均多少分——这是「个性化」的数据基础"""
    conn = connect()
    rows = conn.execute(
        """
        SELECT t.name,
               t.categories,
               SUM(CASE WHEN e.id IS NOT NULL THEN 1 ELSE 0 END) AS uses,
               COALESCE(AVG(CASE WHEN e.id IS NOT NULL THEN e.score END), 0) AS avg_score
        FROM tags t
        LEFT JOIN entry_tags et ON et.tag_id = t.id
        LEFT JOIN entries e ON e.id = et.entry_id AND e.deleted = 0
        GROUP BY t.id
        ORDER BY uses DESC, t.name
        """
    ).fetchall()
    conn.close()
    return [
        {
            "name": r["name"],
            "categories": r["categories"],
            "uses": r["uses"] or 0,
            "avg_score": round(r["avg_score"] or 0, 1),
        }
        for r in rows
    ]


# ---------------------------------------------------------------- 3. AI
def parse_json(text):
    """模型有时会包一层 ```json，这里做容错"""
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        text = text[start : end + 1]
    try:
        return json.loads(text)
    except Exception:
        raise ApiError(502, "AI 返回的内容没法解析，再点一次试试")


def call_ai(system, user, kind):
    if MOCK:
        return mock_reply(kind, user)
    if not API_KEY:
        raise ApiError(
            400,
            "还没有填 DeepSeek 的 Key。打开 diary-slice 文件夹里的 .env 文件，"
            "在 DEEPSEEK_API_KEY= 后面贴上你的 Key，然后关掉窗口重新启动。",
        )

    payload = {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "response_format": {"type": "json_object"},
        "temperature": 0.8,
        "max_tokens": 900,
    }

    def post(body):
        request = urllib.request.Request(
            API_BASE + "/chat/completions",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + API_KEY,
            },
        )
        with urllib.request.urlopen(request, timeout=90) as response:
            return json.loads(response.read().decode("utf-8"))

    try:
        try:
            data = post(payload)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "ignore")
            # 有些平台（含部分中转站）不支持「强制输出 JSON」这个参数，
            # 那就去掉它再试一次——只要提示词写得够死，模型一般还是会照格式回
            if exc.code == 400 and "response_format" in detail:
                payload.pop("response_format", None)
                data = post(payload)
            else:
                raise
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "ignore")[:300]
        if exc.code == 401:
            raise ApiError(
                502,
                "平台不认这个 Key（401）。.env 里的「接口地址」和「Key」必须是同一家的："
                "DeepSeek 用 https://api.deepseek.com，Kimi 用 https://api.moonshot.cn/v1。"
                "拿不准就双击「测试连接.bat」自查一下。",
            )
        if exc.code == 402:
            raise ApiError(502, "账户余额不足（402），去平台充一点就能继续用。")
        if exc.code == 404:
            raise ApiError(502, "接口地址不对（404）。检查 .env 里的 DEEPSEEK_BASE 有没有少写 /v1。")
        raise ApiError(502, "调用失败（HTTP %s）：%s" % (exc.code, detail))
    except Exception as exc:
        raise ApiError(502, "连不上模型服务（%s）。检查网络，或者关掉代理软件再试。" % exc)

    content = data["choices"][0]["message"]["content"]
    return parse_json(content)


def mock_reply(kind, user):
    """测试模式：不联网也能验证整个流程"""
    if kind == "suggest":
        return {
            "tags": [
                {"name": "陪伴", "categories": "关系需求,正面情绪", "why": "测试模式"},
                {"name": "开心", "categories": "正面情绪", "why": "测试模式"},
            ],
            "note": "（测试模式：这是假的推荐）",
        }
    return {
        "similar": None,
        "missing": ["陪伴"],
        "suggestion": "（测试模式）这是一句假的建议，用来验证界面能不能正常显示。",
    }


SUGGEST_SYSTEM = """你是一个中文日记应用里的「标签助手」。用户会告诉你他刚记录的一件事和感受，
你要为它挑出真正贴切的标签。

规则：
1. 优先复用「已有标签」里的词。意思一样就绝不再造新词（已有「开心」就不要给「高兴」）。
2. 只有当已有标签确实表达不了时，才允许新建，而且最多新建 1 个。
3. 宁缺毋滥。不符合的标签一个都不要给，不要为了凑数推荐。一般给 2~4 个。
4. 每个标签要归属到下面这些类别里（可以多个，用英文逗号分隔）：
   %s
输出 JSON，不要任何多余文字：
{"tags":[{"name":"陪伴","categories":"关系需求,正面情绪","why":"一句话说明为什么贴切"}],"note":"可选的一句简短点评"}"""


INSIGHT_SYSTEM = """你是一个懂人心、但绝不说教的日记分析助手。你会看到用户刚写的一条记录，
以及他过去写过的记录。请完成两件事，只输出 JSON。

第一件事，找相似：
在「过去的记录」里找最多 1 条和当前这条在情境或情感上最相似的。没有就填 null，不要硬凑。
similar.id 必须是列表里给出的编号，你自己编的编号会被丢弃。

第二件事，找缺口并给建议：
1. 看当前这条记录缺了哪些感受，只能从「正面情绪」和「关系需求」两类标签里挑，最多 2 个。
2. 在过去的记录里找那些正好带着这些感受的经历，把建议落在它上面。
3. 建议必须具体到能今天就做，并且要提到那条过去记录的具体内容，不要泛泛而谈。
4. 建议 60 字以内，像朋友说话。禁止出现「你应该」「你要相信」「一切都会好的」这类说教和空话。
5. 语气跟着当前记录的评分走：1~2 分柔和克制，3 分平稳，4~5 分轻快。
如果确实找不到合适的切入点，就给一句最朴素的、和当前事情直接相关的话，也不要凑一个不合适的方案。

输出 JSON：
{"similar":{"id":3,"reason":"为什么像，30 字内"},"missing":["陪伴","开心"],"suggestion":"……"}"""


def ai_suggest(payload):
    text = str(payload.get("text") or "").strip()
    feeling = str(payload.get("feeling") or "").strip()
    if not text:
        raise ApiError(400, "先写点内容，再让 AI 猜标签")
    try:
        score = int(payload.get("score") or 3)
    except (TypeError, ValueError):
        score = 3

    pool = tag_pool()[:60]
    pool_text = "、".join(
        "%s(%s)" % (t["name"], t["categories"] or "未分类") for t in pool
    ) or "（还没有任何标签，这可能是第一条）"

    user = (
        "事件：%s\n感受：%s\n评分：%d/5（越高代表这件事当时带给他的好心情越多）\n已有标签：%s"
        % (text, feeling or "（没写）", score, pool_text)
    )
    result = call_ai(SUGGEST_SYSTEM % "、".join(AXES), user, "suggest")

    tags = []
    for item in result.get("tags") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        cats = [
            c.strip()
            for c in str(item.get("categories") or "").split(",")
            if c.strip() in AXES
        ]
        tags.append(
            {
                "name": name,
                "categories": ",".join(cats),
                "why": str(item.get("why") or "").strip(),
            }
        )
    if not tags:
        raise ApiError(502, "AI 这次没给出可用的标签，再点一次试试")
    return {"tags": tags[:5], "note": str(result.get("note") or "").strip()}


def ai_insight(payload):
    try:
        entry_id = int(payload.get("entry_id"))
    except (TypeError, ValueError):
        raise ApiError(400, "缺少记录编号")

    current = get_entry(entry_id)
    history = [e for e in list_entries() if e["id"] != entry_id]

    if not history:
        return {
            "similar": None,
            "missing": [],
            "suggestion": "这是你的第一条记录。再写几条之后，这里就能看出你反复需要的那几种感受了。",
            "empty": True,
        }

    history = history[:40]

    def tag_names(entry):
        return "、".join(t["name"] for t in entry["tags"]) or "无"

    lines = []
    for i, entry in enumerate(history, 1):
        short = entry["text"].replace("\n", " ")
        if len(short) > 60:
            short = short[:60] + "…"
        lines.append(
            "%d. [id=%d] %s｜评分%d｜标签：%s"
            % (i, entry["id"], short, entry["score"], tag_names(entry))
        )

    # 本地先算一遍「哪些感受对你来说分值高」，再交给模型，个性化就落在这里
    stats = [
        t
        for t in tag_pool()
        if t["uses"] > 0
        and t["avg_score"] >= 3.5
        and any(axis in t["categories"] for axis in GAP_AXES)
    ]
    stats.sort(key=lambda t: (t["avg_score"], t["uses"]), reverse=True)
    stats_text = "、".join(
        "%s %s分/%d次" % (t["name"], t["avg_score"], t["uses"]) for t in stats[:8]
    ) or "（还没有足够的数据）"

    user = (
        "当前记录：\n事件：%s\n感受：%s\n评分：%d/5\n标签：%s\n\n"
        "他历史上平均分较高、可能代表他真正需要的感受：\n%s\n\n"
        "过去的记录（共 %d 条，越靠前越新）：\n%s"
        % (
            current["text"],
            current["feeling"] or "（没写）",
            current["score"],
            tag_names(current),
            stats_text,
            len(history),
            "\n".join(lines),
        )
    )

    result = call_ai(INSIGHT_SYSTEM, user, "insight")

    # 相似记录必须来自真实列表，模型编的编号一律作废
    by_id = {e["id"]: e for e in history}
    similar = None
    raw_similar = result.get("similar")
    if isinstance(raw_similar, dict):
        try:
            sid = int(raw_similar.get("id"))
        except (TypeError, ValueError):
            sid = None
        if sid in by_id:
            similar = {
                "id": sid,
                "text": by_id[sid]["text"],
                "created_at": by_id[sid]["created_at"],
                "reason": str(raw_similar.get("reason") or "").strip(),
            }

    missing = [
        str(m).strip()
        for m in (result.get("missing") or [])
        if str(m).strip()
    ][:2]

    suggestion = str(result.get("suggestion") or "").strip()
    if not suggestion:
        raise ApiError(502, "AI 这次没给出建议，再点一次试试")

    return {"similar": similar, "missing": missing, "suggestion": suggestion, "empty": False}


# ---------------------------------------------------------------- 4. 网页接口
ROUTES = []


def route(method, pattern):
    def decorator(func):
        ROUTES.append((method, re.compile("^" + pattern + "$"), func))
        return func

    return decorator


@route("GET", r"/api/entries")
def api_list(payload, match):
    return {"entries": list_entries()}


@route("POST", r"/api/entries")
def api_create(payload, match):
    return {"entry": save_entry(payload)}


@route("PUT", r"/api/entries/(\d+)")
def api_update(payload, match):
    return {"entry": save_entry(payload, int(match.group(1)))}


@route("DELETE", r"/api/entries/(\d+)")
def api_delete(payload, match):
    return delete_entry(int(match.group(1)))


@route("GET", r"/api/tags")
def api_tags(payload, match):
    return {"tags": tag_pool()}


@route("POST", r"/api/ai/suggest")
def api_suggest(payload, match):
    return ai_suggest(payload)


@route("POST", r"/api/ai/insight")
def api_insight(payload, match):
    return ai_insight(payload)


class Handler(BaseHTTPRequestHandler):
    server_version = "DiarySlice/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("  %s\n" % (fmt % args))

    def send_json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, path, ctype):
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def read_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            raise ApiError(400, "请求内容不是合法的 JSON")

    def dispatch(self, method):
        path = urlsplit(self.path).path

        if method == "GET" and path in ("/", "/index.html"):
            return self.send_file(INDEX_PATH, "text/html; charset=utf-8")
        if method == "GET" and path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return

        payload = self.read_body() if method in ("POST", "PUT") else {}
        for http_method, pattern, func in ROUTES:
            if http_method != method:
                continue
            match = pattern.match(path)
            if match:
                return self.send_json(200, func(payload, match))
        raise ApiError(404, "没有这个接口：" + path)

    def handle_one(self, method):
        try:
            self.dispatch(method)
        except ApiError as exc:
            self.send_json(exc.code, {"error": exc.message})
        except BrokenPipeError:
            pass
        except Exception as exc:  # 兜底，别让服务因为一个错误就挂掉
            import traceback

            traceback.print_exc()
            self.send_json(500, {"error": "服务器出错了：%s" % exc})

    def do_GET(self):
        self.handle_one("GET")

    def do_POST(self):
        self.handle_one("POST")

    def do_PUT(self):
        self.handle_one("PUT")

    def do_DELETE(self):
        self.handle_one("DELETE")


# ---------------------------------------------------------------- 启动
class Server(ThreadingHTTPServer):
    # Windows 上 SO_REUSEADDR 会允许两个程序抢同一个端口，
    # 那样「重新启动一次」就会有两个实例同时跑，很容易让人困惑，所以关掉它
    allow_reuse_address = False
    daemon_threads = True


def pick_port(start=8000, tries=15):
    import socket

    for port in range(start, start + tries):
        # 用「不带 SO_REUSEADDR」的方式试着绑一下，能绑上就说明这个端口真的空着
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise SystemExit("8000~8014 端口都被占用了，先把之前开着的窗口关掉再试")


def main():
    init_db()
    port = pick_port()
    url = "http://127.0.0.1:%d" % port
    try:
        server = Server(("127.0.0.1", port), Handler)
    except OSError:
        raise SystemExit(
            "端口 %d 被占用了（可能已经开着一个「日记切片」窗口）。\n"
            "先把那个窗口关掉，再重新启动。" % port
        )

    print("=" * 46, flush=True)
    print("  日记切片 已启动", flush=True)
    print("  地址：%s" % url, flush=True)
    print("  关掉这个窗口 = 关掉程序（记录不会丢）", flush=True)
    if not API_KEY and not MOCK:
        print("  注意：还没填 DeepSeek Key，AI 功能会用不了", flush=True)
        if CREATED_ENV:
            print("        已经自动生成了一份 .env，打开它把 Key 填进去再重启", flush=True)
    elif MOCK:
        print("  注意：当前是测试模式（MOCK_AI=1），AI 返回的是假数据", flush=True)
    print("=" * 46, flush=True)

    if os.environ.get("NO_BROWSER", "0") != "1":
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
