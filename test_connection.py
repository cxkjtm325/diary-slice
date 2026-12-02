# -*- coding: utf-8 -*-
"""
连接自检：不用打开日记切片，直接测 .env 里的接口地址 / Key / 模型名 对不对。

用法：双击「测试连接.bat」，或者命令行 python test_connection.py
"""
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

# Windows 的旧控制台默认是 GBK，遇到某些符号会直接报错，这里统一切成 UTF-8
for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

BASE_DIR = Path(__file__).resolve().parent


def load_env():
    values = {}
    path = BASE_DIR / ".env"
    if not path.exists():
        return values
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def request(url, key, payload=None):
    headers = {"Authorization": "Bearer " + key}
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            return resp.status, resp.read().decode("utf-8", "ignore")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "ignore")
    except Exception as exc:
        return None, "%s: %s" % (type(exc).__name__, exc)


def main():
    env = load_env()
    key = env.get("DEEPSEEK_API_KEY", "").strip()
    base = env.get("DEEPSEEK_BASE", "https://api.deepseek.com").rstrip("/")
    model = env.get("DEEPSEEK_MODEL", "deepseek-chat").strip()

    print("=" * 58)
    print("  日记切片 · 连接自检")
    print("=" * 58)
    print("接口地址 :", base)
    print("模型名   :", model)
    print("Key      :", ("%s…%s（%d 位）" % (key[:5], key[-4:], len(key))) if key else "（空的，还没填）")
    print("-" * 58)

    if not key:
        print("× 还没填 Key。打开 .env，在 DEEPSEEK_API_KEY= 后面贴上。")
        return

    if any(c for c in key if not (c.isalnum() or c in "-_")):
        print("× Key 里有不该出现的字符（可能是复制时带进来的），重新复制一次。")
        return

    if not base.startswith("http"):
        print("× 接口地址看起来不对，应该是 http 开头。")
        return

    print("[1/2] 试着列出模型 …")
    status, body = request(base + "/models", key)
    if status == 200:
        try:
            ids = [m.get("id") for m in json.loads(body).get("data", [])]
            print("      OK，这个 Key 能用。可用模型：")
            for i in ids[:20]:
                print("        -", i)
            if model not in ids and ids:
                print("      ! 你配置的模型名「%s」不在上面这个列表里" % model)
        except Exception:
            print("      OK（返回内容不是标准格式，但状态是 200）")
    elif status == 401:
        print("      × 401：这个 Key 不被该平台承认。")
        print("        · 核对平台：你是在 platform.moonshot.cn（Kimi）拿的吗？")
        print("        · 核对地址：DeepSeek 是 https://api.deepseek.com")
        print("        · 如果你用的是「中转站」或别的平台，地址和 Key 必须是同一家的")
        return
    elif status is None:
        print("      × 连不上：", body[:160])
        print("        · 检查网络 / 关掉代理软件再试")
        return
    else:
        print("      HTTP %s（有些平台没有 /models 接口，继续测对话）" % status)

    print("[2/2] 试着真的说一句话 …")
    payload = {"model": model, "messages": [{"role": "user", "content": "回答一个字：好"}], "max_tokens": 10}
    status, body = request(base + "/chat/completions", key, payload)

    if status == 200:
        try:
            text = json.loads(body)["choices"][0]["message"]["content"].strip()
            print("      √ 成功！模型回了一个字：%s" % text)
            print("-" * 58)
            print("结论：配置没问题，双击「启动日记切片.bat」就能用了。")
        except Exception:
            print("      ? 状态 200 但解析不了：", body[:200])
    elif status == 401:
        print("      × 401：Key 无效（和上一步一致）。")
    elif status == 404:
        print("      × 404：接口地址不对。多半是少了或多了 /v1：")
        print("        DeepSeek 用 https://api.deepseek.com")
        print("        Kimi    用 https://api.moonshot.cn/v1")
    elif status == 400:
        print("      × 400：请求被拒。多半是模型名写错了，或平台不支持这种调用方式。")
        print("        平台原话：", body[:220])
        print("        你现在的模型名是：", model)
    elif status in (402, 429):
        print("      × %s：余额不足或被限流。平台原话：%s" % (status, body[:150]))
    else:
        print("      × 失败：HTTP", status, body[:220])
    print("-" * 58)


if __name__ == "__main__":
    main()
    print("（这个窗口可以关掉了）")
