# -*- coding: utf-8 -*-
"""
《闪闪的儿科医生4》全集一键下载（官方源 10 集）
- 直接读官方 PGC 季度源，不碰会被风控的搜索接口
- 自动选盘：U 盘剩余 >= 4GB 就下 U 盘，否则下剩余空间最大的盘
- 可选「下完压到每集多少 MB」，画质由程序自动决定
双击即跑，不用配置。需要账号有大会员权限（付费正片）。
"""
import os
import sys
import json
import time

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(BASE, "bili_toolbox"))
import server as s

SID = 238117          # 闪闪的儿科医生4 官方季度 ID
FOLDER = "闪闪的儿科医生4"


CFG = os.path.join(BASE, "bili_toolbox", "config.json")


def load_cookie():
    if not os.path.isfile(CFG):
        return ""
    try:
        c = json.load(open(CFG, encoding="utf-8"))
        return (c.get("cookie") or "").strip()
    except Exception:
        return ""


def save_cookie(ck):
    """把新 Cookie 写回配置，工具箱和本脚本共用，只需粘贴一次。"""
    try:
        c = json.load(open(CFG, encoding="utf-8")) if os.path.isfile(CFG) else {}
    except Exception:
        c = {}
    c["cookie"] = ck
    with open(CFG, "w", encoding="utf-8") as f:
        json.dump(c, f, ensure_ascii=False, indent=2)


def check_nav():
    return (s.api_get("/x/web-interface/nav", tries=1).get("data") or {})


def guide():
    print("\n" + "-" * 58)
    print(" 只做一次：复制「有大会员」那个账号的 Cookie")
    print(" 1. 浏览器打开 www.bilibili.com，登录有大会员的账号")
    print(" 2. 按 F12 → 点「网络」→ 按 F5 刷新 → 点列表里 nav 开头的请求")
    print(" 3. 右侧「标头」→ 找到 cookie: 那一行，把后面的整行复制")
    print(" 4. 粘贴到下面，回车（会自动保存，下次双击直接下载）")
    print("-" * 58)


def ask_cookie():
    """直接在黑框里收 Cookie，自动保存，不用再开工具箱设置。"""
    for _ in range(3):
        guide()
        raw = input("\n把 Cookie 整行粘贴到这里，回车: ").strip()
        raw = raw.replace("\ufeff", "").strip()
        if raw.lower().startswith("cookie:"):
            raw = raw[7:].strip()
        if "SESSDATA=" not in raw:
            print("[不对] 这段里没有 SESSDATA，请复制完整的 cookie 整行。")
            continue
        save_cookie(raw)
        s._user_cookie["v"] = raw
        nav = check_nav()
        if not nav.get("isLogin"):
            print("[登录失效] 这段 Cookie 过期了，请重新复制。")
            continue
        print("已保存账号：%s | 大会员：%s" % (
            nav.get("uname") or "未知",
            "已开通" if (nav.get("vipStatus") or 0) > 0 else "未开通 / 已过期"))
        return nav
    return {}


def main():
    print("=" * 58)
    print("《闪闪的儿科医生4》全集下载 · 官方源直达")
    print("=" * 58)

    ck = load_cookie()
    s._user_cookie["v"] = ck if "SESSDATA=" in ck else ""
    nav = check_nav() if s._user_cookie["v"] else {}
    if not nav.get("isLogin") or not (nav.get("vipStatus") or 0) > 0:
        old = nav.get("uname") or ""
        if old:
            print("当前保存的账号：%s（未开通大会员，看不了付费正片）" % old)
        nav = ask_cookie()
        if not nav.get("isLogin"):
            print("\n[退出] 没拿到有效登录态。")
            return 2
        if not (nav.get("vipStatus") or 0) > 0:
            print("\n[提示] 这个账号也没开通大会员，付费正片仍会下载失败。")
    else:
        print("账号：%s | 大会员：已开通" % (nav.get("uname") or "未知"))

    src = s.pgc_source(SID)
    if not src.get("ok"):
        print("\n[失败] 官方源取不到分集：%s" % src.get("error"))
        return 1
    eps = src["episodes"]
    print("官方源：《%s》共 %d 集" % (src["title"], len(eps)))
    for e in eps:
        print("  第 %2d 集  %s  %s" % (e["page"], e["bvid"], e["part"]))

    # 先验第一集权限，别等排队到一半才发现没会员
    v, a, err = s.pick_streams(eps[0]["bvid"], eps[0]["cid"], 80)
    if err or not v:
        print("\n" + "!" * 58)
        print("[权限不足] 第 1 集是官方大会员正片，当前账号拿不到播放地址。")
        print("原因：%s" % (err or "无播放流"))
        print("\n请重新运行本脚本，粘贴「已开通大会员」账号的 Cookie。")
        print("!" * 58)
        return 3

    dest = s.pick_dest("auto")
    print("\n目标位置：%s\\%s" % (dest, FOLDER))
    for d in s.disk_info():
        print("  磁盘 %s %s：剩余 %.1f GB / %.1f GB" % (
            d["drive"], "U盘/移动盘" if d["removable"] else "本地盘",
            d["free_gb"], d["total_gb"]))

    raw = input("\n下完每集压缩到多少 MB？（直接回车=不压缩，例如填 300）: ").strip()
    try:
        comp_mb = float(raw) if raw else 0
    except ValueError:
        comp_mb = 0
    if comp_mb and not (1 <= comp_mb <= 50000):
        comp_mb = 0
    print("压缩设置：%s" % ("每集压到 %.0f MB，画质自动决定" % comp_mb if comp_mb else "不压缩，保留原始画质"))

    items = [{
        "bvid": e["bvid"], "cid": e["cid"], "title": src["title"],
        "part": e["part"], "page": e["page"], "kind": "p",
        "cover": e["cover"] or "",
    } for e in eps]
    r = s.create_batch({"qn": 80, "comp_mb": comp_mb, "dest": dest},
                       items, FOLDER, eps[0]["bvid"])
    if not r.get("ok"):
        print("\n[失败] 提交下载队列失败：%s" % r.get("error"))
        return 1
    ids = r["ids"]
    print("\n已排队 %d 集，开始下载（一集一集串行，吃满带宽）…" % len(ids))

    last = ""
    while True:
        ts = [s.TASKS.get(i) for i in ids]
        ts = [t for t in ts if t]
        done = sum(1 for t in ts if t["status"] in ("done", "error"))
        running = next((t for t in ts if t["status"] == "running"), None)
        if running:
            line = "  [%d/%d] %s | %s | %.1f%%" % (
                done + 1, len(ids), running.get("part") or running.get("title", "")[:26],
                running.get("stage") or "", running.get("progress") or 0)
            if line != last:
                print(line, flush=True)
                last = line
        if done >= len(ids):
            break
        time.sleep(1.0)

    ok = sum(1 for t in ts if t["status"] == "done")
    print("\n" + "=" * 58)
    print("完成：%d / %d 集 | 位置：%s\\%s" % (ok, len(ids), dest, FOLDER))
    for t in ts:
        cp = t.get("comp")
        extra = (" · 压缩 -%s%% → %.1f MB" % (cp["ratio"], cp["after"] / 1048576)) if cp and not cp.get("skipped") else ""
        print("  %s  %s  %s%s" % (
            "OK " if t["status"] == "done" else "ERR",
            t.get("part") or "",
            os.path.basename(t.get("out") or "") if t.get("out") else (t.get("error") or ""),
            extra))
    print("=" * 58)
    return 0 if ok == len(ids) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n已手动停止。")
