# -*- coding: utf-8 -*-
"""
发布前检查：确认 API Key 和日记数据不会被传到 GitHub 上。
双击「发布前检查.bat」即可。
"""
import re
import subprocess
import sys
from pathlib import Path

for s in (sys.stdout, sys.stderr):
    try:
        s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

BASE = Path(__file__).resolve().parent
KEY_RE = re.compile(r"sk-[A-Za-z0-9_\-]{20,}")
problems = []

print("=" * 56)
print("  发布前检查")
print("=" * 56)

# 1. .gitignore 是否存在且排除了 .env
gi = BASE / ".gitignore"
if not gi.exists():
    problems.append("没有 .gitignore，.env 会被一起上传")
else:
    lines = [x.strip() for x in gi.read_text(encoding="utf-8", errors="ignore").splitlines()]
    if ".env" in lines:
        print("[OK] .gitignore 存在，并且排除了 .env")
    else:
        problems.append(".gitignore 里没有单独一行写 .env")

# 2. 除 .env 之外，有没有文件写着 Key
hits = []
for p in BASE.rglob("*"):
    if not p.is_file() or p.name == ".env" or ".git" in p.parts:
        continue
    try:
        text = p.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        continue
    if KEY_RE.search(text):
        hits.append(p.name)
if hits:
    problems.append("这些文件里出现了疑似 Key：" + "、".join(sorted(set(hits))))
else:
    print("[OK] 除 .env 外，没有任何文件包含 Key")

# 3. 如果已经建了 git 仓库，检查 .env 有没有被跟踪
if (BASE / ".git").exists():
    try:
        out = subprocess.run(["git", "ls-files"], cwd=str(BASE),
                             capture_output=True, text=True, encoding="utf-8").stdout
        tracked = {x.strip() for x in out.splitlines()}
        bad = sorted(t for t in tracked if t in (".env", "data.db"))
        if bad:
            problems.append("git 已经跟踪了：" + "、".join(bad) + "（要撤回来，并且马上换 Key）")
        else:
            print("[OK] git 没有跟踪 .env / data.db")
    except FileNotFoundError:
        print("[--] 没找到 git 命令，跳过这项检查")
    except Exception as exc:
        print("[--] git 检查出错，跳过：", exc)
else:
    print("[--] 还没建 git 仓库，跳过这项检查")

# 4. 该有的模板文件在不在
if (BASE / ".env.example").exists():
    print("[OK] 有 .env.example，别人拿到项目知道怎么填 Key")
else:
    problems.append("缺少 .env.example")

print("-" * 56)
if problems:
    print("[X] 先别上传，有这些问题：")
    for x in problems:
        print("    -", x)
else:
    print("[OK] 可以安全发布。")
    print("     提醒：用命令行 git 上传，别用网页拖文件——")
    print("     网页上传不认 .gitignore，会把 .env 一起传上去。")
print("=" * 56)