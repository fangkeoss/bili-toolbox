# -*- coding: utf-8 -*-
"""
B站工具箱 · 阶段1：视频下载 + 弹幕导出
本地服务：解析 playurl -> 多线程分片下载 -> ffmpeg 合并 -> 导出弹幕/封面/字幕

实测要点（逆向结论）：
1. /x/player/playurl 不需要 wbi 签名，普通 UA + Referer 即可
2. fnval=4048&fourk=1 返回 DASH 分离流；未登录只给 480P/360P，登录后可 1080P+
3. CDN 只认 Referer: https://www.bilibili.com/ ，UA 可省
4. 播放地址 deadline 约 119 分钟过期，所以"先解析后下载"不能隔太久
5. 弹幕 comment.bilibili.com/{cid}.xml 是明文 XML（list.so 那个 raw-deflate 是另一条路）
"""
import os
import re
import sys
import json
import math
import time
import uuid
import queue
import random
import shutil
import hashlib
import base64
import threading
import subprocess
import urllib.parse
import urllib.request
import urllib.error
import http.server
import socketserver
from concurrent.futures import ThreadPoolExecutor

BASE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(BASE, "web")
DOWN = os.path.join(BASE, "downloads")
os.makedirs(DOWN, exist_ok=True)

PORT = int(os.environ.get("BILI_TOOLBOX_PORT", "8766"))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
REFERER = "https://www.bilibili.com/"

QN_NAME = {16: "360P", 32: "480P", 64: "720P", 74: "720P60", 80: "1080P",
           112: "1080P+", 116: "1080P60", 120: "4K", 125: "HDR", 126: "杜比视界", 127: "8K"}

_user_cookie = {"v": ""}
# 用户最后一次操作时间：挂件轮询见到它就主动让路，别跟用户抢 B 站配额
_user_touch = {"t": 0.0}


def log(*a):
    print("[toolbox]", *a, flush=True)


def hdr(extra=None, cookie=True):
    h = {"User-Agent": UA, "Referer": REFERER,
         "Accept": "application/json, text/plain, */*",
         "Accept-Language": "zh-CN,zh;q=0.9"}
    if cookie and _user_cookie.get("v"):
        h["Cookie"] = _user_cookie["v"]
    if extra:
        h.update(extra)
    return h


# ───────────────────────── 通用请求 ─────────────────────────
_rate = {"t": 0.0}
_rate_lock = threading.Lock()


def throttle(gap=0.35):
    with _rate_lock:
        w = _rate["t"] + gap - time.time()
        if w > 0:
            time.sleep(w)
        _rate["t"] = time.time()


def api_get(path, tries=3, timeout=20):
    url = "https://api.bilibili.com" + path
    last = {"code": -1, "message": "请求失败"}
    for i in range(tries):
        throttle()
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=hdr()), timeout=timeout) as r:
                txt = r.read().decode("utf-8", "replace")
            if not txt.startswith("{"):
                last = {"code": -412, "message": "被B站风控拦截"}
            else:
                j = json.loads(txt)
                if j.get("code") in (-799, -412, -509) and i < tries - 1:
                    last = j
                    time.sleep(1.2 * (i + 1))
                    continue
                return j
        except Exception as e:
            last = {"code": -1, "message": str(e)}
        time.sleep(0.7 * (i + 1))
    return last


def fetch_bytes(url, referer=REFERER, timeout=30):
    r = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": referer})
    with urllib.request.urlopen(r, timeout=timeout) as f:
        return f.read()


# ───────────────────────── 解析 ─────────────────────────
def extract_bvid(text):
    """从链接/短链/BV号/av号里挖出 bvid（短链会真去跟随跳转）"""
    t = (text or "").strip()
    if not t:
        return None, None
    m = re.search(r"(BV[0-9A-Za-z]{10})", t)
    if m:
        pg = re.search(r"[?&]p=(\d+)", t)
        return m.group(1), int(pg.group(1)) if pg else 1
    m = re.search(r"av(\d+)", t, re.I)
    if m:
        return "av" + m.group(1), 1
    if "b23.tv" in t or "bili2233" in t:
        url = t if t.startswith("http") else "https://" + t
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=15) as r:
                final = r.geturl()
            m = re.search(r"(BV[0-9A-Za-z]{10})", final)
            if m:
                pg = re.search(r"[?&]p=(\d+)", final)
                return m.group(1), int(pg.group(1)) if pg else 1
        except Exception as e:
            log("短链解析失败", e)
    return None, None


def api_parse(raw):
    bv, page = extract_bvid(raw)
    if not bv:
        return {"ok": False, "error": "没识别出 BV 号。贴 BV1xxxxxxxxx 或视频链接都行"}
    key = "bvid=%s" % bv if bv.startswith("BV") else "aid=%s" % bv[2:]
    j = api_get("/x/web-interface/view?" + key)
    if j.get("code") != 0:
        return {"ok": False, "error": "拿不到视频信息：%s" % (j.get("message") or j.get("code"))}
    d = j["data"]
    pages = d.get("pages") or []
    if page < 1 or page > max(1, len(pages)):
        page = 1
    cid = d.get("cid")
    if pages:
        for p in pages:
            if p.get("page") == page:
                cid = p.get("cid")
                break
    # 合集（ugc_season）：一个合集里是多个独立视频，各自有 bvid，不是同一视频的分P
    sea = d.get("ugc_season") or {}
    season = None
    eps = []
    for sec in (sea.get("sections") or []):
        for ep in (sec.get("episodes") or []):
            arc = ep.get("arc") or {}
            epg = ep.get("page") or {}
            if not ep.get("bvid"):
                continue
            eps.append({
                "bvid": ep.get("bvid"), "aid": ep.get("aid") or arc.get("aid"),
                "cid": ep.get("cid") or epg.get("cid"),
                "title": arc.get("title") or ep.get("title") or "",
                "part": epg.get("part") or "",
                "page": epg.get("page") or 1,
                "duration": arc.get("duration") or ep.get("duration") or 0,
                "cover": (arc.get("pic") or "").replace("http://", "https://"),
                "section": sec.get("title") or "",
            })
    if len(eps) > 1:
        season = {"id": sea.get("id"), "title": sea.get("title") or d.get("title"),
                  "count": len(eps), "items": eps}

    plist = [{"page": p.get("page"), "part": p.get("part") or "",
              "cid": p.get("cid"), "duration": p.get("duration") or 0} for p in pages]

    return {
        "ok": True,
        "bvid": d.get("bvid"),
        "aid": d.get("aid"),
        "title": d.get("title"),
        "desc": (d.get("desc") or "")[:500],
        "cover": (d.get("pic") or "").replace("http://", "https://"),
        "duration": d.get("duration"),
        "pubdate": d.get("pubdate"),
        "cid": cid,
        "page": page,
        "pages": plist,
        "season": season,
        "part": next((p["part"] for p in plist if p["page"] == page), ""),
        "owner": {"mid": (d.get("owner") or {}).get("mid"), "name": (d.get("owner") or {}).get("name"),
                  "face": (d.get("owner") or {}).get("face")},
        "stat": {k: (d.get("stat") or {}).get(k) for k in ("view", "danmaku", "reply", "favorite", "coin", "like", "share")},
        "is_login": bool(_user_cookie.get("v")),
    }


def _playurl_json(bvid, cid, qn, fnval=4048, fourk=1, wbi=False):
    """playurl 的两种形态：普通 / wbi 签名。充电专属、VIP、老视频可能只给其中一种。"""
    params = {"bvid": bvid, "cid": cid, "fnval": fnval, "fourk": fourk, "qn": qn}
    if wbi:
        try:
            qs, _ = wbi_sign(params)
            return rv_json("https://api.bilibili.com/x/player/wbi/playurl?" + qs,
                           referer="https://www.bilibili.com/")
        except Exception as e:
            return {"code": -1, "message": str(e)}
    return api_get("/x/player/playurl?" + urllib.parse.urlencode(params))


def _playurl_err(j):
    """把 B 站的错误码翻成人话，别再让用户对着 -404 发懵"""
    code, msg = j.get("code"), (j.get("message") or "")
    if code in (-404, -403, 600, 601, 602, -400) or any(
            k in msg for k in ("充电", "大会员", "会员", "付费", "权限", "购买")):
        return ("这个视频是充电专属 / 大会员内容，当前账号没拿到播放权限。"
                "点右上角「设置」贴上有权限的 B 站账号 Cookie 再试（%s）" % (msg or code))
    if code in (-412, -509, -799):
        return "B 站暂时限流了，歇 30 秒再下（%s）" % (msg or code)
    return "拿不到播放地址：%s" % (msg or code)


def api_qualities(bvid, cid):
    """真正能下的清晰度（不是它声称支持的）"""
    j = _playurl_json(bvid, cid, 127)
    if j.get("code") != 0:
        j = _playurl_json(bvid, cid, 127, wbi=True)
    if j.get("code") != 0:
        return {"ok": False, "error": _playurl_err(j)}
    d = j.get("data") or {}
    dash = d.get("dash") or {}
    vs = dash.get("video") or []
    ids = sorted({int(v.get("id") or 0) for v in vs}, reverse=True)
    h = 0
    for v in vs:
        h = max(h, int(v.get("height") or 0))
    if not ids:
        # 只给 durl 单文件 mp4 的视频（充电专属/老视频），清晰度从 accept_quality 读
        ids = sorted({int(x) for x in (d.get("accept_quality") or [])}, reverse=True)
        if not ids and (d.get("durl") or []):
            ids = [int(d.get("quality") or 80)]
    return {"ok": True,
            "qualities": [{"qn": i, "name": QN_NAME.get(i, str(i))} for i in ids],
            "max_height": h,
            "claimed": [{"qn": a, "name": b} for a, b in
                        zip(d.get("accept_quality") or [], d.get("accept_description") or [])],
            "durl": bool(d.get("durl")),
            "login": bool(_user_cookie.get("v"))}


def pick_streams(bvid, cid, qn):
    """挑一路视频 + 一路音频。优先 avc1，其次 hev1，最后 av01。
    充电专属/会员/老视频可能不给 DASH 只给 durl 单文件 mp4，这里一并兜住。"""
    last = {"code": -1, "message": "没有可用的播放地址"}
    for fnval, fourk, use_wbi in ((4048, 1, False), (4048, 1, True), (0, 0, False)):
        j = _playurl_json(bvid, cid, qn, fnval=fnval, fourk=fourk, wbi=use_wbi)
        if j.get("code") != 0:
            last = j
            continue
        d = j.get("data") or {}
        dash = d.get("dash") or {}
        vs = dash.get("video") or []
        aus = dash.get("audio") or []
        if vs:
            break
        # dash 为空但 durl 有：单文件 mp4（含音视频），直接下就行
        du = d.get("durl") or []
        if du:
            best = max(du, key=lambda x: int(x.get("size") or 0))
            return {"durl": True,
                    "url": best.get("url"),
                    "backup": best.get("backup_url") or [],
                    "qn": d.get("quality") or qn, "size": best.get("size")}, None, None
        last = {"code": -404, "message": "播放接口没返回视频流"}
    else:
        return None, None, _playurl_err(last)

    def score(v):
        codec = (v.get("codecs") or "")
        pref = 3 if codec.startswith("avc1") else (2 if codec.startswith("hev1") or codec.startswith("hvc1") else 1)
        return (int(v.get("id") or 0), pref, int(v.get("bandwidth") or 0))

    cand = [v for v in vs if int(v.get("id") or 0) == int(qn)] or \
           [v for v in vs if int(v.get("id") or 0) <= int(qn)]
    if not cand:
        cand = vs
    v = max(cand, key=score)
    a = max(aus, key=lambda x: int(x.get("bandwidth") or 0)) if aus else None
    if not a:
        # 有些视频真的没有音轨（纯音乐/无声演示），不算错误，下载后直接转封装
        return {"url": v.get("baseUrl") or (v.get("base_url")),
                "backup": v.get("backupUrl") or v.get("backup_url") or [],
                "qn": v.get("id"),
                "codec": v.get("codecs"), "w": v.get("width"), "h": v.get("height")}, None, None
    return {"url": v.get("baseUrl") or (v.get("base_url")),
            "backup": v.get("backupUrl") or v.get("backup_url") or [],
            "qn": v.get("id"),
            "codec": v.get("codecs"), "w": v.get("width"), "h": v.get("height")}, \
           {"url": a.get("baseUrl") or (a.get("base_url")),
            "backup": a.get("backupUrl") or a.get("backup_url") or [],
            "id": a.get("id"), "codec": a.get("codecs")}, None


# ───────────────────────── 下载 ─────────────────────────
def ffmpeg_exe():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg") or "ffmpeg"


def _probe_len(url):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": REFERER, "Range": "bytes=0-1"})
        with urllib.request.urlopen(req, timeout=12) as r:
            cr = r.headers.get("Content-Range")
            if cr and "/" in cr:
                return int(cr.split("/")[-1]), True
            cl = r.headers.get("Content-Length")
            return (int(cl) if cl else 0), False
    except Exception:
        return 0, False


def _probe_any(urls):
    """挨个镜像探大小，第一个能探到的就用它（探测本身就顺带验证了这个镜像活着）"""
    for u in urls:
        total, ranged = _probe_len(u)
        if total > 0:
            return total, ranged, u
    return 0, False, (urls[0] if urls else "")


def _pick_mirrors(stream):
    """baseUrl + backupUrl 就是同一份文件在多个 CDN 上的地址，全拿出来轮着用"""
    if isinstance(stream, str):
        return [stream]
    if not isinstance(stream, dict):
        return []
    urls = []
    for u in [stream.get("url")] + list(stream.get("backup") or []):
        if u and u not in urls:
            urls.append(u)
    return urls


def _rank_mirrors(urls, probe_bytes=262144, timeout=4.0):
    """镜像实测：每个 CDN 拉 256KB 看谁快。实测同一视频三个镜像能差一倍（16 vs 27MB/s），
    不测速直接轮询等于一半时间在慢节点上。"""
    if len(urls) <= 1:
        return list(urls)
    spd = {}

    def probe(u):
        t0 = time.time()
        got = 0
        try:
            req = urllib.request.Request(u, headers={
                "User-Agent": UA, "Referer": REFERER,
                "Range": "bytes=0-%d" % (probe_bytes - 1)})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                while got < probe_bytes:
                    b = r.read(65536)
                    if not b:
                        break
                    got += len(b)
        except Exception:
            pass
        dt = max(0.05, time.time() - t0)
        spd[u] = got / dt if got else 0.0

    ts = [threading.Thread(target=probe, args=(u,), daemon=True) for u in urls]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout + 1.0)
    return sorted(urls, key=lambda u: -spd.get(u, 0.0))


def _speed(task, cur):
    """按任务各自算速度，不能用全局变量（多任务会串）"""
    now = time.time()
    p = task.get("_sp")
    if not p:
        task["_sp"] = [now, cur]
        return 0
    dt = now - p[0]
    if dt < 0.6:
        return task.get("speed", 0)
    s = max(0, (cur - p[1]) / dt)
    task["_sp"] = [now, cur]
    return s


# ── 超级带宽下载 ──
# 思路不是「开 N 个线程各切一大块」，而是「把小片丢进共享队列，谁空闲谁取」：
# 1) 一条连接慢/卡，只影响它手上那一片，其它线程照常把剩下的抢完
# 2) 分片失败不用从头来：把剩下的字节重新排队，并自动换一个 CDN 镜像
# 3) B站 playurl 给的 baseUrl + backupUrl 是同一份文件的多个镜像，天然可以混着下
DL_CHUNK_MIN = 1 << 20          # 最小分片 1MB，太小了握手开销大于收益
DL_CHUNK_MAX = 8 << 20          # 最大分片 8MB，重试代价可控
DL_MAX_CONNS = int(os.environ.get("BILI_DL_CONNS", "32"))


def download_parallel(urls, path, conns, task, key, stage_txt, stop_evt, wedge=(0, 100)):
    """自适应带宽下载。
    不是无脑堆线程（实测单连接就能跑 27MB/s，开 32 线程反而掉到 20），
    而是：先用 4 路探底，每秒测一次速度，还在涨就加 6 路，连续 3 次不涨就封顶。
    分片走共享队列，慢片/死镜像只影响自己，不会拖死整条。
    """
    if isinstance(urls, str):
        urls = [urls]
    urls = [u for u in urls if u]
    if not urls:
        raise RuntimeError("没有可用的下载地址（播放地址可能过期了，重新解析一次）")

    total, ranged, first = _probe_any(urls)
    if total <= 0 or not ranged:
        return download_single(first, path, task, key, stage_txt, stop_evt, wedge)
    if total < 3 << 20:                     # 小文件多线程反而慢
        return download_single(first, path, task, key, stage_txt, stop_evt, wedge)

    # 大文件先给镜像测速，快的排前面；worker 按顺序分到不同镜像
    if len(urls) > 1 and total > 20 << 20:
        task["stage"] = "%s · 测速选线" % stage_txt
        urls = _rank_mirrors(urls)

    chunk = max(DL_CHUNK_MIN, min(DL_CHUNK_MAX, total // 48))
    starts = list(range(0, total, chunk))
    jobs = queue.Queue()
    for s in starts:
        jobs.put((s, min(total - 1, s + chunk - 1), 0))

    forced = os.environ.get("BILI_DL_CONNS")          # 手动指定就按手动来
    max_n = max(1, min(int(forced or conns or DL_MAX_CONNS), DL_MAX_CONNS, len(starts)))
    # 先单路跑：自家带宽够的时候单连接就是最快的；只有跑不满才继续加
    start_n = int(forced) if forced else 1
    FAST_ENOUGH = 10 * 1024 * 1024                    # 10MB/s 以上算吃满，别再加线程抢

    task["stage"] = "%s · 超级带宽%d路" % (stage_txt, start_n)
    task["speed"] = 0
    task["mirrors"] = len(urls)
    task["conns"] = start_n

    f = open(path, "wb")
    f.truncate(total)
    flock = threading.Lock()
    lk = threading.Lock()
    fails = {}
    dead = set()
    errs = []
    done = [0]
    busy = [0]
    wid = [0]

    def pick(w, tries):
        live = [u for u in urls if u not in dead]
        if not live:
            dead.clear()                    # 全拉黑了多半是瞬时故障，重新开闸
            live = urls
        return live[(w + tries) % len(live)]

    def worker(my_id):
        while not stop_evt.is_set():
            try:
                s, e, tries = jobs.get_nowait()
            except queue.Empty:
                return
            busy[0] += 1
            try:
                if tries > 8:
                    errs.append("分片 %d-%d 重试 8 次仍失败" % (s, e))
                    continue
                pos = s
                url = pick(my_id, tries)
                try:
                    req = urllib.request.Request(url, headers={
                        "User-Agent": UA, "Referer": REFERER,
                        "Range": "bytes=%d-%d" % (pos, e)})
                    with urllib.request.urlopen(req, timeout=20) as r:
                        while pos <= e and not stop_evt.is_set():
                            buf = r.read(min(512 * 1024, e - pos + 1))
                            if not buf:
                                break
                            with flock:
                                f.seek(pos)
                                f.write(buf)
                            pos += len(buf)
                            with lk:
                                done[0] += len(buf)
                                task["got"] = done[0]
                                task["total"] = total
                                task["progress"] = wedge[0] + (wedge[1] - wedge[0]) * done[0] / float(total)
                                task["speed"] = _speed(task, done[0])
                except Exception as ex:
                    errs.append(str(ex))
                    fails[url] = fails.get(url, 0) + 1
                    if fails[url] >= 3:
                        dead.add(url)       # 这个镜像连续 3 次不行，先晾着
                if pos <= e and not stop_evt.is_set():
                    jobs.put((pos, e, tries + 1))   # 只把没下完的那截重新排队
                    time.sleep(0.12)
            finally:
                busy[0] -= 1

    def spawn(k):
        ts = []
        for _ in range(k):
            wid[0] += 1
            th = threading.Thread(target=worker, args=(wid[0],), daemon=True)
            th.start()
            ts.append(th)
        return ts

    active = spawn(start_n)
    best, flat = 0.0, 0
    last_got, last_t = 0, time.time()

    try:
        while True:
            time.sleep(0.9)
            alive = [t for t in active if t.is_alive()]
            if not alive:
                break
            now, nt = done[0], time.time()
            dt = max(0.2, nt - last_t)
            inst = (now - last_got) / dt
            last_got, last_t = now, nt
            if inst > best * 1.06:
                best, flat = inst, 0
            else:
                flat += 1
            if (inst < FAST_ENOUGH and flat <= 2 and len(alive) < max_n
                    and not jobs.empty() and not stop_evt.is_set()):
                grow = min(6, max_n - len(alive))
                active += spawn(grow)
                with lk:
                    k = len([t for t in active if t.is_alive()])
                    task["conns"] = k
                    task["stage"] = "%s · 超级带宽%d路" % (stage_txt, k)
                # 速度没涨上去就说明链路到顶了，不再加
            elif flat and best > 0:
                with lk:
                    task["conns"] = len(alive)
        # 收尾：还有没被领走的分片（通常是重排队时其它线程刚好退出）
        for _ in range(3):
            if jobs.empty() or stop_evt.is_set():
                break
            ts = spawn(min(8, jobs.qsize()))
            for t in ts:
                t.join(timeout=60)
    finally:
        try:
            f.flush()
            f.close()
        except Exception:
            pass

    if stop_evt.is_set():
        raise RuntimeError("已取消")
    if done[0] < total * 0.999:
        raise RuntimeError("只下到 %d/%d 字节（%.1f%%）：%s" % (
            done[0], total, done[0] * 100.0 / total, errs[-1] if errs else "连接被中断"))
    task["got"] = total
    task["progress"] = wedge[1]
    return path


def download_single(url, path, task, key, stage_txt, stop_evt, wedge=(0, 100)):
    total, _ = _probe_len(url)
    got = 0
    for attempt in range(4):
        if stop_evt.is_set():
            return path
        try:
            h = {"User-Agent": UA, "Referer": REFERER}
            if got:
                h["Range"] = "bytes=%d-" % got
            req = urllib.request.Request(url, headers=h)
            with urllib.request.urlopen(req, timeout=30) as r:
                with open(path, "ab" if got else "wb") as f:
                    while True:
                        if stop_evt.is_set():
                            return path
                        chunk = r.read(256 * 1024)
                        if not chunk:
                            break
                        f.write(chunk)
                        got += len(chunk)
                        task["got"] = got
                        task["total"] = total
                        if total:
                            task["progress"] = wedge[0] + (wedge[1] - wedge[0]) * got / total
                        task["speed"] = _speed(task, got)
            return path
        except Exception as e:
            task.setdefault("_warn", []).append(str(e))
            time.sleep(0.8 * (attempt + 1))
    raise RuntimeError("下载失败，重试 4 次都没成功")


def merge_av(vpath, apath, out, title):
    ff = ffmpeg_exe()
    cmd = [ff, "-y", "-loglevel", "error", "-i", vpath, "-i", apath,
           "-c", "copy", "-movflags", "+faststart"]
    if title:
        cmd += ["-metadata", "title=" + title]
    cmd.append(out)
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    if p.returncode != 0:
        # 有些流 copy 不了，退一步重编码音频（视频仍 copy，速度还行）
        cmd2 = [ff, "-y", "-loglevel", "error", "-i", vpath, "-i", apath,
                "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart"]
        if title:
            cmd2 += ["-metadata", "title=" + title]
        cmd2.append(out)
        p2 = subprocess.run(cmd2, capture_output=True, text=True, timeout=3600)
        if p2.returncode != 0:
            raise RuntimeError("ffmpeg 合并失败：%s" % (p2.stderr or p.stderr)[-300:])


def remux_single(vpath, out, title=""):
    """没有音轨的视频：只转封装成 mp4，不重编码，几秒钟就完"""
    ff = ffmpeg_exe()
    cmd = [ff, "-y", "-loglevel", "error", "-i", vpath,
           "-c", "copy", "-movflags", "+faststart"]
    if title:
        cmd += ["-metadata", "title=" + title]
    cmd.append(out)
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if p.returncode != 0:
        cmd2 = [ff, "-y", "-loglevel", "error", "-i", vpath,
                "-c:v", "copy", "-movflags", "+faststart", out]
        p2 = subprocess.run(cmd2, capture_output=True, text=True, timeout=1800)
        if p2.returncode != 0:
            raise RuntimeError("ffmpeg 转封装失败：%s" % (p2.stderr or p.stderr)[-300:])


# ───────────────────────── 弹幕 / 封面 / 字幕 ─────────────────────────
def fetch_danmaku_xml(cid):
    for host in ("https://comment.bilibili.com/%s.xml" % cid,
                 "https://api.bilibili.com/x/v1/dm/list.so?oid=%s" % cid):
        try:
            b = fetch_bytes(host)
            if b[:5] == b"<?xml" or b"<d p=" in b[:2000]:
                return b.decode("utf-8", "replace")
            # list.so 是 raw-deflate
            import zlib
            t = zlib.decompress(b, -15).decode("utf-8", "replace")
            if "<d p=" in t:
                return t
        except Exception as e:
            log("弹幕源失败", host[:40], e)
    return None


def xml_to_ass(xml, w=1920, h=1080, fs=52):
    """把 B站弹幕 XML 转成 ASS 字幕（滚动/顶部/底部三种）"""
    items = re.findall(r'<d p="([^"]*)"[^>]*>(.*?)</d>', xml, re.S)
    rows = []
    for p, txt in items:
        f = p.split(",")
        if len(f) < 4:
            continue
        try:
            t = float(f[0]); mode = int(f[1]); color = int(f[3])
        except Exception:
            continue
        txt = (txt.replace("&lt;", "<").replace("&gt;", ">")
                  .replace("&amp;", "&").replace("&quot;", '"')
                  .replace("{", "(").replace("}", ")").replace("\n", " "))
        if not txt.strip():
            continue
        rows.append((t, mode, color, txt))
    rows.sort(key=lambda x: x[0])
    lane_h = int(fs * 1.25)
    lanes = max(1, (h - 80) // lane_h)
    scroll_free = [0.0] * lanes
    top_free = [0.0] * lanes
    bot_free = [0.0] * lanes

    def pick(free, t):
        for i in range(len(free)):
            if free[i] <= t:
                return i
        return int(min(range(len(free)), key=lambda i: free[i]))

    def ass_time(s):
        s = max(0.0, s)
        hh = int(s // 3600); mm = int(s % 3600 // 60); ss = s % 60
        return "%d:%02d:%05.2f" % (hh, mm, ss)

    out = ["[Script Info]", "ScriptType: v4.00+", "PlayResX: %d" % w, "PlayResY: %d" % h,
           "WrapStyle: 2", "ScaledBorderAndShadow: yes", "", "[V4+ Styles]",
           "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
           "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
           "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
           "Style: DM,Microsoft YaHei,%d,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,"
           "0,0,0,0,100,100,0,0,1,2,1,7,0,0,0,1" % fs, "", "[Events]",
           "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    for t, mode, color, txt in rows:
        bgr = "&H%02X%02X%02X&" % (color & 255, (color >> 8) & 255, (color >> 16) & 255)
        dur = max(3.0, min(8.0, 4.0 + len(txt) * 0.14))
        if mode in (4,):
            i = pick(bot_free, t)
            bot_free[i] = t + dur
            y = h - 60 - i * lane_h
            body = "{\\c%s\\an2\\pos(%d,%d)}%s" % (bgr, w // 2, y, txt)
        elif mode in (5,):
            i = pick(top_free, t)
            top_free[i] = t + dur
            y = 40 + i * lane_h
            body = "{\\c%s\\an8\\pos(%d,%d)}%s" % (bgr, w // 2, y, txt)
        else:
            i = pick(scroll_free, t)
            scroll_free[i] = t + dur
            y = 40 + i * lane_h
            body = "{\\c%s\\an7\\move(%d,%d,%d,%d)}%s" % (bgr, w + 60, y, -600, y, txt)
        out.append("Dialogue: 0,%s,%s,DM,,0,0,0,,%s" % (ass_time(t), ass_time(t + dur), body))
    return "\n".join(out)


def fetch_subtitle(bvid, cid):
    j = api_get("/x/player/v2?bvid=%s&cid=%s" % (bvid, cid))
    if j.get("code") != 0:
        return []
    subs = (((j.get("data") or {}).get("subtitle") or {}).get("subtitles")) or []
    res = []
    for s in subs:
        u = s.get("subtitle_url") or ""
        if u.startswith("//"):
            u = "https:" + u
        if not u:
            continue
        try:
            d = json.loads(fetch_bytes(u).decode("utf-8", "replace"))
            body = d.get("body") or []
            lines = []
            for i, b in enumerate(body):
                lines.append("%d\r\n%s --> %s\r\n%s\r\n" % (
                    i + 1, _srt_t(b.get("from", 0)), _srt_t(b.get("to", 0)), b.get("content", "")))
            res.append({"lan": s.get("lan"), "name": s.get("lan_doc"), "srt": "\r\n".join(lines)})
        except Exception as e:
            log("字幕失败", e)
    return res


def _srt_t(x):
    x = float(x)
    return "%02d:%02d:%02d,%03d" % (int(x // 3600), int(x % 3600 // 60), int(x % 60), int(round((x % 1) * 1000)) % 1000)


# ───────────────────── 弹幕全量抓取（protobuf 分段）─────────────────────
# 普通 XML 接口只给 1000 多条，做热度曲线必须走 seg.so：每段 6 分钟，
# 返回 protobuf（字段 1=DanmakuElem 列表，elem 内 2=progress(ms)、7=内容）
def _rv(b, i):
    shift = 0
    val = 0
    while True:
        c = b[i]
        i += 1
        val |= (c & 0x7f) << shift
        if not c & 0x80:
            break
        shift += 7
    return val, i


def _pb_elem(d):
    i = 0
    e = {}
    while i < len(d):
        k, i = _rv(d, i)
        f = k >> 3
        wt = k & 7
        if wt == 0:
            v, i = _rv(d, i)
            if f in (2, 3, 5):
                e[f] = v
        elif wt == 2:
            ln, i = _rv(d, i)
            data = d[i:i + ln]
            i += ln
            if f == 7:
                e[7] = data.decode("utf-8", "replace")
        elif wt == 5:
            i += 4
        elif wt == 1:
            i += 8
        else:
            break
    return e


def _pb_all(b):
    i = 0
    out = []
    while i < len(b):
        k, i = _rv(b, i)
        f = k >> 3
        wt = k & 7
        if wt == 0:
            _, i = _rv(b, i)
        elif wt == 2:
            ln, i = _rv(b, i)
            data = b[i:i + ln]
            i += ln
            if f == 1:
                out.append(_pb_elem(data))
        elif wt == 5:
            i += 4
        elif wt == 1:
            i += 8
        else:
            break
    return out


def fetch_all_danmaku(cid, aid, duration, max_seg=30):
    """抓全量弹幕。6 分钟一段，超过 3 小时的视频只抓前 30 段"""
    segs = int(min(max_seg, max(1, (int(duration or 0) + 359) // 360)))
    out = []
    for i in range(1, segs + 1):
        u = ("https://api.bilibili.com/x/v2/dm/web/seg.so?type=1&oid=%s&pid=%s&segment_index=%d"
             % (cid, aid, i))
        try:
            throttle(0.28)
            req = urllib.request.Request(u, headers={"User-Agent": UA, "Referer": REFERER})
            with urllib.request.urlopen(req, timeout=25) as r:
                b = r.read()
            if not b or b[:1] == b"{" or b[:1] == b"<":
                break
            out.extend(_pb_all(b))
        except Exception as e:
            log("弹幕分段失败 seg%d" % i, e)
            break
    return out, segs


def _median(a):
    if not a:
        return 0
    s = sorted(a)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


CUE_WORDS = ["高能", "前方高能", "名场面", "泪目", "破防", "笑死", "哈哈哈", "爷青回",
             "空降", "好家伙", "牛", "绝了", "神作", "封面", "开头", "结尾", "广告", "退钱"]


def analyze_danmaku(bvid, cid, aid, duration, title):
    items, segs = fetch_all_danmaku(cid, aid, duration)
    if not items:
        return {"ok": False, "error": "这个视频没有弹幕，或者弹幕接口没给数据"}
    ts = []
    texts = []
    for e in items:
        p = e.get(2)
        t = e.get(7)
        if p is None or not t:
            continue
        ts.append(p / 1000.0)
        texts.append(t.strip())
    if not ts:
        return {"ok": False, "error": "弹幕解析出来是空的"}

    dur = int(duration or max(ts) + 10)
    # 桶大小：让曲线大约 150~220 个点
    bs = max(5, min(30, int(round(dur / 180.0 / 5.0)) * 5)) or 10
    n = max(1, int(dur // bs) + 1)
    counts = [0] * n
    for t in ts:
        k = int(t // bs)
        if 0 <= k < n:
            counts[k] += 1
    # 3 点滑动平均，去掉抖动
    sm = []
    for i in range(n):
        a = counts[max(0, i - 1):min(n, i + 2)]
        sm.append(sum(a) / len(a))
    med = _median(sm) or 1

    # 峰值：局部极大 + 高于中位 1.45 倍，相邻合并
    cand = []
    for i in range(1, n - 1):
        if sm[i] >= med * 1.45 and sm[i] >= sm[i - 1] and sm[i] >= sm[i + 1]:
            cand.append(i)
    cand.sort(key=lambda i: -sm[i])
    peak_idx = []
    for i in cand:
        if any(abs(i - j) * bs < 20 for j in peak_idx):
            continue
        peak_idx.append(i)
        if len(peak_idx) >= 5:
            break
    strict = len(peak_idx) >= 2
    if not strict:
        # 曲线太平（比如整首歌都很均匀）→ 退一步取"相对高点"，别让用户面对空白
        peak_idx = []
        for i in sorted(range(n), key=lambda x: -sm[x]):
            if sm[i] <= 0:
                break
            if any(abs(i - j) * bs < 20 for j in peak_idx):
                continue
            peak_idx.append(i)
            if len(peak_idx) >= 3:
                break
    peaks = [{"t": i * bs, "n": int(round(sm[i])), "mult": round(sm[i] / med, 2),
              "relative": not strict} for i in peak_idx]
    peaks.sort(key=lambda x: x["t"])
    # 峰值附近的代表性弹幕（挑重复最多的短句）
    for pk in peaks:
        lo, hi = pk["t"] - bs * 2, pk["t"] + bs * 3
        bucket = [texts[k] for k, t in enumerate(ts) if lo <= t <= hi and 2 <= len(texts[k]) <= 14]
        c = {}
        for s in bucket:
            c[s] = c.get(s, 0) + 1
        pk["samples"] = [w for w, _ in sorted(c.items(), key=lambda x: -x[1])[:3]] or bucket[:3]

    # 冷区：低于中位 35%，连续 >= 40 秒
    cold = []
    i = 0
    while i < n:
        if sm[i] <= med * 0.35:
            j = i
            while j + 1 < n and sm[j + 1] <= med * 0.35:
                j += 1
            if (j - i + 1) * bs >= 40:
                cold.append({"start": i * bs, "end": min(dur, (j + 1) * bs),
                             "avg": int(round(sum(sm[i:j + 1]) / (j - i + 1))), "relative": False})
            i = j + 1
        else:
            i += 1
    if not cold:
        # 同样兜底：找密度最低的一段
        win = max(6, int(40 // bs))
        best = []
        for s0 in range(0, max(1, n - win + 1)):
            seg = sm[s0:s0 + win]
            best.append((sum(seg) / len(seg), s0))
        best.sort()
        picked = []
        for avg, s0 in best:
            if any(abs(s0 - p) * bs < 30 for p in picked):
                continue
            picked.append(s0)
            cold.append({"start": s0 * bs, "end": min(dur, (s0 + win) * bs),
                         "avg": int(round(avg)), "relative": True})
            if len(cold) >= 1:
                break
    cold.sort(key=lambda c: (c["end"] - c["start"]) * (med - c["avg"]), reverse=True)
    cold = cold[:4]
    cold.sort(key=lambda c: c["start"])

    # 五等分结构：看整条视频的"节奏骨架"
    arc = []
    for k in range(5):
        a, b = int(n * k / 5), int(n * (k + 1) / 5)
        seg = counts[a:b] or [0]
        arc.append({"i": k + 1, "avg": round(sum(seg) / len(seg), 1)})

    # 开场 30 秒 vs 中位
    hook_n = max(1, int(30 // bs))
    first = sum(counts[:hook_n]) / hook_n if n else 0
    hook_ratio = round(first / med, 2) if med else None
    tail_n = max(1, int(30 // bs))
    last = sum(counts[-tail_n:]) / tail_n if n else 0
    tail_ratio = round(last / med, 2) if med else None

    # 高频短弹幕（最直观的"观众在喊什么"）
    short = {}
    for s in texts:
        if 2 <= len(s) <= 8:
            short[s] = short.get(s, 0) + 1
    keywords = [{"w": w, "n": c} for w, c in sorted(short.items(), key=lambda x: -x[1])[:18] if c >= 2]

    cues = []
    joined = "".join(texts)
    for w in CUE_WORDS:
        c = joined.count(w)
        if c >= 3:
            cues.append({"w": w, "n": c})
    cues.sort(key=lambda x: -x["n"])

    return {
        "ok": True,
        "bvid": bvid, "cid": cid, "aid": aid, "title": title,
        "duration": dur, "fetched": len(ts), "segments": segs,
        "bucket_sec": bs,
        "series": [{"t": i * bs, "n": counts[i]} for i in range(n)],
        "smooth": [round(x, 2) for x in sm],
        "median": round(med, 2),
        "peaks": peaks, "cold": cold, "arc": arc,
        "hook": {"first30": round(first, 1), "ratio": hook_ratio},
        "tail": {"last30": round(last, 1), "ratio": tail_ratio},
        "keywords": keywords, "cues": cues[:10],
    }


# ───────────────────────── 任务 ─────────────────────────
TASKS = {}
TASK_ORDER = []
TLOCK = threading.Lock()
# 同时跑几个下载任务。单任务内部已经把带宽吃满了，多开只会互相抢
TASK_GATE = threading.Semaphore(max(1, int(os.environ.get("BILI_DL_TASKS", "1"))))
GROUPS = {}


def group_tick(gid):
    with TLOCK:
        g = GROUPS.get(gid)
        if not g:
            return
        g["done"] = g.get("done", 0) + 1
        if g["done"] >= g.get("total", 0):
            g["finished"] = True


def safe_name(s, limit=70):
    s = re.sub(r'[\\/:*?"<>|\r\n\t]', " ", s or "").strip()
    s = re.sub(r"\s+", " ", s)
    return s[:limit] or "bili_video"


def _inline_compress(t, src, target_mb):
    """下载完直接按目标体积压到指定 MB/GB，画质由码率自动决定，替换原文件"""
    before = os.path.getsize(src)
    info = _probe_video(src)
    dur = float(info.get("dur") or 0)
    # 目标总码率 = 目标字节 * 8 / 时长；扣掉音频后就是视频码率
    total_kbps = max(160, int(target_mb * 1024 * 8 / max(1.0, dur)))
    audio_kbps = 128 if total_kbps > 500 else 96
    v_kbps = max(100, total_kbps - audio_kbps)
    # 画质自动决定：码率越高，允许的分辨率越高
    max_h = 480 if v_kbps < 600 else (720 if v_kbps < 1400 else 1080)
    vf = "scale=-2:min(%d\\,ih)" % max_h
    dst = src + ".压.mp4"
    cmd = [ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error", "-i", src,
           "-c:v", "libx264", "-preset", "veryfast",
           "-b:v", "%dk" % v_kbps, "-maxrate", "%dk" % int(v_kbps * 1.12),
           "-bufsize", "%dk" % int(v_kbps * 2), "-vf", vf,
           "-c:a", "aac", "-b:a", "%dk" % audio_kbps, "-movflags", "+faststart",
           "-progress", "pipe:1", "-nostats", dst]
    t["stage"] = "自动压缩到 %.0f MB · %dp · %d kbps" % (target_mb, max_h, v_kbps)
    t["progress"] = 96
    t["speed"] = 0
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True, encoding="utf-8", errors="replace")
    try:
        for line in p.stdout:
            if t["stop"].is_set():
                p.terminate()
                break
            line = line.strip()
            m = re.match(r"out_time_(?:us|ms)=(\d+)", line)
            if m and dur > 0:
                t["progress"] = min(99.0, 96 + int(m.group(1)) / 1e6 / dur * 3.0)
            elif line.startswith("speed="):
                t["speed"] = line.split("=", 1)[1].strip()
        p.wait(timeout=30)
        err = (p.stderr.read() or "")[-300:] if p.stderr else ""
        if t["stop"].is_set():
            raise RuntimeError("已取消")
        if p.returncode != 0 or not os.path.exists(dst) or os.path.getsize(dst) < 4096:
            raise RuntimeError(err or ("压缩失败（ffmpeg 退出 %s）" % p.returncode))
        after = os.path.getsize(dst)
        if after < before * 0.98:
            os.replace(dst, src)
            ratio = round((1 - after / before) * 100, 1)
            t["comp"] = {"before": before, "after": after, "ratio": ratio,
                         "target_mb": target_mb, "v_kbps": v_kbps, "max_h": max_h}
            log("下载后压缩完成", os.path.basename(src),
                "%.1fMB -> %.1fMB (-%.1f%%)" % (before / 1048576, after / 1048576, ratio))
        else:
            os.remove(dst)
            t["comp"] = {"before": before, "after": before, "ratio": 0,
                         "target_mb": target_mb, "skipped": True}
    finally:
        try:
            if os.path.exists(dst):
                os.remove(dst)
        except Exception:
            pass


def new_task(payload):
    tid = uuid.uuid4().hex[:10]
    opts = payload.get("opts") or {}
    comp_mb = float(payload.get("comp_mb") or opts.get("comp_mb") or 0)
    t = {
        "id": tid, "bvid": payload.get("bvid"), "cid": payload.get("cid"),
        "qn": int(payload.get("qn") or 32), "title": payload.get("title") or "",
        "page": int(payload.get("page") or 1), "opts": opts,
        "comp_mb": comp_mb if 1 <= comp_mb <= 50000 else 0,
        "cover_url": payload.get("cover_url") or "",
        "part": payload.get("part") or "", "kind": payload.get("kind") or "",
        "seq": int(payload.get("seq") or 0), "count": int(payload.get("count") or 0),
        "group": payload.get("group") or "", "subdir": payload.get("subdir") or "",
        "dest": payload.get("dest") or "",
        "status": "queued", "stage": "排队中", "progress": 0, "speed": 0,
        "got": 0, "total": 0, "out": None, "files": [], "error": None,
        "created": time.time(), "stop": threading.Event(),
    }
    with TLOCK:
        TASKS[tid] = t
        TASK_ORDER.insert(0, tid)
        del TASK_ORDER[40:]
    threading.Thread(target=run_task, args=(t,), daemon=True).start()
    return tid


def task_stem(t):
    """输出文件名。多P加 Pxx，合集加序号，保证不重名也不乱序"""
    cnt = t.get("count") or 0
    # 批量时标题要短一点，否则 Windows 260 字符路径会被挤爆
    base = safe_name(t["title"], 42 if cnt > 1 else 70)
    raw_part = (t.get("part") or "").strip()
    # safe_name("") 会返回 bili_video，分P名为空时必须跳过
    part = safe_name(raw_part, 24 if cnt > 1 else 36) if raw_part else ""
    kind = t.get("kind") or ""
    if kind == "part" or (not kind and part and part != base and not base.startswith(part)):
        nm = base
        if t["page"] or cnt > 1:
            nm += "_P%d" % (t["page"] or 1)
        if part and part not in nm:
            nm += " " + part
        return nm
    if cnt > 1 and t.get("seq"):
        return "%02d %s" % (t["seq"], base)
    return base


def run_task(t):
    t["stage"] = "排队等带宽…"
    TASK_GATE.acquire()
    try:
        if t["stop"].is_set():
            raise RuntimeError("已取消")
        t["status"] = "running"
        opts = t["opts"]
        name = task_stem(t)
        root = pick_dest(t.get("dest"))
        folder = os.path.join(root, t["subdir"]) if t.get("subdir") else root
        try:
            os.makedirs(folder, exist_ok=True)
        except Exception:
            folder = root
        stem = "%s_%s" % (name, QN_NAME.get(t["qn"], str(t["qn"])))
        tag = "%s_%s" % (t["bvid"], t["cid"])
        tmp_v = os.path.join(root, "_%s_v.m4s" % tag)
        tmp_a = os.path.join(root, "_%s_a.m4s" % tag)
        out_mp4 = os.path.join(folder, stem + ".mp4")

        v, a, err = pick_streams(t["bvid"], t["cid"], t["qn"])
        if err:
            raise RuntimeError(err)
        if not v:
            raise RuntimeError("没拿到视频流")
        t["real_qn"] = v.get("qn")
        t["res"] = "" if v.get("durl") else "%sx%s" % (v.get("w"), v.get("h"))

        # 播放地址 119 分钟过期，中途失败就重新解析一次再下 —— 这是「下载报错」最常见的原因
        def grab(stream, path, conns, stage, wedge, is_video=True):
            try:
                download_parallel(_pick_mirrors(stream), path, conns, t, "v" if is_video else "a",
                                  stage, t["stop"], wedge)
            except Exception as e:
                if t["stop"].is_set():
                    raise
                t["stage"] = "地址过期，重新解析…"
                time.sleep(0.6)
                v2, a2, e2 = pick_streams(t["bvid"], t["cid"], t["qn"])
                if e2 or not v2:
                    raise RuntimeError(str(e))
                fresh = v2 if is_video else (a2 or v2)
                download_parallel(_pick_mirrors(fresh), path, max(8, conns // 2), t,
                                  "v" if is_video else "a", stage, t["stop"], wedge)

        if v.get("durl"):
            # 充电专属 / 部分 VIP 和老视频只给 durl 单文件 mp4，直接下，不用合并
            grab(v, out_mp4, 32, "下载单文件视频", (0, 92), True)
            if t["stop"].is_set():
                raise RuntimeError("已取消")
            t["stage"] = "下载完成"
            t["progress"] = 92
            t["speed"] = 0
        else:
            grab(v, tmp_v, 32, "下载视频流", (0, 62), True)
            if t["stop"].is_set():
                raise RuntimeError("已取消")
            if a:
                grab(a, tmp_a, 8, "下载音频流", (62, 84), False)
            if t["stop"].is_set():
                raise RuntimeError("已取消")

            t["stage"] = "合并音视频"
            t["progress"] = 85
            t["speed"] = 0
            if a and os.path.exists(tmp_a) and os.path.getsize(tmp_a) > 0:
                merge_av(tmp_v, tmp_a, out_mp4, t["title"])
            else:
                # 无音轨视频：直接转封装，别为了没声音的片子报错
                remux_single(tmp_v, out_mp4)
            t["progress"] = 92
        t["files"].append({"type": "mp4", "name": os.path.basename(out_mp4), "size": os.path.getsize(out_mp4)})
        for p in (tmp_v, tmp_a):
            try:
                if os.path.exists(p):
                    os.remove(p)
            except Exception:
                pass

        if opts.get("danmaku"):
            t["stage"] = "下载弹幕"
            t["progress"] = 94
            xml = fetch_danmaku_xml(t["cid"])
            if xml:
                px = os.path.join(folder, stem + ".弹幕.xml")
                with open(px, "w", encoding="utf-8") as f:
                    f.write(xml)
                t["files"].append({"type": "xml", "name": os.path.basename(px), "size": os.path.getsize(px)})
                try:
                    pa = os.path.join(folder, stem + ".弹幕.ass")
                    with open(pa, "w", encoding="utf-8") as f:
                        f.write(xml_to_ass(xml))
                    t["files"].append({"type": "ass", "name": os.path.basename(pa), "size": os.path.getsize(pa)})
                except Exception as e:
                    log("ASS 生成失败", e)

        if opts.get("cover"):
            t["stage"] = "下载封面"
            t["progress"] = 96
            cu = t.get("cover_url")
            if not cu:   # 前端没传就自己查一次
                try:
                    cu = (api_parse(t["bvid"]) or {}).get("cover")
                except Exception:
                    cu = None
            if cu:
                try:
                    pc = os.path.join(folder, stem + ".封面.jpg")
                    with open(pc, "wb") as f:
                        f.write(fetch_bytes(cu))
                    t["files"].append({"type": "jpg", "name": os.path.basename(pc), "size": os.path.getsize(pc)})
                except Exception as e:
                    log("封面失败", e)

        if opts.get("subtitle"):
            t["stage"] = "下载字幕"
            t["progress"] = 97
            for s in fetch_subtitle(t["bvid"], t["cid"]):
                ps = os.path.join(folder, "%s.%s.srt" % (stem, s.get("name") or s.get("lan") or "sub"))
                with open(ps, "w", encoding="utf-8") as f:
                    f.write(s["srt"])
                t["files"].append({"type": "srt", "name": os.path.basename(ps), "size": os.path.getsize(ps)})

        if opts.get("info"):
            pi = os.path.join(folder, stem + ".info.txt")
            with open(pi, "w", encoding="utf-8") as f:
                f.write("标题：%s\nBV：%s\nCID：%s\n清晰度：%s %s\n" %
                        (t["title"], t["bvid"], t["cid"], QN_NAME.get(t["real_qn"]), t.get("res")))
            t["files"].append({"type": "txt", "name": os.path.basename(pi), "size": os.path.getsize(pi)})

        if t.get("comp_mb") and os.path.exists(out_mp4):
            try:
                _inline_compress(t, out_mp4, t["comp_mb"])
                for f in t["files"]:
                    if f.get("type") == "mp4" and f.get("name") == os.path.basename(out_mp4):
                        f["size"] = os.path.getsize(out_mp4)
            except Exception as e:
                log("下载后压缩失败，保留原片", e)
                t["comp"] = {"error": str(e), "skipped": True}

        t["out"] = out_mp4
        t["progress"] = 100
        t["stage"] = "完成"
        t["status"] = "done"
        t["ended"] = time.time()
        log("完成", t["bvid"], os.path.basename(out_mp4))
    except Exception as e:
        t["status"] = "error"
        t["error"] = str(e)
        t["stage"] = "失败"
        t["ended"] = time.time()
        log("任务失败", t["bvid"], e)
        for p in ("_%s_%s_v.m4s" % (t["bvid"], t["cid"]), "_%s_%s_a.m4s" % (t["bvid"], t["cid"])):
            try:
                fp = os.path.join(DOWN, p)
                if os.path.exists(fp):
                    os.remove(fp)
            except Exception:
                pass
    finally:
        TASK_GATE.release()
        if t.get("group"):
            group_tick(t["group"])


def public_task(t):
    return {k: v for k, v in t.items() if k not in ("stop",)}


# ═════════════════════ 阶段3 · 迷你客户端数据层 ═════════════════════
# 逆向要点：
# 1. 首页/排行/搜索/相关推荐 走 api.bilibili.com，免签名（带用户 Cookie 即可登录态）
# 2. 投稿列表走 APP 端 cursor 接口，签名 md5(sorted(params)+appsec)，不限流
# 3. 浏览器 <video> 播不了 DASH 分离流，所以播放器用 durl 单文件 mp4
#    （fnval=0&platform=html5 能拿到最高 1080P 的 mp4，登录后可用）
# 4. CDN 只认 Referer，浏览器直连会 403 → 必须本地代理透传 Range
APPKEY = "1d8b6e7d45233436"
APPSEC = "560c52ccd288fed045859ed18bffd973"
APP_UA = ("Mozilla/5.0 BiliDroid/7.38.0 (bbcallen@gmail.com) os/android "
          "model/Pixel6 build/7380100 channel/bili")
APP_REF = "https://app.bilibili.com/"

ZONES = [[0, "全站"], [1, "动画"], [3, "音乐"], [4, "游戏"], [5, "娱乐"],
         [36, "科技"], [119, "鬼畜"], [129, "舞蹈"], [138, "搞笑"], [160, "生活"],
         [181, "影视"], [188, "数码"], [211, "美食"], [217, "动物圈"], [223, "汽车"], [234, "运动"]]

MEDIA_HOST = re.compile(r"(bilivideo\.com|hdslb\.com|bilibili\.com|akamaized\.net|"
                        r"mountaintoys\.cn|szbdyd\.com|bilivideo\.cn|biliapi\.net)")


def _md5(s):
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def app_get(path, params, tries=2, timeout=15):
    """APP 端签名请求：sign = md5(按 key 排序的 urlencode + appsec)"""
    last = {"code": -1, "message": "请求失败"}
    for i in range(tries):
        p = dict(params)
        p["appkey"] = APPKEY
        p["ts"] = str(int(time.time()))
        qs = urllib.parse.urlencode(sorted(p.items()))
        url = "https://app.bilibili.com" + path + "?" + qs + "&sign=" + _md5(qs + APPSEC)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": APP_UA, "Referer": APP_REF})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                txt = r.read().decode("utf-8", "replace")
            if txt.startswith("{"):
                return json.loads(txt)
            last = {"code": -412, "message": "APP 通道被拦"}
        except Exception as e:
            last = {"code": -1, "message": str(e)}
        time.sleep(0.7 * (i + 1))
    return last


def _txt(s):
    s = re.sub(r"<[^>]+>", "", s or "")
    for a, b in (("&amp;", "&"), ("&quot;", '"'), ("&#39;", "'"), ("&lt;", "<"), ("&gt;", ">")):
        s = s.replace(a, b)
    return s.strip()


def _sec(d):
    """时长统一成秒。搜索接口给 '12:34'，其余给数字"""
    if isinstance(d, (int, float)):
        return int(d)
    n = 0
    if isinstance(d, str):
        for x in d.split(":"):
            x = x.strip()
            if x.isdigit():
                n = n * 60 + int(x)
    return n


def _pic(u):
    u = (u or "").strip()
    if u.startswith("//"):
        u = "https:" + u
    return u.replace("http://", "https://")


def _card(v):
    """把热门/排行/搜索/相关推荐四种不同结构压成同一张卡片"""
    ow = v.get("owner") if isinstance(v.get("owner"), dict) else {}
    st = v.get("stat") if isinstance(v.get("stat"), dict) else {}
    play = v.get("play")
    if play is None:
        play = st.get("view")
    dm = v.get("video_review")
    if dm is None:
        dm = v.get("danmaku")
    if dm is None:
        dm = st.get("danmaku")
    return {"bvid": v.get("bvid") or "",
            "title": _txt(v.get("title")),
            "pic": _pic(v.get("pic") or v.get("cover") or v.get("first_frame")),
            "author": _txt(v.get("author") or ow.get("name") or v.get("uname") or ""),
            "mid": v.get("mid") or ow.get("mid") or 0,
            "play": int(play or 0),
            "danmaku": int(dm or 0),
            "dur": _sec(v.get("duration")),
            "pub": int(v.get("pubdate") or v.get("ctime") or 0)}


def client_nav():
    j = api_get("/x/web-interface/nav")
    d = j.get("data") or {}
    return {"ok": j.get("code") == 0,
            "login": bool(d.get("isLogin")),
            "mid": d.get("mid") or 0,
            "name": _txt(d.get("uname")),
            "face": _pic(d.get("face")),
            "level": (d.get("level_info") or {}).get("current_level"),
            "vip": bool((d.get("vipStatus") or d.get("vip_status") or 0)),
            "coins": d.get("money")}


def client_feed(kind="popular", rid=0, pn=1):
    if kind == "rank":
        j = api_get("/x/web-interface/ranking/v2?rid=%d&type=all" % int(rid))
    else:
        j = api_get("/x/web-interface/popular?pn=%d&ps=20" % int(pn))
    if j.get("code") != 0:
        return {"ok": False, "error": "拿不到列表：%s" % (j.get("message") or j.get("code"))}
    d = j.get("data") or {}
    lst = d.get("list") or []
    items = [_card(v) for v in lst if v.get("bvid")]
    if kind == "rank":
        items = items[:60]
    return {"ok": True, "items": items,
            "more": bool(d.get("no_more") is not True) if kind != "rank" else False,
            "zones": ZONES}


def client_search(kw, page=1):
    kw = (kw or "").strip()
    if not kw:
        return {"ok": False, "error": "输入点关键词"}
    q = urllib.parse.urlencode({"search_type": "video", "keyword": kw, "page": int(page)})
    j = api_get("/x/web-interface/search/type?" + q, tries=2)
    if j.get("code") != 0:
        msg = j.get("message") or j.get("code")
        return {"ok": False, "error": "搜索失败：%s（搜太快会被限流，等几秒）" % msg}
    d = j.get("data") or {}
    items = [_card(v) for v in (d.get("result") or []) if v.get("bvid")]
    return {"ok": True, "items": items, "total": d.get("numResults"),
            "pages": d.get("numPages"), "page": d.get("page") or page}


# ───────────────────────── 纪录片专区 ─────────────────────────
DOCU_CATS = [
    {"id": "all", "name": "精选大片", "kw": "纪录片 第一季 全集"},
    {"id": "tech", "name": "科技·航天", "kw": "科技纪录片 全集"},
    {"id": "detective", "name": "侦探·刑侦", "kw": "刑侦纪录片 真实案件"},
    {"id": "medicine", "name": "医学·儿科", "kw": "医学纪录片 医生"},
    {"id": "history", "name": "历史文化", "kw": "历史纪录片 全集"},
    {"id": "nature", "name": "自然探索", "kw": "BBC 自然纪录片"},
    {"id": "food", "name": "美食旅行", "kw": "美食纪录片 全集"},
    {"id": "animal", "name": "动物世界", "kw": "动物纪录片 全集"},
    {"id": "science", "name": "科学纪实", "kw": "科学纪录片 宇宙"},
    {"id": "military", "name": "军事纪实", "kw": "军事纪录片 全集"},
    {"id": "big", "name": "大型制作·整季", "kw": "央视纪录片 全集"},
    {"id": "classic", "name": "央视·BBC", "kw": "央视 BBC 纪录片"},
]

# 官方 PGC 季度源：直接走 pgc/view/web/season，跳过会动态风控的搜索接口
DOCU_SOURCES = [
    {"sid": 44170, "name": "闪闪的儿科医生", "tag": "医学·儿科", "cat": "medicine"},
    {"sid": 48056, "name": "闪闪的儿科医生 2", "tag": "医学·儿科", "cat": "medicine"},
    {"sid": 98700, "name": "闪闪的儿科医生 3", "tag": "医学·儿科", "cat": "medicine"},
    {"sid": 238117, "name": "闪闪的儿科医生 4", "tag": "医学·儿科", "cat": "medicine"},
    {"sid": 40857, "name": "急诊室故事 第一季", "tag": "医学·纪实", "cat": "medicine"},
    {"sid": 41224, "name": "急诊室故事 第二季", "tag": "医学·纪实", "cat": "medicine"},
    {"sid": 39247, "name": "人间世 第一季", "tag": "医学·真实", "cat": "medicine"},
    {"sid": 47157, "name": "人间世 第二季", "tag": "医学·真实", "cat": "medicine"},
    {"sid": 47550, "name": "人间世", "tag": "医学·真实", "cat": "medicine"},
    {"sid": 41842, "name": "中国医生", "tag": "医学·纪实", "cat": "medicine"},
    {"sid": 137217, "name": "中国医生3：急诊24小时", "tag": "医学·纪实", "cat": "medicine"},
    {"sid": 45437, "name": "皮肤急诊室", "tag": "医学·纪实", "cat": "medicine"},
    {"sid": 28277, "name": "守护解放西", "tag": "侦探·警务", "cat": "detective"},
    {"sid": 34262, "name": "法医密档", "tag": "侦探·刑侦", "cat": "detective"},
    {"sid": 218559, "name": "天网：罪案疑云", "tag": "侦探·刑侦", "cat": "detective"},
    {"sid": 41682, "name": "全天候谋杀案调查", "tag": "侦探·刑侦", "cat": "detective"},
    {"sid": 20790, "name": "河西走廊", "tag": "历史·大型", "cat": "history"},
    {"sid": 46238, "name": "中国 第三季", "tag": "历史·大型", "cat": "history"},
    {"sid": 38207, "name": "大国崛起", "tag": "历史·大型", "cat": "history"},
    {"sid": 25947, "name": "美丽中国", "tag": "历史·人文", "cat": "history"},
    {"sid": 23512, "name": "创新中国", "tag": "科技·工业", "cat": "tech"},
    {"sid": 311464, "name": "大国之翼", "tag": "科技·航空", "cat": "tech"},
    {"sid": 47921, "name": "百年巨匠·科技篇", "tag": "科技·人物", "cat": "tech"},
    {"sid": 26700, "name": "科技新玩意 第25季", "tag": "科技·前沿", "cat": "tech"},
    {"sid": 34282, "name": "航拍中国 第一季", "tag": "人文·大型", "cat": "nature"},
    {"sid": 43272, "name": "航拍中国 第四季", "tag": "人文·大型", "cat": "nature"},
    {"sid": 20302, "name": "地球脉动", "tag": "自然·BBC", "cat": "nature"},
    {"sid": 43768, "name": "地球脉动 第二季", "tag": "自然·BBC", "cat": "nature"},
    {"sid": 46178, "name": "地球脉动 第三季", "tag": "自然·BBC", "cat": "nature"},
    {"sid": 20490, "name": "蓝色星球", "tag": "海洋·BBC", "cat": "nature"},
    {"sid": 43870, "name": "蓝色星球 第二季", "tag": "海洋·BBC", "cat": "nature"},
    {"sid": 95645, "name": "舌尖上的中国 4", "tag": "美食·央视", "cat": "food"},
    {"sid": 20868, "name": "寻味顺德", "tag": "美食·央视", "cat": "food"},
]

# 知名纪录片速查片单：绑定官方 season_id 的走源直达，其余才用关键词搜索
DOCU_PICKS = [
    {"name": "闪闪的儿科医生", "kw": "闪闪的儿科医生", "tag": "医学·爆款", "sid": 44170},
    {"name": "人间世", "kw": "人间世 纪录片", "tag": "医学·真实", "sid": 39247},
    {"name": "急诊室故事", "kw": "急诊室故事 纪录片", "tag": "医学·纪实", "sid": 40857},
    {"name": "守护解放西", "kw": "守护解放西 全集", "tag": "警务·纪实", "sid": 28277},
    {"name": "FBI 罪案追踪", "kw": "FBI罪案追踪 纪录片", "tag": "侦探·刑侦"},
    {"name": "大国重器", "kw": "大国重器 纪录片", "tag": "科技·工业"},
    {"name": "河西走廊", "kw": "河西走廊 纪录片", "tag": "历史·大型", "sid": 20790},
    {"name": "航拍中国", "kw": "航拍中国 全集", "tag": "人文·大型", "sid": 34282},
    {"name": "舌尖上的中国", "kw": "舌尖上的中国 全集", "tag": "美食·央视", "sid": 95645},
    {"name": "风味人间", "kw": "风味人间 全集", "tag": "美食·大型"},
    {"name": "地球脉动", "kw": "地球脉动 BBC", "tag": "自然·BBC", "sid": 20302},
    {"name": "蓝色星球", "kw": "蓝色星球 BBC", "tag": "海洋·BBC", "sid": 20490},
    {"name": "如果国宝会说话", "kw": "如果国宝会说话", "tag": "历史·文化"},
    {"name": "宇宙时空之旅", "kw": "宇宙 纪录片 全集", "tag": "科技·宇宙"},
    {"name": "人工智能", "kw": "人工智能 纪录片", "tag": "科技·前沿"},
]


def pgc_source(sid):
    """直接从 B 站官方 PGC 季度源取正片分集，不碰搜索接口，避免动态风控/乱码"""
    try:
        sid = int(sid)
    except Exception:
        return {"ok": False, "error": "无效的季度 ID"}
    j = api_get("/pgc/view/web/season?season_id=%d" % sid, tries=2)
    d = j.get("result") or {}
    eps = d.get("episodes") or []
    if not eps:
        j2 = api_get("/pgc/view/web/ep/list?season_id=%d" % sid, tries=1)
        eps = ((j2.get("result") or {}).get("episodes")) or []
    if not eps:
        return {"ok": False, "error": "官方源没返回分集（season_id=%d）" % sid}
    items = []
    for i, e in enumerate(eps, 1):
        if not e.get("cid"):
            continue
        t = _txt(e.get("title") or "").strip()
        if not t or t.isdigit():
            t = "第 %s 集" % (e.get("title") or i)
        items.append({
            "id": e.get("id"), "cid": e.get("cid"), "bvid": e.get("bvid") or "",
            "title": _txt(d.get("title") or ""), "part": t, "page": i,
            "duration": int(int(e.get("duration") or 0) / 1000), "ep_index": e.get("ep_index") or i,
            "cover": e.get("cover") or d.get("cover") or "",
        })
    return {"ok": True, "sid": sid, "title": _txt(d.get("title") or ""),
            "cover": d.get("cover") or "", "desc": _txt(d.get("evaluate") or "")[:200],
            "total": len(items), "episodes": items}


def pgc_source_search(kw):
    """按短词发现更多官方季度源（media_ft）；动态限流时前端回退内置片单"""
    kw = (kw or "").strip()
    if not kw:
        return {"ok": False, "error": "填个关键词"}
    p = "/x/web-interface/search/type?" + urllib.parse.urlencode(
        {"search_type": "media_ft", "keyword": kw, "page": 1})
    j = api_get(p, tries=1)
    r = (j.get("data") or {}).get("result") or []
    out = []
    for x in r[:20]:
        if x.get("season_id"):
            out.append({"sid": x["season_id"], "name": _txt(x.get("title") or ""),
                        "tag": _txt(x.get("categories") or "官方源")[:20],
                        "pub": _txt(x.get("pub_date") or "")[:10]})
    if not out:
        return {"ok": False, "error": "官方源检索被限流，直接用下面已内置的正片源"}
    return {"ok": True, "items": out}


# ── 线上源库：只存在线链接，挂在网上看，本机 0 视频占用 ──
_BUILTIN_ONLINE = os.path.join(BASE, "online_sources.json")
ONLINE_FILE = (os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "online_sources.json")
               if getattr(sys, "frozen", False) else _BUILTIN_ONLINE)
ONLINE_CHANNELS = [
    {"name": "B 站纪录片频道", "url": "https://www.bilibili.com/v/documentary/",
     "tag": "官方分区·在线看"},
    {"name": "B 站番剧·纪录片索引", "url": "https://www.bilibili.com/anime/index/",
     "tag": "官方索引·在线看"},
]


def disk_info():
    """列出本机盘符容量与剩余空间，按剩余空间降序（用来决定大文件下到哪个盘）"""
    out = []
    try:
        import ctypes
        k = ctypes.windll.kernel32
        for c in "CDEFGHIJKLMNOPQRSTUVWXYZ":
            root = c + ":\\"
            dt = k.GetDriveTypeW(root)
            if dt not in (2, 3):  # 2=可移动(U盘/移动硬盘) 3=本地固定盘
                continue
            free = ctypes.c_ulonglong(0)
            total = ctypes.c_ulonglong(0)
            if not k.GetDiskFreeSpaceExW(root, ctypes.byref(free), ctypes.byref(total), None):
                continue
            out.append({"drive": root, "removable": dt == 2,
                        "total_gb": round(total.value / 1073741824, 1),
                        "free_gb": round(free.value / 1073741824, 1)})
    except Exception:
        pass
    out.sort(key=lambda x: x["free_gb"], reverse=True)
    return out


def pick_dest(dest=""):
    """自动选盘：U盘剩余够（>=8GB）就下 U 盘，否则下剩余空间最大的盘"""
    dest = (dest or "").strip()
    if dest and dest != "auto":
        d = dest.rstrip("\\/")
        if len(d) == 2 and d[1] == ":":
            out = os.path.join(d + "\\", "B站工具箱下载")
        elif os.path.isabs(d) and os.path.isdir(d):
            out = d
        else:
            return DOWN
        try:
            os.makedirs(out, exist_ok=True)
            return out
        except Exception:
            return DOWN
    ds = disk_info()
    if not ds:
        return DOWN
    rem = [d for d in ds if d["removable"]]
    root = (rem[0]["drive"] if rem and rem[0]["free_gb"] >= 4 else ds[0]["drive"])
    out = os.path.join(root, "B站工具箱下载")
    try:
        os.makedirs(out, exist_ok=True)
        return out
    except Exception:
        return DOWN


def online_store():
    """内置官方在线源 + 用户收藏的其它频道链接，纯链接、不落视频"""
    builtin = []
    custom = []
    for fp in dict.fromkeys([_BUILTIN_ONLINE, ONLINE_FILE]):
        if not os.path.isfile(fp):
            continue
        try:
            data = json.load(open(fp, encoding="utf-8"))
            if isinstance(data, list):
                builtin = data
            elif isinstance(data, dict):
                if data.get("builtin"):
                    builtin = data["builtin"]
                if data.get("custom"):
                    custom = data["custom"]
        except Exception:
            pass
    if not builtin:
        builtin = [{"sid": s["sid"], "name": s["name"], "tag": s["tag"],
                    "cat": s["cat"], "eps": 0, "access": "官方源",
                    "url": "https://www.bilibili.com/bangumi/play/ss%d" % s["sid"]}
                   for s in DOCU_SOURCES]
    return {"ok": True, "sources": builtin + custom, "builtin": len(builtin),
            "custom": custom, "channels": ONLINE_CHANNELS, "disks": disk_info()}


def online_link_add(body):
    """收藏其它频道的在线链接（只存 URL，不下载不占空间）"""
    name = _txt(body.get("name") or "")[:80]
    url = (body.get("url") or "").strip()
    tag = _txt(body.get("tag") or "频道收藏")[:30]
    if not name or not url.startswith(("http://", "https://")):
        return {"ok": False, "error": "名称不能为空，链接须以 http:// 或 https:// 开头"}
    st = online_store()
    custom = st["custom"]
    if len(custom) >= 200:
        return {"ok": False, "error": "收藏已达 200 条上限"}
    cid = uuid.uuid4().hex[:8]
    custom.append({"id": cid, "name": name, "url": url, "tag": tag,
                   "cat": "custom", "access": "其它频道", "eps": 0})
    try:
        json.dump({"builtin": st["sources"][:st["builtin"]], "custom": custom},
                  open(ONLINE_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    except Exception as e:
        return {"ok": False, "error": "保存失败：%s" % e}
    return {"ok": True, "id": cid, "total": st["builtin"] + len(custom)}


def online_link_del(body):
    st = online_store()
    cid = body.get("id") or ""
    custom = [x for x in st["custom"] if x.get("id") != cid]
    try:
        json.dump({"builtin": st["sources"][:st["builtin"]], "custom": custom},
                  open(ONLINE_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    except Exception:
        pass
    return {"ok": True}


# 解说 / 二创过滤：只要正版真实纪录片正片，不要搬运解说、一口气看完、混剪
DOCU_NOISE = re.compile(
    r"解说|一口气看完|速看|几分钟看完|看完|吐槽|二创|混剪|剪辑|盘点|"
    r"reaction|辣评|锐评|详解|逐集解读|讲片|带你看|高燃|名场面|"
    r"鬼畜|恶搞|翻拍|配音|搬运", re.I)


def docu_search(q="", cat="all", order="click", min_dur=600, page=1, zone=0):
    """纪录片检索：关键词 + 分类预设 + 体量筛选，长片/整季优先，剔除解说二创"""
    kw = (q or "").strip()
    if not kw:
        kw = next((c["kw"] for c in DOCU_CATS if c["id"] == cat), "大型纪录片")
    params = {"search_type": "video", "keyword": kw, "page": max(1, int(page or 1))}
    if order in ("click", "pubdate", "totalrank", "dm"):
        params["order"] = order
    if int(zone or 0) > 0:
        params["tid"] = int(zone)
    j = api_get("/x/web-interface/search/type?" + urllib.parse.urlencode(params), tries=2)
    if j.get("code") != 0:
        msg = j.get("message") or j.get("code")
        return {"ok": False, "error": "纪录片搜索失败：%s（搜太快会被限流，等几秒）" % msg}
    d = j.get("data") or {}
    min_dur = int(min_dur or 0)
    items = []
    for v in (d.get("result") or []):
        if not v.get("bvid"):
            continue
        c = _card(v)
        c["desc"] = _txt(v.get("description") or "")[:160]
        c["tname"] = _txt(v.get("tname") or "")
        if DOCU_NOISE.search(c.get("title") or ""):
            continue
        if c["dur"] and min_dur and c["dur"] < min_dur:
            continue
        items.append(c)
    # 大型纪录片优先：整季/全集/长片排在切片前面
    if not q and order == "click":
        items.sort(key=lambda x: (
            (1 if re.search(r"全集|全\d+集|第一季|完整版|纪录片", x.get("title") or "") else 0)
            + (2 if (x.get("dur") or 0) >= 1800 else 0)
            + (1 if (x.get("dur") or 0) >= 600 else 0),
            x.get("play") or 0), reverse=True)
    return {"ok": True, "items": items, "cats": DOCU_CATS, "picks": DOCU_PICKS,
            "sources": DOCU_SOURCES,
            "total": d.get("numResults"), "pages": d.get("numPages"),
            "page": params["page"], "kw": kw}


def create_batch(b, items, folder, bv=""):
    """把分集列表建成一组串行排队任务（下载页选集、纪录片片单共用）"""
    valid = [it for it in items if it.get("cid")]
    if not valid:
        return {"ok": False, "error": "没选任何一集"}
    gid = uuid.uuid4().hex[:8]
    with TLOCK:
        GROUPS[gid] = {"id": gid, "total": len(valid), "done": 0,
                       "title": folder, "created": time.time()}
    ids = []
    for i, it in enumerate(valid, 1):
        p = {k: v for k, v in b.items() if k != "items"}
        p.update({
            "bvid": it.get("bvid") or bv,
            "cid": it.get("cid"),
            "title": it.get("title") or b.get("title") or "",
            "page": int(it.get("page") or 1),
            "part": it.get("part") or "",
            "kind": it.get("kind") or "",
            "seq": i, "count": len(valid), "group": gid,
            "subdir": folder,
            "cover_url": it.get("cover") or b.get("cover_url") or "",
        })
        ids.append(new_task(p))
    return {"ok": True, "ids": ids, "group": gid,
            "count": len(ids), "dir": folder}


def docu_batch(bvs, qn=80, limit_pages=30, comp_mb=0):
    """片单批量：自动展开每部纪录片的分 P / 合集，一次性排队下载"""
    items, titles = [], []
    for raw in (bvs or [])[:20]:
        info = api_parse(raw)
        if not info.get("ok"):
            continue
        bv = info.get("bvid") or raw
        title = info.get("title") or bv
        titles.append(title)
        season = info.get("season") or {}
        pages = info.get("pages") or []
        if season.get("items"):
            for ep in season["items"][:limit_pages]:
                if ep.get("cid"):
                    items.append({"bvid": ep.get("bvid") or bv, "cid": ep.get("cid"),
                                  "title": ep.get("title") or title, "part": ep.get("part") or "",
                                  "page": ep.get("page") or 1, "kind": "season",
                                  "cover": ep.get("cover") or ""})
        elif len(pages) > 1:
            for p in pages[:limit_pages]:
                if p.get("cid"):
                    items.append({"bvid": bv, "cid": p.get("cid"), "title": title,
                                  "part": p.get("part") or "", "page": p.get("page") or 1,
                                  "kind": "p", "cover": info.get("cover") or ""})
        else:
            if info.get("cid"):
                items.append({"bvid": bv, "cid": info.get("cid"), "title": title,
                              "part": info.get("part") or "", "page": info.get("page") or 1,
                              "kind": "p", "cover": info.get("cover") or ""})
    if not items:
        return {"ok": False, "error": "没解析出可下载的纪录片分集"}
    folder = safe_name(titles[0] if len(titles) == 1 else "纪录片片单", 40)
    return create_batch({"qn": qn, "comp_mb": comp_mb}, items, folder, bvs[0] if bvs else "")


def client_related(bvid):
    j = api_get("/x/web-interface/archive/related?bvid=" + bvid)
    if j.get("code") != 0:
        return {"ok": False, "error": "拿不到相关推荐"}
    return {"ok": True, "items": [_card(v) for v in (j.get("data") or []) if v.get("bvid")][:20]}


def client_up(mid):
    j = app_get("/x/v2/space/archive/cursor",
                {"vmid": str(mid), "ps": 30, "order": "pubdate", "mobi_app": "android"})
    if j.get("code") != 0:
        return {"ok": False, "error": "拿不到投稿：%s" % (j.get("message") or j.get("code"))}
    d = j.get("data") or {}
    items = []
    for v in (d.get("item") or []):
        if not v.get("bvid"):
            continue
        items.append({"bvid": v.get("bvid"), "title": _txt(v.get("title")),
                      "pic": _pic(v.get("cover")), "author": "",
                      "mid": mid, "play": int(v.get("play") or 0),
                      "danmaku": int(v.get("danmaku") or 0),
                      "dur": int(v.get("duration") or 0),
                      "pub": int(v.get("ctime") or 0),
                      "tname": v.get("tname") or ""})
    return {"ok": True, "items": items, "count": d.get("count"), "mid": mid}


def client_user(mid):
    j = api_get("/x/web-interface/card?mid=%s" % mid)
    if j.get("code") != 0:
        return {"ok": False, "error": "拿不到 UP 信息"}
    d = j.get("data") or {}
    c = d.get("card") or {}
    return {"ok": True, "mid": mid, "name": _txt(c.get("name")), "face": _pic(c.get("face")),
            "fans": c.get("fans"), "sign": _txt(c.get("sign")),
            "archives": d.get("archive_count"), "likes": d.get("like_num")}


# ── 播放地址（单文件 mp4 + CDN 代理） ──
PLAY_CACHE = {}


def api_play(bvid, cid, qn=80):
    if not bvid or not cid:
        return {"ok": False, "error": "缺 bvid / cid"}
    key = "%s_%s_%s" % (bvid, cid, qn)
    c = PLAY_CACHE.get(key)
    if c and time.time() - c[0] < 1500:      # 地址 119 分钟过期，缓存 25 分钟
        return c[1]
    d = None
    for extra in ({"fnval": 1, "fourk": 1},
                  {"fnval": 0, "platform": "html5", "high_quality": 1}):
        q = dict({"bvid": bvid, "cid": cid, "qn": int(qn)}, **extra)
        j = api_get("/x/player/playurl?" + urllib.parse.urlencode(q), tries=2)
        if j.get("code") == 0 and (j.get("data") or {}).get("durl"):
            d = j["data"]
            break
    if not d:
        return {"ok": False, "error": "这个视频拿不到单文件流（番剧 / 付费 / 互动视频走不了这条路）"}
    du = (d.get("durl") or [{}])[0]
    real = du.get("url") or ""
    if not real:
        return {"ok": False, "error": "播放地址为空"}
    leng = int(du.get("length") or 0)
    dur = round(leng / 1000.0) if leng > 10000 else leng
    if not dur:
        dur = round(int(d.get("timelength") or 0) / 1000.0)
    acc = []
    for a, b in zip(d.get("accept_quality") or [], d.get("accept_description") or []):
        acc.append({"qn": a, "name": b})
    res = {"ok": True, "qn": d.get("quality") or 0,
           "qnName": QN_NAME.get(int(d.get("quality") or 0), ""),
           "accept": acc,
           "url": "/api/stream?u=" + urllib.parse.quote(real, safe=""),
           "size": du.get("size"), "dur": dur,
           "login": bool(_user_cookie.get("v"))}
    PLAY_CACHE[key] = (time.time(), res)
    return res


def proxy_stream(h, url, head_only=False):
    """CDN 要 Referer，浏览器直连 403 → 这里原样透传 Range，让 <video> 能拖动进度条"""
    url = urllib.parse.unquote(url or "")
    if not MEDIA_HOST.search(url):
        return h._json({"ok": False, "error": "域名不在白名单"}, 403)
    hh = {"User-Agent": UA, "Referer": REFERER, "Origin": "https://www.bilibili.com"}
    rng = h.headers.get("Range")
    if rng:
        hh["Range"] = rng
    try:
        req = urllib.request.Request(url, headers=hh, method="HEAD" if head_only else "GET")
        r = urllib.request.urlopen(req, timeout=25)
    except urllib.error.HTTPError as e:
        return h._json({"ok": False, "error": "CDN 返回 %d（地址多半过期了，重开一次视频）" % e.code}, 502)
    except Exception as e:
        return h._json({"ok": False, "error": "拉流失败：%s" % e}, 502)
    body = False
    try:
        h.send_response(r.status if r.status in (200, 206) else 200)
        ct = r.headers.get("Content-Type") or "video/mp4"
        if "octet-stream" in ct:
            ct = "video/mp4"
        h.send_header("Content-Type", ct)
        for k in ("Content-Length", "Content-Range", "ETag", "Last-Modified"):
            v = r.headers.get(k)
            if v:
                h.send_header(k, v)
        h.send_header("Accept-Ranges", "bytes")
        h.send_header("Cache-Control", "no-store")
        h.end_headers()
        if head_only:
            return
        body = True
        while True:
            b = r.read(196608)
            if not b:
                break
            h.wfile.write(b)
    except Exception:
        pass
    finally:
        try:
            r.close()
        except Exception:
            pass
        if body:
            try:
                h.wfile.flush()
            except Exception:
                pass


# ── 播放器弹幕（轻量，只要时间/文本/模式/颜色） ──
DM_LIGHT_CACHE = {}


def client_dm(cid, aid, dur):
    key = "%s_%s" % (cid, aid)
    c = DM_LIGHT_CACHE.get(key)
    if c and time.time() - c[0] < 900:
        return c[1]
    if not aid:
        j = api_get("/x/web-interface/view?cid=" + str(cid))
        aid = (j.get("data") or {}).get("aid") or 0
    items, segs = fetch_all_danmaku(cid, aid, dur, max_seg=14)
    out = []
    for e in items:
        p, t = e.get(2), e.get(7)
        if p is None or not t:
            continue
        t = t.strip()
        if not t or len(t) > 90:
            continue
        out.append([int(p), t, int(e.get(3) or 1), int(e.get(5) or 16777215)])
    out.sort(key=lambda x: x[0])
    if len(out) > 8000:                      # 均匀抽稀，保住分布
        step = len(out) / 8000.0
        out = [out[int(i * step)] for i in range(8000)]
    res = {"ok": bool(out), "count": len(out), "items": out, "segs": segs}
    DM_LIGHT_CACHE[key] = (time.time(), res)
    return res


# ───────────────────────── HTTP ─────────────────────────
class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=WEB, **kw)

    def log_message(self, fmt, *args):
        pass

    def _json(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(b)
        except Exception:
            pass

    def _bytes(self, b, ctype):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "public, max-age=3600")
        self.end_headers()
        try:
            self.wfile.write(b)
        except Exception:
            pass

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n).decode("utf-8") or "{}")
        except Exception:
            return {}

    def _cookie(self):
        ck = self.headers.get("X-Bili-Cookie")
        if ck:
            _user_cookie["v"] = ck.strip()

    def do_GET(self):
        self._cookie()
        _user_touch["t"] = time.time()
        u = urllib.parse.urlparse(self.path)
        p = u.path
        q = urllib.parse.parse_qs(u.query)
        try:
            if p == "/api/parse":
                return self._json(api_parse(q.get("url", [""])[0]))
            if p == "/api/qualities":
                return self._json(api_qualities(q.get("bvid", [""])[0], q.get("cid", [""])[0]))
            if p == "/api/tasks":
                with TLOCK:
                    return self._json({"ok": True, "tasks": [public_task(TASKS[i]) for i in TASK_ORDER if i in TASKS]})
            if p == "/api/task":
                t = TASKS.get(q.get("id", [""])[0])
                return self._json({"ok": bool(t), "task": public_task(t) if t else None})
            if p == "/api/img":
                return self._img(q.get("u", [""])[0])
            if p == "/api/cookie_check":
                return self._json(api_cookie_check())
            if p == "/api/dm":
                raw = q.get("url", [""])[0] or q.get("bvid", [""])[0]
                return self._json(api_dm(raw))
            if p == "/api/open":
                path = q.get("p", [DOWN])[0] or DOWN
                if os.path.exists(path):
                    if os.path.isdir(path):
                        os.startfile(path)
                    else:
                        subprocess.Popen(["explorer", "/select,", path])
                return self._json({"ok": True})
            if p == "/api/state":
                return self._json({"ok": True, "downloads": DOWN, "login": bool(_user_cookie.get("v")),
                                   "ffmpeg": os.path.basename(ffmpeg_exe())})
            # ── 视频压缩 ──
            if p == "/api/compress/list":
                return self._json(compress_list())
            if p == "/api/compress/tasks":
                return self._json(compress_tasks())
            # ── 纪录片专区 ──
            if p == "/api/docu":
                return self._json(docu_search(q.get("q", [""])[0], q.get("cat", ["all"])[0],
                                              q.get("order", ["click"])[0],
                                              q.get("min_dur", ["600"])[0],
                                              q.get("page", ["1"])[0],
                                              q.get("zone", ["0"])[0]))
            if p == "/api/docu/sources":
                return self._json({"ok": True, "sources": DOCU_SOURCES})
            if p == "/api/docu/source":
                return self._json(pgc_source(q.get("sid", ["0"])[0]))
            if p == "/api/docu/source/search":
                return self._json(pgc_source_search(q.get("kw", [""])[0]))
            if p == "/api/docu/links":
                return self._json(online_store())
            # ── 迷你客户端 ──
            if p == "/api/nav":
                return self._json(client_nav())
            if p == "/api/feed":
                return self._json(client_feed(q.get("kind", ["popular"])[0],
                                              q.get("rid", ["0"])[0] or 0,
                                              q.get("pn", ["1"])[0] or 1))
            if p == "/api/search":
                return self._json(client_search(q.get("kw", [""])[0], q.get("page", ["1"])[0] or 1))
            if p == "/api/related":
                return self._json(client_related(q.get("bvid", [""])[0]))
            if p == "/api/up":
                return self._json(client_up(q.get("mid", ["0"])[0] or 0))
            if p == "/api/user":
                return self._json(client_user(q.get("mid", ["0"])[0] or 0))
            if p == "/api/play":
                return self._json(api_play(q.get("bvid", [""])[0], q.get("cid", [""])[0],
                                           q.get("qn", ["80"])[0] or 80))
            if p == "/api/dm_light":
                return self._json(client_dm(q.get("cid", [""])[0], q.get("aid", ["0"])[0] or 0,
                                            q.get("dur", ["0"])[0] or 0))
            if p == "/api/stream":
                return proxy_stream(self, q.get("u", [""])[0])
            if p == "/api/watch":
                return self._json(watch_state())
            # ── 逆向工作台 ──
            if p == "/api/rv/wbi":
                try:
                    k = wbi_keys(force=q.get("force", [""])[0] == "1")
                    return self._json({"ok": True, "img_key": k["img"], "sub_key": k["sub"],
                                       "orig": k["img"] + k["sub"], "mixin_key": k["mixin"],
                                       "tab": WBI_TAB,
                                       "age": int(time.time() - k["t"])})
                except Exception as e:
                    return self._json({"ok": False, "error": str(e)})
            if p == "/api/rv/subtitles":
                return self._json(rv_subtitles(q.get("bvid", [""])[0]))
            if p == "/api/rv/srt":
                return self._json(rv_srt(q.get("bvid", [""])[0], q.get("lan", ["ai-zh"])[0]))
            if p == "/api/rv/favs":
                return self._json(rv_favs(q.get("mid", [""])[0]))
            if p == "/api/rv/fav_items":
                return self._json(rv_fav_items(q.get("media_id", ["0"])[0],
                                               q.get("pn", ["1"])[0] or 1,
                                               q.get("ps", ["20"])[0] or 20))
            if p == "/api/rv/history":
                return self._json(rv_history(q.get("ps", ["30"])[0] or 30))
            if p == "/api/rv/toview":
                return self._json(rv_toview())
            if p == "/api/rv/pb_demo":
                return self._json(rv_pb_demo(q.get("bvid", [""])[0], q.get("seg", ["1"])[0] or 1))
        except Exception as e:
            import traceback
            log("GET %s 出错：%s" % (p, traceback.format_exc(-3)))
            return self._json({"ok": False, "error": str(e)}, 500)
        if p == "/":
            self.path = "/index.html"
        if p == "/client":
            self.path = "/client.html"
        if p == "/docu":
            self.path = "/docu.html"
        if p == "/compress":
            self.path = "/compress.html"
        if p == "/reverse":
            self.path = "/reverse.html"
        return super().do_GET()

    def do_HEAD(self):
        u = urllib.parse.urlparse(self.path)
        if u.path == "/api/stream":
            q = urllib.parse.parse_qs(u.query)
            return proxy_stream(self, q.get("u", [""])[0], head_only=True)
        return super().do_HEAD()

    def do_POST(self):
        self._cookie()
        _user_touch["t"] = time.time()
        u = urllib.parse.urlparse(self.path)
        b = self._body()
        try:
            if u.path == "/api/compress/start":
                return self._json(compress_start(b))
            if u.path == "/api/compress/cancel":
                return self._json(compress_cancel(b.get("all") is True, b.get("id") or ""))
            if u.path == "/api/docu/link":
                act = b.get("action") or "add"
                return self._json(online_link_del(b) if act == "del" else online_link_add(b))
            if u.path == "/api/docu/batch":
                return self._json(docu_batch(b.get("bvs") or [], b.get("qn") or 80,
                                             int(b.get("limit_pages") or 30),
                                             float(b.get("comp_mb") or 0)))
            if u.path == "/api/docu/source/batch":
                eps = b.get("episodes")
                items, titles = [], []
                if isinstance(eps, list) and eps:
                    for i, e in enumerate(eps[:200], 1):
                        if e.get("cid"):
                            items.append({"bvid": e.get("bvid") or "", "cid": e.get("cid"),
                                          "title": e.get("title") or "", "part": e.get("part") or "",
                                          "page": int(e.get("page") or i), "kind": "p",
                                          "cover": e.get("cover") or ""})
                    titles = [str(b.get("group_title") or "官方纪录片")]
                else:
                    for sid in (b.get("sids") or [])[:10]:
                        r = pgc_source(sid)
                        if not r.get("ok"):
                            continue
                        titles.append(r["title"])
                        for e in r["episodes"][:int(b.get("limit") or 30)]:
                            items.append({"bvid": e["bvid"], "cid": e["cid"], "title": r["title"],
                                          "part": e["part"], "page": e["page"], "kind": "p",
                                          "cover": e["cover"]})
                if not items:
                    return self._json({"ok": False, "error": "官方源没解析出可下载的分集"})
                folder = safe_name(titles[0] if len(titles) == 1 else "纪录片官方源", 40)
                return self._json(create_batch({"qn": b.get("qn") or 80,
                                                "comp_mb": float(b.get("comp_mb") or 0),
                                                "dest": b.get("dest") or ""},
                                               items, folder, items[0].get("bvid") or ""))
            if u.path == "/api/download":
                bv = b.get("bvid") or b.get("url") or ""
                # 批量：选集/全集一次提交，后端按顺序排队，不会互相抢带宽
                items = b.get("items")
                if isinstance(items, list) and items:
                    folder = safe_name(b.get("group_title") or b.get("title") or "", 40)
                    return self._json(create_batch(b, items, folder, bv))
                if b.get("cid") and b.get("title"):
                    # 前端解析过，直接用，省一次接口（也免得触发限流）
                    info = {"ok": True, "bvid": bv, "cid": b.get("cid"),
                            "title": b.get("title"), "cover": b.get("cover") or "",
                            "page": b.get("page") or 1}
                else:
                    info = api_parse(bv)
                if not info.get("ok"):
                    return self._json({"ok": False, "error": info.get("error")})
                b["cid"] = b.get("cid") or info["cid"]
                b["title"] = info["title"]
                b["page"] = b.get("page") or info.get("page") or 1
                b["cover_url"] = info.get("cover") or ""
                tid = new_task(b)
                return self._json({"ok": True, "id": tid})
            if u.path == "/api/cancel":
                if b.get("all"):
                    n = 0
                    with TLOCK:
                        ids = list(TASK_ORDER)
                    for i in ids:
                        tt = TASKS.get(i)
                        if tt and tt["status"] in ("running", "queued"):
                            tt["stop"].set()
                            if tt["status"] == "queued":
                                tt["status"] = "error"
                                tt["error"] = "已取消"
                                tt["stage"] = "已取消"
                            n += 1
                    return self._json({"ok": True, "n": n})
                t = TASKS.get(b.get("id") or "")
                if t:
                    t["stop"].set()
                    if t["status"] == "queued":
                        t["status"] = "error"
                        t["error"] = "已取消"
                        t["stage"] = "已取消"
                    return self._json({"ok": True})
                return self._json({"ok": False, "error": "任务不存在"})
            if u.path == "/api/clear":
                with TLOCK:
                    for i in list(TASK_ORDER):
                        tt = TASKS.get(i)
                        if tt and tt["status"] in ("done", "error"):
                            TASKS.pop(i, None)
                            TASK_ORDER.remove(i)
                return self._json({"ok": True})
            if u.path == "/api/ai":
                return self._json(ai_forward(b))
            if u.path == "/api/ai/search":
                return self._json(ai_search(b))
            if u.path == "/api/ai/deep":
                return self._json(ai_deep(b))
            if u.path == "/api/rv/probe":
                return self._json(rv_probe(b))
            if u.path == "/api/rv/sign_demo":
                return self._json(rv_sign_demo(b))
            if u.path == "/api/rv/pb":
                raw = b.get("b64") or ""
                try:
                    data = base64.b64decode(raw)
                except Exception:
                    return self._json({"ok": False, "error": "base64 解不开"})
                if len(data) > 4 * 1024 * 1024:
                    return self._json({"ok": False, "error": "太大了，4MB 封顶"})
                return self._json(pb_parse(data))
            if u.path == "/api/config":
                ck = (b.get("cookie") or "").strip()
                _user_cookie["v"] = ck
                try:
                    cp = os.path.join(BASE, "config.json")
                    old = {}
                    if os.path.exists(cp):
                        old = json.load(open(cp, encoding="utf-8"))
                    old["cookie"] = ck
                    json.dump(old, open(cp, "w", encoding="utf-8"), ensure_ascii=False)
                    return self._json({"ok": True})
                except Exception as e:
                    return self._json({"ok": False, "error": str(e)})
            # ── 更新提醒挂件 ──
            if u.path == "/api/watch/config":
                with WLOCK:
                    if b.get("interval"):
                        WATCH["interval"] = max(30, int(b["interval"]))
                    if b.get("rotate"):
                        WATCH["rotate"] = max(10, min(300, int(b["rotate"])))
                    watch_save()
                return self._json({"ok": True, "interval": WATCH["interval"]})
            if u.path == "/api/watch/add":
                mid = str(b.get("mid") or "").strip()
                if not mid.isdigit():
                    return self._json({"ok": False, "error": "UID 要是数字"})
                with WLOCK:
                    if mid in WATCH["ups"]:
                        WATCH["pinned"].append(mid) if mid not in WATCH["pinned"] else None
                        watch_save()
                        return self._json({"ok": True, "msg": "已经在名单里了，已设为特别关注"})
                    WATCH["ups"][mid] = {"name": "", "face": "", "last_bvid": "", "last_pub": 0,
                                         "last_title": "", "last_check": 0, "new": 0, "src": "manual"}
                    WATCH["pinned"].append(mid)
                    watch_save()
                j = api_get("/x/web-interface/card?mid=" + mid, tries=1)
                c = ((j.get("data") or {}).get("card") or {})
                with WLOCK:
                    WATCH["ups"][mid]["name"] = _txt(c.get("name")) or ("UID " + mid)
                    WATCH["ups"][mid]["face"] = _pic(c.get("face"))
                    watch_save()
                return self._json({"ok": True, "name": WATCH["ups"][mid]["name"]})
            if u.path == "/api/watch/del":
                mid = str(b.get("mid") or "")
                with WLOCK:
                    WATCH["ups"].pop(mid, None)
                    if mid in WATCH["pinned"]:
                        WATCH["pinned"].remove(mid)
                    watch_save()
                return self._json({"ok": True})
            if u.path == "/api/watch/pin":
                mid = str(b.get("mid") or "")
                with WLOCK:
                    if mid in WATCH["pinned"]:
                        WATCH["pinned"].remove(mid)
                    else:
                        WATCH["pinned"].append(mid)
                    watch_save()
                return self._json({"ok": True, "pinned": mid in WATCH["pinned"]})
            if u.path == "/api/watch/refresh":
                threading.Thread(target=lambda: _safe_cycle(), daemon=True).start()
                return self._json({"ok": True, "msg": "已触发一轮检查"})
            if u.path == "/api/watch/sync":
                threading.Thread(target=lambda: _safe_sync(), daemon=True).start()
                return self._json({"ok": True, "msg": "正在同步关注列表"})
        except Exception as e:
            return self._json({"ok": False, "error": str(e)}, 500)
        return self._json({"ok": False, "error": "not found"}, 404)

    IMG_CACHE = {}
    IMG_LOCK = threading.Lock()

    def _img(self, u):
        if not u:
            return self._json({"ok": False}, 400)
        u = urllib.parse.unquote(u)
        if not re.search(r"(hdslb\.com|bilivideo\.com|bilibili\.com)", u):
            return self._json({"ok": False, "error": "域名不在白名单"}, 403)
        with self.IMG_LOCK:
            hit = self.IMG_CACHE.get(u)
        if hit:
            return self._bytes(hit[0], hit[1])
        try:
            b = fetch_bytes(u, referer="https://www.bilibili.com/")
            ct = "image/jpeg"
            if b[:4] == b"\x89PNG":
                ct = "image/png"
            elif b[:4] == b"RIFF":
                ct = "image/webp"
            with self.IMG_LOCK:
                if len(self.IMG_CACHE) > 400:
                    self.IMG_CACHE.clear()
                self.IMG_CACHE[u] = (b, ct)
            return self._bytes(b, ct)
        except Exception as e:
            return self._json({"ok": False, "error": str(e)}, 502)


_dm_cache = {}


# ───────────────────────── 视频压缩（按目标大小 / 画质档位） ─────────────────────────
VIDEO_EXT = (".mp4", ".mkv", ".flv", ".mov", ".webm", ".avi", ".ts", ".m4v")
COMP_OUT = os.path.join(DOWN, "压缩完成")
COMP_LOCK = threading.Lock()
COMP_QUEUE_LOCK = threading.Lock()
COMP_RUNNING = threading.Event()
COMP_TASKS = {}
COMP_ORDER = []
_PROBE_CACHE = {}


def _probe_video(path):
    """用 ffmpeg -i 解析时长/分辨率（自带 ffmpeg 没有 ffprobe），按 文件+大小+时间 缓存"""
    try:
        key = (path, os.path.getsize(path), os.path.getmtime(path))
    except Exception:
        return {"dur": 0.0, "w": 0, "h": 0}
    if key in _PROBE_CACHE:
        return _PROBE_CACHE[key]
    try:
        p = subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", path],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=25)
        txt = p.stderr or ""
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", txt)
        dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else 0.0
        m2 = re.search(r"Video:.*?,\s*(\d{2,5})x(\d{2,5})", txt)
        wh = (int(m2.group(1)), int(m2.group(2))) if m2 else (0, 0)
        r = {"dur": round(dur, 1), "w": wh[0], "h": wh[1]}
    except Exception:
        r = {"dur": 0.0, "w": 0, "h": 0}
    if len(_PROBE_CACHE) > 300:
        _PROBE_CACHE.clear()
    _PROBE_CACHE[key] = r
    return r


def compress_list():
    """列出下载目录里的视频（含体积、时长、分辨率），供勾选压缩"""
    files = []
    for root, dirs, fs in os.walk(DOWN):
        dirs[:] = [d for d in dirs if d != "压缩完成"]
        for f in fs:
            if not f.lower().endswith(VIDEO_EXT):
                continue
            p = os.path.join(root, f)
            try:
                st = os.stat(p)
            except Exception:
                continue
            if st.st_size < 4096:
                continue
            info = _probe_video(p)
            files.append({"path": p, "rel": os.path.relpath(p, DOWN),
                          "name": f, "size": st.st_size, "mtime": st.st_mtime, **info})
    files.sort(key=lambda x: -x["mtime"])
    return {"ok": True, "files": files[:120], "dir": DOWN, "out": COMP_OUT}


def _comp_pub(t):
    return {k: t[k] for k in ("id", "name", "src", "dst", "status", "pct", "speed",
                              "before", "after", "ratio", "stage", "error", "mode", "target_mb")}


def compress_tasks():
    with COMP_LOCK:
        return {"ok": True, "tasks": [_comp_pub(COMP_TASKS[i]) for i in COMP_ORDER if i in COMP_TASKS],
                "running": any(COMP_TASKS[i]["status"] == "running" for i in COMP_TASKS)}


def _comp_worker(t):
    """串行压缩：按目标体积自动算码率，或按画质档位 CRF，实时回报进度"""
    src, dst = t["src"], t["dst"]
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    mode = t["mode"]
    audio_kbps = int(t.get("audio_kbps") or 128)
    dur = float(t.get("dur") or _probe_video(src)["dur"] or 0)
    max_h = int(t.get("max_h") or 1080)
    vf = "scale=-2:min(%d\\,ih)" % max_h
    cmd = [ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error", "-i", src]
    if mode == "size":
        target_mb = float(t.get("target_mb") or 300)
        # 目标总码率 = 目标字节 * 8 / 时长，扣掉音频得到视频码率
        total_kbps = max(160, int(target_mb * 1024 * 8 / max(1.0, dur)))
        v_kbps = max(100, total_kbps - audio_kbps)
        cmd += ["-c:v", "libx264", "-preset", "veryfast",
                "-b:v", "%dk" % v_kbps, "-maxrate", "%dk" % int(v_kbps * 1.15),
                "-bufsize", "%dk" % int(v_kbps * 2), "-vf", vf,
                "-c:a", "aac", "-b:a", "%dk" % audio_kbps, "-movflags", "+faststart"]
        t["stage"] = "目标 %.0f MB · 视频码率 %d kbps" % (target_mb, v_kbps)
    else:
        crf = {"fast": 32, "balanced": 26, "high": 21}.get(t.get("quality") or "balanced", 26)
        cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf),
                "-vf", vf, "-c:a", "aac", "-b:a", "%dk" % audio_kbps,
                "-movflags", "+faststart"]
        t["stage"] = "画质档位 CRF %d · 最高 %dp" % (crf, max_h)
    cmd += ["-progress", "pipe:1", "-nostats", dst]
    t["status"] = "running"
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, encoding="utf-8", errors="replace")
        t["proc"] = p
        for line in p.stdout:
            if t["stop"].is_set():
                p.terminate()
                break
            line = line.strip()
            m = re.match(r"out_time_(?:us|ms)=(\d+)", line)
            if m and dur > 0:
                t["pct"] = min(99.0, round(int(m.group(1)) / 1e6 / dur * 100, 1))
            elif line.startswith("speed="):
                t["speed"] = line.split("=", 1)[1].strip()
            try:
                t["after"] = os.path.getsize(dst)
            except Exception:
                pass
        p.wait(timeout=30)
        err = (p.stderr.read() or "")[-400:] if p.stderr else ""
        if t["stop"].is_set():
            t["status"] = "error"
            t["error"] = "已取消"
            try:
                os.remove(dst)
            except Exception:
                pass
        elif p.returncode != 0 or not os.path.exists(dst) or os.path.getsize(dst) < 4096:
            t["status"] = "error"
            t["error"] = err or ("压缩失败（ffmpeg 退出 %s）" % p.returncode)
            try:
                os.remove(dst)
            except Exception:
                pass
        else:
            before = os.path.getsize(src)
            after = os.path.getsize(dst)
            t["before"], t["after"] = before, after
            t["pct"] = 100.0
            t["ratio"] = round((1 - after / before) * 100, 1) if before else 0
            if not t.get("keep_orig") and after < before:
                try:
                    os.remove(src)
                    t["stage"] = "已替换原文件"
                except Exception:
                    pass
            t["status"] = "done"
            log("压缩完成 %s %.1fMB -> %.1fMB" % (t["name"], before / 1048576, after / 1048576))
    except Exception as e:
        t["status"] = "error"
        t["error"] = str(e)
    finally:
        t["proc"] = None


def _comp_queue():
    try:
        while True:
            with COMP_LOCK:
                nxt = next((i for i in COMP_ORDER if COMP_TASKS[i]["status"] == "queued"), None)
                t = COMP_TASKS[nxt] if nxt else None
            if not t:
                return
            _comp_worker(t)
    finally:
        COMP_RUNNING.clear()


def _ensure_comp_worker():
    with COMP_QUEUE_LOCK:
        if COMP_RUNNING.is_set():
            return
        COMP_RUNNING.set()
        threading.Thread(target=_comp_queue, daemon=True).start()


def compress_start(body):
    files = body.get("files") or []
    if not isinstance(files, list) or not files:
        return {"ok": False, "error": "先勾选要压缩的视频"}
    down_abs = os.path.abspath(DOWN)
    items = []
    for rel in files[:30]:
        p = os.path.abspath(rel if os.path.isabs(rel) else os.path.join(DOWN, rel))
        if not p.startswith(down_abs + os.sep) or not os.path.isfile(p):
            continue
        items.append(p)
    if not items:
        return {"ok": False, "error": "这些文件不在下载目录里"}
    mode = "size" if body.get("mode") == "size" else "quality"
    target_mb = float(body.get("target_mb") or 300)
    if mode == "size" and (target_mb < 1 or target_mb > 20000):
        return {"ok": False, "error": "目标大小填 1 ~ 20000 MB"}
    ids = []
    for src in items:
        tid = uuid.uuid4().hex[:8]
        info = _probe_video(src)
        stem = os.path.splitext(os.path.basename(src))[0]
        dst = os.path.join(COMP_OUT, safe_name(stem, 60) + "_压缩.mp4")
        n = 2
        while os.path.exists(dst):
            dst = os.path.join(COMP_OUT, safe_name(stem, 60) + "_压缩%d.mp4" % n)
            n += 1
        t = {"id": tid, "name": os.path.basename(src), "src": src, "dst": dst,
             "status": "queued", "pct": 0.0, "speed": "", "before": os.path.getsize(src),
             "after": 0, "ratio": 0, "stage": "排队中", "error": "", "mode": mode,
             "target_mb": target_mb if mode == "size" else 0,
             "quality": body.get("quality") or "balanced",
             "max_h": int(body.get("max_h") or 1080),
             "audio_kbps": int(body.get("audio_kbps") or 128),
             "dur": info["dur"], "keep_orig": bool(body.get("keep_orig")),
             "stop": threading.Event(), "proc": None}
        with COMP_LOCK:
            COMP_TASKS[tid] = t
            COMP_ORDER.append(tid)
        ids.append(tid)
    _ensure_comp_worker()
    return {"ok": True, "ids": ids, "count": len(ids)}


def compress_cancel(all_flag=False, tid=""):
    n = 0
    with COMP_LOCK:
        for i in COMP_ORDER:
            t = COMP_TASKS[i]
            if t["status"] in ("running", "queued") and (all_flag or i == tid):
                t["stop"].set()
                if t["status"] == "queued":
                    t["status"] = "error"
                    t["error"] = "已取消"
                n += 1
    return {"ok": True, "n": n}


def api_dm(raw):
    info = api_parse(raw)
    if not info.get("ok"):
        return {"ok": False, "error": info.get("error")}
    key = "%s_%s" % (info["bvid"], info["cid"])
    c = _dm_cache.get(key)
    if c and time.time() - c[0] < 900:
        return c[1]
    r = analyze_danmaku(info["bvid"], info["cid"], info.get("aid"),
                        info.get("duration"), info.get("title"))
    if r.get("ok"):
        r.update({"cover": info.get("cover"), "owner": info.get("owner"),
                  "stat": info.get("stat"), "pubdate": info.get("pubdate"),
                  "desc": (info.get("desc") or "")[:200]})
        _dm_cache[key] = (time.time(), r)
        if len(_dm_cache) > 20:
            for k in list(_dm_cache)[:-20]:
                _dm_cache.pop(k, None)
    return r


def http_post_json(url, payload, timeout=90):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={
        "Content-Type": "application/json", "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def ai_forward(body):
    """转发到免费引擎。实测上游是 reasoning 模型，必须把 reasoning_effort 压到 low，
    否则它会烧光 token 预算、正文返回空。"""
    msgs = body.get("messages") or []
    if not msgs:
        return {"ok": False, "error": "没给提示词"}
    payload = {
        "model": body.get("model") or "openai",
        "messages": msgs,
        "temperature": body.get("temperature", 0.4),
        "stream": False,
        "seed": random.randint(1, 10 ** 9),
        "reasoning_effort": "low",
    }
    try:
        status, txt = http_post_json("https://text.pollinations.ai/openai", payload)
    except Exception as e:
        return {"ok": False, "error": "AI 服务连不上：%s" % e, "retry": True}
    try:
        data = json.loads(txt)
    except Exception:
        return {"ok": False, "error": "AI 返回的不是 JSON", "retry": True, "raw": txt[:300]}
    if isinstance(data.get("code"), str) and data.get("status") == 402:
        return {"ok": False, "error": "免费引擎限流（每 30 秒 1 次），等一会儿自动重试", "retry": True}
    ch = data.get("choices") or []
    if not ch:
        return {"ok": False, "error": "AI 返回空结果", "retry": True}
    msg = ch[0].get("message") or {}
    text = msg.get("content") or ""
    if isinstance(text, list):
        text = "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in text)
    if not str(text).strip():
        # 正文空了就从思考串里捞最后一个 JSON
        rc = msg.get("reasoning_content") or ""
        m = re.findall(r"\{[\s\S]*\}", str(rc))
        if m:
            text = m[-1]
        else:
            return {"ok": False, "error": "AI 这轮没输出正文，重试一次", "retry": True}
    return {"ok": True, "text": text}


def api_cookie_check():
    ck = _user_cookie.get("v") or ""
    if not ck:
        return {"ok": False, "set": False, "error": "还没填 Cookie"}
    if "SESSDATA" not in ck:
        return {"ok": False, "set": True,
                "error": "这段里没有 SESSDATA —— 登录态靠它，缺它等于没登录（F12 → 网络 → nav 请求 → 请求标头里的 cookie 整行）"}
    j = api_get("/x/web-interface/nav", tries=1)
    if j.get("code") != 0:
        return {"ok": False, "set": True, "error": "接口没通：%s" % (j.get("message") or j.get("code"))}
    d = j.get("data") or {}
    if not d.get("isLogin"):
        return {"ok": False, "set": True, "error": "B站说未登录，Cookie 可能过期了"}
    return {"ok": True, "set": True, "uname": d.get("uname"), "mid": d.get("mid"),
            "level": ((d.get("level_info") or {}).get("current_level")),
            "vip": ((d.get("vipStatus") or 0) == 1)}


# ═════════════════════ 阶段4 · UP更新提醒挂件 ═════════════════════
# 逆向要点：
# 1. 关注列表 /x/relation/followings（注意不是 web-interface 下那个，那个 404），免签名
# 2. 每个 UP 的最新投稿用 APP 端 cursor 接口（ps=1），稳、不限流
# 3. 关注可能几百个 → 轮转式抽查：每轮查 rotate 个（置顶/手动添加的每轮必查）
# 4. 新 UP 首次入库只记基线不通知，之后查到比基线新的才提醒
WATCH_FILE = os.path.join(BASE, "watch.json")
WLOCK = threading.Lock()
WATCH = {"ups": {}, "pinned": [], "events": [], "interval": 120, "rotate": 100,
         "follow_sync": 0, "next_check": 0, "checked_total": 0}


def watch_load():
    global WATCH
    try:
        with open(WATCH_FILE, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("ups"), dict):
            d.setdefault("pinned", [])
            d.setdefault("events", [])
            d.setdefault("interval", 120)
            d.setdefault("rotate", 100)
            d.setdefault("follow_sync", 0)
            d.setdefault("next_check", 0)
            d.setdefault("checked_total", 0)
            WATCH = d
    except Exception:
        pass


def watch_save():
    try:
        with open(WATCH_FILE, "w", encoding="utf-8") as f:
            json.dump(WATCH, f, ensure_ascii=False)
    except Exception as e:
        log("watch.json 写入失败", e)


def followings_sync():
    """把 B 站关注列表全量同步进监视名单（不动已有的基线）"""
    mids = []
    pn = 1
    while pn <= 20:
        j = api_get("/x/relation/followings?vmid=%s&pn=%d&ps=50"
                    % ((_user_cookie.get("v") and _mid_of_cookie()) or 0, pn), tries=2)
        d = j.get("data") or {}
        lst = d.get("list") or []
        if j.get("code") != 0 or not lst:
            break
        for u in lst:
            mid = str(u.get("mid") or "")
            if not mid:
                continue
            mids.append(mid)
            with WLOCK:
                if mid not in WATCH["ups"]:
                    WATCH["ups"][mid] = {"name": u.get("uname") or "", "face": _pic(u.get("face")),
                                         "last_bvid": "", "last_pub": 0, "last_title": "",
                                         "last_check": 0, "new": 0, "src": "follow"}
        if d.get("total", 0) <= pn * 50:
            break
        pn += 1
        time.sleep(0.45)
    with WLOCK:
        WATCH["follow_sync"] = int(time.time())
        watch_save()
    log("关注同步完成：%d 个" % len(mids))
    return len(mids)


def _mid_of_cookie():
    m = re.search(r"DedeUserID=(\d+)", _user_cookie.get("v") or "")
    return m.group(1) if m else "0"


def watch_cycle():
    """轮转抽查一轮，返回本轮检查数。
    注意：关注列表几百个 UP 时，这个轮询会把 B 站的调用配额吃光，
    搜索接口就会返回 v_voucher（空结果）—— 所以用户正在操作时先让路。"""
    if time.time() - _user_touch["t"] < 25:
        with WLOCK:
            WATCH["next_check"] = int(time.time()) + 15
        return 0
    now = int(time.time())
    with WLOCK:
        pinned = [m for m in WATCH["pinned"] if m in WATCH["ups"]]
        rest = [m for m in WATCH["ups"] if m not in WATCH["pinned"]]
        rest.sort(key=lambda m: WATCH["ups"][m].get("last_check") or 0)
        targets = pinned + rest[:WATCH.get("rotate", 100)]
    n = 0
    for mid in targets:
        if time.time() - _user_touch["t"] < 8:      # 用户开始操作了，立刻停
            break
        j = app_get("/x/v2/space/archive/cursor",
                    {"vmid": mid, "ps": 1, "order": "pubdate", "mobi_app": "android"}, tries=1)
        with WLOCK:
            up = WATCH["ups"].get(mid)
        if not up:
            continue
        with WLOCK:
            up["last_check"] = now
        if j.get("code") != 0:
            if j.get("code") in (-412, -509, -799):     # 被限流，别继续撞
                time.sleep(8)
                break
            time.sleep(0.3)
            continue
        d = j.get("data") or {}
        it = (d.get("item") or [{}])[0]
        bv, title = it.get("bvid") or "", _txt(it.get("title"))
        pub = int(it.get("ctime") or 0)
        with WLOCK:
            if not up.get("last_bvid"):            # 基线
                up["last_bvid"], up["last_pub"], up["last_title"] = bv, pub, title
            elif bv and bv != up["last_bvid"] and pub > up.get("last_pub", 0):
                up["last_bvid"], up["last_pub"], up["last_title"] = bv, pub, title
                up["new"] = int(up.get("new") or 0) + 1
                WATCH["events"].insert(0, {
                    "bvid": bv, "title": title, "mid": mid, "author": up.get("name") or "",
                    "face": up.get("face") or "", "pic": _pic(it.get("cover")),
                    "pub": pub, "dur": int(it.get("duration") or 0), "ts": now})
                WATCH["events"] = WATCH["events"][:120]
                log("新投稿：%s - %s" % (up.get("name"), title))
        time.sleep(0.28)
        n += 1
    with WLOCK:
        WATCH["checked_total"] = WATCH.get("checked_total", 0) + n
        WATCH["next_check"] = int(time.time()) + WATCH.get("interval", 120)
        watch_save()
    return n


def watch_thread():
    time.sleep(4)
    if not WATCH.get("ups"):
        try:
            followings_sync()
        except Exception as e:
            log("首次关注同步失败", e)
    while True:
        try:
            watch_cycle()
        except Exception as e:
            log("watch 轮询异常", e)
        time.sleep(max(30, WATCH.get("interval", 120)))


def watch_state():
    with WLOCK:
        ups = {m: dict(v) for m, v in WATCH["ups"].items()}
        return {"ok": True,
                "ups": ups,
                "events": WATCH["events"][:80],
                "pinned": WATCH["pinned"],
                "interval": WATCH["interval"],
                "rotate": WATCH["rotate"],
                "next_check": WATCH["next_check"],
                "follow_sync": WATCH["follow_sync"],
                "count": len(WATCH["ups"]),
                "login": bool(_user_cookie.get("v"))}


def _safe_cycle():
    try:
        watch_cycle()
    except Exception as e:
        log("手动轮询失败", e)


def _safe_sync():
    try:
        followings_sync()
    except Exception as e:
        log("手动同步失败", e)


# ───────────────────────── HTTP ─────────────────────────
# ═══════════════════════════ 逆向工作台 ═══════════════════════════
# 这一块是把"手工逆向"变成"看得见"的东西：
#   wbi 签名     —— B站网页端 2023 年后的风控参数 w_rid/wts，算法拆解全流程可视化
#   appkey 签名  —— APP 端 md5(sorted(params)+appsec)
#   任意接口探测 —— 自动补签名、带 Cookie、原样返回
#   protobuf     —— 手搓 wire format 解析，把 seg.so 弹幕的二进制拆成字段树

# wbi 的字符重排表（从 B站 js 里扒出来的 64 个索引，固定不变）
WBI_TAB = [46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5, 49,
           33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16, 24, 55, 40, 61,
           26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36,
           20, 34, 44, 52]

_wbi = {"t": 0.0, "img": "", "sub": "", "mixin": ""}
_wbi_lock = threading.Lock()


def rv_hdr(cookie=True, referer=REFERER, origin="https://www.bilibili.com"):
    """和 hdr() 的唯一区别：多一个 Origin。这几个接口少 Origin 就直接 412。"""
    h = {"User-Agent": UA, "Referer": referer,
         "Accept": "application/json, text/plain, */*",
         "Accept-Language": "zh-CN,zh;q=0.9"}
    if origin:
        h["Origin"] = origin
    if cookie and _user_cookie.get("v"):
        h["Cookie"] = _user_cookie["v"]
    return h


def wbi_keys(force=False):
    """从 nav 接口拿 img_key/sub_key，算出 mixin_key（缓存 10 分钟）。"""
    with _wbi_lock:
        if not force and _wbi["mixin"] and time.time() - _wbi["t"] < 600:
            return dict(_wbi)
    j = api_get("/x/web-interface/nav", tries=2)
    wi = ((j.get("data") or {}).get("wbi_img") or {})
    if not wi:
        raise RuntimeError("nav 没返回 wbi_img：%s" % j.get("message"))
    img = wi["img_url"].rsplit("/", 1)[-1].split(".")[0]
    sub = wi["sub_url"].rsplit("/", 1)[-1].split(".")[0]
    orig = img + sub
    mixin = "".join(orig[i] for i in WBI_TAB)[:32]
    with _wbi_lock:
        _wbi.update({"t": time.time(), "img": img, "sub": sub, "mixin": mixin})
    return dict(_wbi)


def _clean_val(v):
    """B站 js 里会过滤掉 !'()* 这几个字符，不过滤签名就对不上。"""
    return "".join(ch for ch in str(v) if ch not in "!'()*")


def wbi_sign(params, wts=None):
    """返回 (querystring_with_w_rid, steps)。steps 是给前端演示用的全过程。"""
    k = wbi_keys()
    wts = int(wts or time.time())
    p = dict(params)
    p["wts"] = wts
    pairs = sorted((str(a), _clean_val(b)) for a, b in p.items())
    qs = urllib.parse.urlencode(pairs)
    to_md5 = qs + k["mixin"]
    rid = hashlib.md5(to_md5.encode()).hexdigest()
    steps = {
        "algo": "wbi",
        "img_key": k["img"],
        "sub_key": k["sub"],
        "orig": k["img"] + k["sub"],
        "tab": WBI_TAB,
        "mixin_key": k["mixin"],
        "params_sorted": [[a, b] for a, b in pairs],
        "wts": wts,
        "querystring": qs,
        "to_md5": to_md5,
        "w_rid": rid,
        "final": qs + "&w_rid=" + rid,
    }
    return steps["final"], steps


def app_sign(params, wts=None):
    """APP 端签名：md5(sorted_params_querystring + appsec)，返回 (query, steps)。"""
    wts = int(wts or time.time())
    p = dict(params)
    p["appkey"] = APPKEY
    p["ts"] = str(wts)
    pairs = sorted((str(a), str(b)) for a, b in p.items())
    qs = urllib.parse.urlencode(pairs)
    sign = hashlib.md5((qs + APPSEC).encode()).hexdigest()
    return qs + "&sign=" + sign, {
        "algo": "appkey", "appkey": APPKEY, "appsec": APPSEC,
        "params_sorted": [[a, b] for a, b in pairs], "ts": wts,
        "querystring": qs, "to_md5": qs + APPSEC, "sign": sign,
        "final": qs + "&sign=" + sign,
    }


def rv_probe(payload):
    """任意接口探测：补签名 → 发请求 → 原样返回（含全过程）"""
    raw_url = (payload.get("url") or "").strip()
    if not raw_url:
        return {"ok": False, "error": "先填个接口地址"}
    params = payload.get("params") or {}
    if not isinstance(params, dict):
        params = {}
    mode = (payload.get("mode") or "auto").lower()
    use_cookie = payload.get("cookie", True)

    if raw_url.startswith("http"):
        u = urllib.parse.urlsplit(raw_url)
        host, path = u.netloc, u.path
        # URL 里自带的 query 也并进参数表，方便统一看签名过程
        for a, b in urllib.parse.parse_qsl(u.query):
            params.setdefault(a, b)
    else:
        host = "app.bilibili.com" if "app.bilibili.com" in raw_url else "api.bilibili.com"
        path = raw_url.split("?")[0]
        if "?" in raw_url:
            for a, b in urllib.parse.parse_qsl(raw_url.split("?", 1)[1]):
                params.setdefault(a, b)

    if mode == "auto":
        if "/wbi/" in path:
            mode = "wbi"
        elif host.startswith("app."):
            mode = "appkey"
        else:
            mode = "none"

    steps = None
    try:
        if mode == "wbi":
            qs, steps = wbi_sign(params)
        elif mode == "appkey":
            qs, steps = app_sign(params)
        else:
            qs = urllib.parse.urlencode(sorted((str(a), str(b)) for a, b in params.items()))
    except Exception as e:
        return {"ok": False, "error": "算签名失败：%s" % e}

    if not host.startswith(("api.bilibili.com", "app.bilibili.com", "api.live.bilibili.com")):
        return {"ok": False, "error": "只允许 api/app/api.live 三个 B站域名，别拿它当通用爬虫用"}
    full = "https://%s%s%s" % (host, path, ("?" + qs) if qs else "")

    h = rv_hdr(cookie=use_cookie,
               referer="https://app.bilibili.com/" if host.startswith("app.") else REFERER,
               origin=None if host.startswith("app.") else "https://www.bilibili.com")
    if host.startswith("app."):
        h["User-Agent"] = "Mozilla/5.0 BiliDroid/7.38.0 (bbcallen@gmail.com) os/android build/7380100"
    t0 = time.time()
    try:
        with urllib.request.urlopen(urllib.request.Request(full, headers=h), timeout=25) as r:
            body = r.read()
            status = r.status
            ctype = r.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        body = e.read()
        status = e.code
        ctype = e.headers.get("Content-Type", "")
    except Exception as e:
        return {"ok": False, "error": "请求失败：%s" % e, "final_url": full, "steps": steps}
    ms = int((time.time() - t0) * 1000)

    out = {"ok": True, "status": status, "ms": ms, "bytes": len(body), "ctype": ctype,
           "final_url": full, "steps": steps, "mode": mode}
    try:
        out["json"] = json.loads(body.decode("utf-8", "replace"))
    except Exception:
        out["binary"] = True
        out["hex_head"] = body[:64].hex()
        try:
            out["text"] = body.decode("utf-8", "replace")[:20000]
        except Exception:
            out["text"] = ""
    return out


# ── 通用 protobuf 解析（逆向用：把二进制拆成字段树） ──
def _pb_varint(b, i):
    r = 0
    s = 0
    while i < len(b):
        c = b[i]
        i += 1
        r |= (c & 0x7f) << s
        if not c & 0x80:
            return r, i
        s += 7
        if s > 63:
            raise ValueError("varint 溢出")
    raise ValueError("数据提前结束")


def _pb_fields(b, strict=True):
    i = 0
    out = []
    while i < len(b):
        try:
            key, i = _pb_varint(b, i)
        except Exception:
            if strict:
                raise
            break
        fno, wt = key >> 3, key & 7
        if fno == 0 or fno > 500000:
            if strict:
                raise ValueError("字段号异常")
            break
        if wt == 0:
            v, i = _pb_varint(b, i)
            out.append((fno, 0, v))
        elif wt == 1:
            if i + 8 > len(b):
                if strict:
                    raise ValueError("截断")
                break
            out.append((fno, 1, b[i:i + 8].hex()))
            i += 8
        elif wt == 2:
            ln, i = _pb_varint(b, i)
            if i + ln > len(b):
                if strict:
                    raise ValueError("截断")
                break
            out.append((fno, 2, b[i:i + ln]))
            i += ln
        elif wt == 5:
            if i + 4 > len(b):
                if strict:
                    raise ValueError("截断")
                break
            out.append((fno, 5, b[i:i + 4].hex()))
            i += 4
        else:
            if strict:
                raise ValueError("未知 wire type %d" % wt)
            break
    return out


def _pb_node(chunk, depth):
    if depth > 6:
        return {"t": "bytes", "len": len(chunk)}
    if not chunk:
        return {"t": "str", "v": ""}
    try:
        txt = chunk.decode("utf-8")
        if txt and all(ord(c) >= 32 or c in "\n\r\t" for c in txt):
            return {"t": "str", "v": txt}
    except Exception:
        pass
    try:
        fs = _pb_fields(chunk, strict=False)
        if fs:
            return {"t": "msg", "f": [{"no": f, "wt": w,
                                       "val": _pb_node(v, depth + 1) if w == 2 else v}
                                      for f, w, v in fs]}
    except Exception:
        pass
    return {"t": "bytes", "len": len(chunk), "hex": chunk[:48].hex()}


def pb_parse(data):
    if not data:
        return {"ok": False, "error": "空的"}
    truncated = False
    try:
        fs = _pb_fields(data, strict=True)
    except Exception:
        try:
            fs = _pb_fields(data, strict=False)
            truncated = True
        except Exception as e:
            return {"ok": False, "error": "不是合法的 protobuf：%s" % e}
    if not fs:
        return {"ok": False, "error": "一个字段都拆不出来"}
    return {"ok": True, "fields": len(fs), "bytes": len(data), "truncated": truncated,
            "tree": [{"no": f, "wt": w, "val": _pb_node(v, 1) if w == 2 else v}
                     for f, w, v in fs]}


# ── 导出类接口 ──
def rv_subtitles(bvid):
    v = api_get("/x/web-interface/view?bvid=" + bvid, tries=2)
    d = v.get("data") or {}
    cid = d.get("cid")
    if not cid:
        return {"ok": False, "error": v.get("message") or "拿不到 cid"}
    p = {"bvid": bvid, "cid": str(cid)}
    try:
        qs, _ = wbi_sign(p)
    except Exception:
        qs = urllib.parse.urlencode(p)
    u = "https://api.bilibili.com/x/player/wbi/v2?" + qs
    try:
        with urllib.request.urlopen(urllib.request.Request(u, headers=rv_hdr()), timeout=20) as r:
            j = json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:
        return {"ok": False, "error": str(e)}
    subs = ((j.get("data") or {}).get("subtitle") or {}).get("subtitles") or []
    return {"ok": True, "bvid": bvid, "cid": cid, "title": d.get("title"),
            "items": [{"lan": s.get("lan"), "lan_doc": s.get("lan_doc"),
                       "url": ("https:" + s["subtitle_url"]) if s.get("subtitle_url", "").startswith("//") else s.get("subtitle_url"),
                       "ai": s.get("ai_type")} for s in subs]}


def rv_srt(bvid, lan):
    r = rv_subtitles(bvid)
    if not r.get("ok"):
        return r
    pick = None
    for s in r["items"]:
        if s["lan"] == lan:
            pick = s
            break
    if not pick:
        return {"ok": False, "error": "这个视频没有 %s 字幕" % lan}
    try:
        raw = fetch_bytes(pick["url"], referer="https://www.bilibili.com/")
        j = json.loads(raw.decode("utf-8", "replace"))
    except Exception as e:
        return {"ok": False, "error": "字幕下载失败：%s" % e}
    body = j.get("body") or []

    def ts(sec):
        ms = int(round(float(sec) * 1000))
        h, ms = divmod(ms, 3600000)
        m, ms = divmod(ms, 60000)
        s, ms = divmod(ms, 1000)
        return "%02d:%02d:%02d,%03d" % (h, m, s, ms)

    lines = []
    for i, x in enumerate(body, 1):
        lines.append("%d\n%s --> %s\n%s\n" % (i, ts(x.get("from", 0)), ts(x.get("to", 0)),
                                              x.get("content", "")))
    return {"ok": True, "title": r.get("title"), "count": len(body),
            "srt": "\n".join(lines)}


def rv_favs(mid):
    j = api_get("/x/v3/fav/folder/created/list-all?up_mid=%s" % mid, tries=2)
    lst = (j.get("data") or {}).get("list") or []
    return {"ok": True, "items": [{"id": f.get("id"), "title": f.get("title"),
                                   "count": f.get("media_count")} for f in lst]}


def rv_fav_items(media_id, pn=1, ps=20):
    j = api_get("/x/v3/fav/resource/list?media_id=%s&pn=%d&ps=%d&platform=web&order=mtime"
                % (media_id, int(pn), int(ps)), tries=2)
    d = j.get("data") or {}
    med = d.get("medias") or []
    return {"ok": j.get("code") == 0,
            "info": {"title": (d.get("info") or {}).get("title"),
                     "count": (d.get("info") or {}).get("media_count")},
            "has_more": d.get("has_more"),
            "items": [{"bvid": m.get("bvid"), "title": m.get("title"),
                       "upper": (m.get("upper") or {}).get("name"),
                       "dur": m.get("duration"), "pub": m.get("pubtime"),
                       "fav": m.get("fav_time")} for m in med if m.get("type") == 2]}


def rv_history(ps=30):
    j = api_get("/x/web-interface/history/cursor?ps=%d&type=archive" % int(ps), tries=2)
    d = j.get("data") or {}
    lst = d.get("list") or []
    return {"ok": j.get("code") == 0,
            "items": [{"title": x.get("title"), "author": x.get("author_name"),
                       "bvid": x.get("history", {}).get("bvid"),
                       "progress": x.get("progress"), "dur": x.get("duration"),
                       "view_at": x.get("view_at")} for x in lst]}


def rv_toview():
    j = api_get("/x/v2/history/toview", tries=2)
    d = j.get("data") or {}
    lst = d.get("list") or []
    return {"ok": j.get("code") == 0, "count": d.get("count"),
            "items": [{"title": x.get("title"), "author": (x.get("owner") or {}).get("name"),
                       "bvid": x.get("bvid"), "dur": x.get("duration"),
                       "progress": x.get("progress")} for x in lst]}


def rv_sign_demo(payload):
    """签名实验室用：不真发请求，只把算法每一步的真实结果算出来给前端展示。"""
    mode = (payload.get("mode") or "wbi").lower()
    params = payload.get("params") or {}
    if not isinstance(params, dict):
        params = {}
    try:
        if mode == "appkey":
            _, steps = app_sign(params)
        else:
            _, steps = wbi_sign(params)
    except Exception as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "steps": steps}


def rv_pb_demo(bvid, seg=1):
    """抓一段真实弹幕二进制，拆成字段树给前端看。只拆前 1.2KB，不然树太大。"""
    v = api_get("/x/web-interface/view?bvid=" + bvid, tries=2)
    d = v.get("data") or {}
    cid, aid = d.get("cid"), d.get("aid")
    if not cid:
        return {"ok": False, "error": v.get("message") or "拿不到 cid"}
    u = ("https://api.bilibili.com/x/v2/dm/web/seg.so?type=1&oid=%s&pid=%s&segment_index=%d"
         % (cid, aid, int(seg)))
    try:
        raw = fetch_bytes(u, referer=REFERER)
    except Exception as e:
        return {"ok": False, "error": "抓弹幕失败：%s" % e}
    if not raw or raw[:1] in (b"{", b"<"):
        return {"ok": False, "error": "这个视频这段没弹幕"}
    head = raw[:1200]
    r = pb_parse(head)
    if not r.get("ok"):
        r.update({"bvid": bvid, "cid": cid, "bytes": len(raw)})
        return r
    r.update({"bvid": bvid, "cid": cid, "aid": aid, "seg": int(seg),
              "bytes": len(raw), "shown": len(head),
              "b64_head": base64.b64encode(head).decode(),
              "title": d.get("title")})
    return r


# ══════════════════════════════════════════════════════════════════
# AI 语义搜索：一句人话 → 检索式 → 多路合并去重 → 质量重排
# 本地引擎零网络依赖（断网也能解析），LLM 只做可选的「深度解读」
# ══════════════════════════════════════════════════════════════════

# 口语填充词：先说「我想找一下」这种，再拆真正的主题
# 注意顺序由长到短匹配，所以「我想搜索」必须排在「我想搜」前面，否则会剩一个「索」字
_AI_FILL = [
    "我想搜索一下", "帮我搜索一下", "我想搜索", "帮我搜索", "我想搜一下", "帮我搜一下",
    "我想找一下", "帮我找一下", "我想看看", "帮我看看", "能不能帮我", "可不可以",
    "我想找", "我想看", "我想学", "我想搜", "我要找", "我要学", "我要搜",
    "想找个", "想找点", "想学点", "想看点", "想搜点", "有没有", "有什么", "什么好",
    "点什么", "推荐点", "来个", "给我找", "给我", "帮我", "我想", "我要", "麻烦",
    "请问", "搜索一下", "搜索", "搜一下", "搜搜", "找一下", "找找", "找点",
    "看一下", "看看", "推荐一下", "推荐", "一些", "一点", "那种", "这种", "哪些",
    "相关的", "关于", "那个", "然后", "就是", "好的", "用来", "可以", "能用",
    "视频", "内容", "东西", "来点",
]
_AI_FILL_RE = re.compile("|".join(re.escape(x) for x in sorted(_AI_FILL, key=len, reverse=True)))
# 语法连接词直接当分隔符用（中文没空格，不切就整句变成一个词）
_AI_SEP_RE = re.compile(r"[的得和与及用或者]")
# 切完可能剩下的单字动词
_AI_ORPHAN = set("搜找看学买听玩弄搞要做想点个把给让这那")

# 这些词只说明「想学」，不算主题 —— 全是它们的时候必须反问
AI_GENERIC = {"教程", "课程", "教学", "学习", "技巧", "方法", "入门", "怎么", "如何",
              "知识", "资料", "讲解", "学会", "基础", "视频", "东西"}

AI_CN = {
    "free": "免费", "effective": "要效果", "beginner": "零基础", "advanced": "进阶",
    "fast": "求快", "system": "求系统", "fresh": "要最新", "review": "求测评",
    "pitfall": "避坑", "howto": "学做法",
}

# (键, 正则, 检索词 / 加分正则 / 拉黑正则)
# boost 只在标题命中时加分；pen 是「假装免费实际卖课」这类噪音
AI_MODS = [
    ("free", r"免费|白嫖|不花钱|零成本|0成本|不要钱|开源",
     {"q": "免费", "boost": [r"免费", r"开源", r"无需付费", r"白嫖"],
      "pen": [r"付费课程", r"课程咨询", r"加微信", r"加V", r"vx", r"训练营", r"限时优惠", r"报名"]}),
    ("effective", r"有效果|效果好|有用|干货|实用|靠谱|亲测|实测|真实",
     {"q": "干货", "boost": [r"干货", r"保姆", r"实测", r"亲测", r"避坑", r"原理", r"科学", r"完整版"],
      "pen": [r"震惊", r"必看", r"速看", r"智商税", r"割韭菜"]}),
    ("beginner", r"新手|零基础|入门|小白|从零|不会",
     {"q": "零基础", "boost": [r"新手", r"零基础", r"入门", r"小白", r"从零", r"第一课", r"保姆"], "pen": []}),
    ("advanced", r"进阶|高级|深入|底层|原理",
     {"q": "进阶", "boost": [r"进阶", r"深入", r"原理", r"源码", r"底层", r"高级"], "pen": []}),
    ("fast", r"速成|快速|几分钟|最短|马上|立刻|碎片",
     {"q": "速成", "boost": [r"速成", r"分钟", r"快速", r"一口气"], "pen": []}),
    ("system", r"系统|完整|全套|合集|系列|从入门到",
     {"q": "系统教程", "boost": [r"系统", r"完整", r"全套", r"合集", r"系列", r"从零到"], "pen": []}),
    ("fresh", r"最新|最近|新版|今年|2026|2025|2024",
     {"q": "2025", "boost": [r"2025", r"2026", r"最新"], "pen": []}),
    ("review", r"测评|评测|对比|哪个好|值不值",
     {"q": "测评", "boost": [r"测评", r"评测", r"对比", r"实测", r"横评"], "pen": []}),
    ("pitfall", r"避坑|踩坑|翻车|误区|别再|劝退",
     {"q": "避坑", "boost": [r"避坑", r"踩坑", r"误区", r"别再", r"劝退"], "pen": []}),
    ("howto", r"教程|怎么|如何|怎样|教学|学会|学习",
     {"q": "教程", "boost": [], "pen": []}),
]
AI_SPEC = {k: spec for k, _rx, spec in AI_MODS}
AI_RX = [(k, re.compile(rx)) for k, rx, _s in AI_MODS]
AI_LEVEL = {"beginner": "零基础", "advanced": "进阶"}

_AI_PUNC = re.compile(r"[，,。.！!？?、;；:：\"'“”‘’（）()\[\]【】~…]+")


def ai_parse(raw):
    """把口语拆成 (主题词, 修饰意图)。纯本地，毫秒级。"""
    raw0 = (raw or "").strip()
    if not raw0:
        return {"raw": "", "tokens": [], "core": [], "mods": [], "learn": False, "conf": 0.0}
    s = _AI_PUNC.sub(" ", raw0)
    s = _AI_FILL_RE.sub(" ", s)
    s = _AI_SEP_RE.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip()
    mods = []
    for k, rx in AI_RX:
        if rx.search(raw0):
            mods.append(k)
            s = rx.sub(" ", s)          # 修饰词从主题里剔掉，但会进检索式
    s = _AI_PUNC.sub(" ", s)
    toks = []
    for t in s.split():
        t = t.strip()
        if len(t) > 2:                  # 「了解」「好的」这种两字词不动，免得砍成「解」
            t = re.sub(r"[的了吗呢啊吧呀嘛哦呗]+$", "", t)
        if not t or t in ("的", "了", "吗", "呢", "啊", "吧", "呀", "嘛", "哦", "呗"):
            continue
        if len(t) == 1 and t in _AI_ORPHAN:
            continue
        toks.append(t)
    core = [t for t in toks if t not in AI_GENERIC][:4]   # 主题词最多 4 个，多了搜不准
    learn = "howto" in mods
    conf = 0.0
    if core:
        conf += 0.45
    if len("".join(core)) >= 2:
        conf += 0.15
    if learn:
        conf += 0.15
    conf += min(0.25, 0.1 * len([m for m in mods if m != "howto"]))
    if not core:
        conf = 0.1
    return {"raw": raw0, "clean": s.strip(), "tokens": toks, "core": core,
            "mods": mods, "learn": learn, "conf": round(min(1.0, conf), 2)}


def ai_build_plan(raw, answers=None):
    answers = answers or {}
    p = ai_parse(raw)
    mods = list(p["mods"])
    core = list(p["core"])
    if answers.get("topic"):
        t = str(answers["topic"]).strip()
        if t:
            core = [t]
    lv = answers.get("level")
    if lv in AI_LEVEL and lv not in mods:
        mods.append(lv)
    if str(answers.get("fresh") or "") == "1" and "fresh" not in mods:
        mods.append("fresh")

    topic = " ".join(core).strip()
    queries = []
    if topic:
        first = topic + (" 教程" if ("howto" in mods or p["learn"]) else "")
        queries.append(first)
        for k in ("beginner", "advanced", "effective", "free", "system",
                  "pitfall", "review", "fresh", "fast"):
            if k in mods:
                alt = topic + " " + AI_SPEC[k]["q"]
                if alt not in queries:
                    queries.append(alt)
                break                    # 只加一路变体，2 次请求封顶
    order = "totalrank"
    if "fresh" in mods:
        order = "pubdate"
    elif "fast" in mods:
        order = "click"
    duration = "1" if "fast" in mods else ""
    boost, pen = [], []
    for k in mods:
        boost += AI_SPEC[k].get("boost", [])
        pen += AI_SPEC[k].get("pen", [])
    return {"raw": raw, "topic": topic, "core": core, "mods": mods, "learn": p["learn"],
            "conf": p["conf"], "queries": queries[:2], "order": order, "duration": duration,
            "boost": boost, "pen": pen, "flags_cn": [AI_CN.get(k, k) for k in mods if k != "howto"]}


def ai_public(plan):
    return {"topic": plan["topic"], "flags": plan["flags_cn"], "queries": plan["queries"],
            "order": {"pubdate": "最新发布", "click": "播放最多"}.get(plan["order"], "综合排序"),
            "conf": plan["conf"]}


def ai_clarify(plan, answered, asked=0, force=False):
    """信息不够就反问你。主题是硬门槛；其余最多追问一轮，避免烦人。"""
    qs = []
    if not plan["core"]:
        return [{"id": "topic", "q": "这句我只听到「想学点东西」，能说个具体方向吗？",
                 "options": [{"label": "健身 / 减脂", "value": "健身"},
                             {"label": "视频剪辑", "value": "剪辑"},
                             {"label": "编程入门", "value": "编程"},
                             {"label": "英语学习", "value": "英语"}]}]
    if asked >= 1 and not force:
        return []
    if force or plan["conf"] < 0.55:
        if not ({"beginner", "advanced"} & set(plan["mods"])):
            qs.append({"id": "level", "q": "你现在的水平在哪一档？这个会直接改变排序结果",
                       "options": [{"label": "零基础，从零学起", "value": "beginner"},
                                   {"label": "有点基础，想进阶", "value": "advanced"},
                                   {"label": "不限，看综合最好的", "value": "any"}]})
    if force and len(qs) < 2:
        qs.append({"id": "fresh", "q": "要不要只看最近发的？太老的教程可能已经过期了",
                   "options": [{"label": "只看最近一年的", "value": "1"},
                               {"label": "不限时间", "value": "0"}]})
    return qs


def rv_json(url, referer="https://search.bilibili.com/", timeout=20):
    host = urllib.parse.urlsplit(url).netloc
    h = rv_hdr(cookie=True, referer=referer,
               origin="https://search.bilibili.com" if "search" in referer else None)
    if host.startswith("app."):
        h["User-Agent"] = "Mozilla/5.0 BiliDroid/7.38.0 (bbcallen@gmail.com) os/android build/7380100"
    with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def ai_bili_search(kw, page=1, order="totalrank", duration=""):
    """走 wbi 签名版搜索，失败自动回退到无签名版。
    坑：被风控时 B 站会返回 code=0 但 data 里只有一个 v_voucher，
    result 是空的 —— 不识别这个就会显示「一条也没搜到」，很误导。"""
    kw = (kw or "").strip()
    if not kw:
        return {"ok": False, "error": "空检索式"}
    params = {"search_type": "video", "keyword": kw, "page": int(page)}
    if order and order != "totalrank":
        params["order"] = order
    if duration:
        params["duration"] = duration
    last = ""
    blocked = False

    def read(j):
        d = j.get("data") or {}
        return (d.get("result") or []), bool(d.get("v_voucher")), d

    for attempt in range(2):
        try:
            qs, _ = wbi_sign(params)
            j = rv_json("https://api.bilibili.com/x/web-interface/wbi/search/type?" + qs)
            if j.get("code") == 0:
                items, voucher, d = read(j)
                if items:
                    return {"ok": True, "items": items, "total": d.get("numResults"), "signed": True}
                if voucher:
                    blocked = True
                last = "返回空结果"
            else:
                last = j.get("message") or ("code=%s" % j.get("code"))
                if j.get("code") in (-412, -509, -799):
                    blocked = True
        except Exception as e:
            last = str(e)
        if attempt == 0:
            time.sleep(1.2)
            try:
                wbi_keys(force=True)      # 密钥可能过期，换一把再试
            except Exception:
                pass
    try:
        qs2 = urllib.parse.urlencode(sorted((str(a), str(b)) for a, b in params.items()))
        j = rv_json("https://api.bilibili.com/x/web-interface/search/type?" + qs2)
        if j.get("code") == 0:
            items, voucher, d = read(j)
            if items:
                return {"ok": True, "items": items, "total": d.get("numResults"), "signed": False}
            if voucher:
                blocked = True
        last = j.get("message") or last
    except Exception as e:
        last = str(e)
    if blocked:
        return {"ok": False, "error": "B站把搜索限流了（返回的是验证凭证，不是结果），歇 30 秒再搜；挂件轮询已经自动让路"}
    return {"ok": False, "error": "搜索接口没通：%s" % last}


def ai_card(v):
    play = int(v.get("play") or 0)
    return {"bvid": v.get("bvid") or "", "title": _txt(v.get("title")),
            "pic": _pic(v.get("pic")), "author": _txt(v.get("author")),
            "mid": v.get("mid") or 0, "play": play,
            "like": int(v.get("like") or 0), "fav": int(v.get("favorites") or 0),
            "coin": int(v.get("coin") or 0), "dm": int(v.get("video_review") or 0),
            "review": int(v.get("review") or 0), "dur": _sec(v.get("duration")),
            "pub": int(v.get("pubdate") or 0), "desc": _txt(v.get("description"))[:170],
            "tname": v.get("typename") or v.get("tname") or ""}


def _wnum(n):
    n = int(n or 0)
    if n >= 100000000:
        return "%.1f 亿" % (n / 100000000.0)
    if n >= 10000:
        return "%.1f 万" % (n / 10000.0)
    return str(n)


def ai_score(c, plan):
    """相关性 + 热度 + 互动质量 + 时长匹配 + 修饰词命中 - 噪音。返回 (分, 理由[])"""
    s = 0.0
    title = c["title"].lower()
    words = set()
    for t in plan["core"]:
        if t:
            words.add(t.lower())
            for w in re.findall(r"[a-z0-9]+", t.lower()):
                words.add(w)
    if words:
        hit = sum(1 for w in words if w in title)
        s += 24 * min(1.0, hit / float(len(words)))
    s += 24 * min(1.0, math.log10(c["play"] + 1) / 6.2)
    like = c["like"] or (c["fav"] * 4)
    lr = (like / float(c["play"])) if c["play"] >= 300 else 0.0
    fr = (c["fav"] / float(c["play"])) if c["play"] >= 300 else 0.0
    s += 14 * min(1.0, lr / 0.08)
    s += 8 * min(1.0, fr / 0.04)
    dur = c["dur"]
    if "fast" in plan["mods"]:
        s += 10 * (1.0 if 60 <= dur <= 600 else 0.4)
    elif "system" in plan["mods"]:
        s += 10 * (1.0 if dur >= 1200 else 0.4)
    else:
        s += 10 * (1.0 if 240 <= dur <= 2400 else 0.5)
    if "fresh" in plan["mods"]:
        age = ((time.time() - c["pub"]) / 86400.0) if c["pub"] else 9999.0
        s += 10 * max(0.0, 1 - age / 400.0)
    for rx in plan["boost"]:
        if re.search(rx, c["title"]):
            s += 3.5
    for rx in plan["pen"]:
        if re.search(rx, c["title"]):
            s -= 14
    # 想「学」的时候，测评/开箱/辣评这种娱乐向内容要往后放
    if plan["learn"]:
        if re.search(r"教程|教学|讲解|方法|原理|动作|计划|入门|从零|课|训练|跟练|保姆|步骤", c["title"]):
            s += 5
        elif re.search(r"测评|推荐|开箱|vlog|探店|辣评|打分|排行|盘点|直播回放|吃播|吐槽", c["title"]):
            s -= 9
    if dur and dur < 90:
        s -= 7
    if c["title"].count("！") + c["title"].count("!") >= 2:
        s -= 3

    why = []
    if c["play"] >= 10000:
        why.append("播放 " + _wnum(c["play"]))
    if lr >= 0.05:
        why.append("点赞率 %.1f%%" % (lr * 100))
    if fr >= 0.02:
        why.append("收藏率 %.1f%%" % (fr * 100))
    if 600 <= dur <= 3600:
        why.append("%d 分钟，够完整" % int(round(dur / 60.0)))
    if c["pub"]:
        days = int((time.time() - c["pub"]) / 86400.0)
        if 0 <= days < 120:
            why.append(("今天发的" if days == 0 else "%d 天前发布" % days))
    for rx in plan["boost"]:
        m = re.search(rx, c["title"])
        if m:
            why.append("命中「%s」" % m.group(0))
            break
    return round(min(99.0, s), 1), why[:3]


def ai_say(plan, pool_n, kept):
    bits = []
    if plan["topic"]:
        bits.append("主题 " + plan["topic"])
    if plan["flags_cn"]:
        bits.append("要求 " + " / ".join(plan["flags_cn"]))
    head = ("我按「%s」来理解。" % "，".join(bits)) if bits else "我按你的原话搜。"
    paths = "、".join("「%s」" % q for q in plan["queries"]) or "（没检索式）"
    body = "用 %s 两路抓了 %d 条，去重后 %d 条，再按 标题匹配 × 播放 × 点赞率 × 收藏率 重新排了序。" % (
        paths, pool_n, kept)
    extra = ""
    if "free" in plan["mods"]:
        extra += "「免费」在 B 站本来就不用买，所以我没按价格筛，而是把带「付费课程 / 加微信 / 训练营」的标题直接压到后面。"
    if "effective" in plan["mods"]:
        extra += "「有效果」我拆成了：标题命中 干货/保姆/实测/原理 + 高点赞率 + 中长时长（几十秒的剪辑不算教程）。"
    if "beginner" in plan["mods"]:
        extra += "零基础向的视频我优先给了「第一课 / 从零 / 保姆级」这种。"
    return head + body + extra


def ai_run(plan, payload):
    pool, seen, used, errs = [], set(), [], []
    for i, kw in enumerate(plan["queries"]):
        if i:
            throttle(0.55)
        r = ai_bili_search(kw, order=plan["order"], duration=plan["duration"])
        used.append({"q": kw, "n": len(r.get("items") or []), "ok": bool(r.get("ok"))})
        if not r.get("ok"):
            errs.append(r.get("error") or "")
            continue
        for v in r.get("items") or []:
            bv = v.get("bvid")
            if not bv or bv in seen:
                continue
            seen.add(bv)
            pool.append(v)
    if not pool:
        return {"ok": False, "stage": "results",
                "error": errs[0] if errs else "一条也没搜到，换个说法试试",
                "used": used}
    scored = []
    for v in pool:
        c = ai_card(v)
        c["score"], c["why"] = ai_score(c, plan)
        scored.append(c)
    scored.sort(key=lambda x: -x["score"])
    return {"ok": True, "stage": "results", "plan": ai_public(plan), "engine": "local",
            "items": scored[:30], "pool": len(pool), "used": used,
            "say": ai_say(plan, len(pool), len(scored))}


def ai_search(payload):
    raw = (payload.get("q") or "").strip()
    answers = payload.get("answers") or {}
    if not isinstance(answers, dict):
        answers = {}
    asked = int(payload.get("asked") or 0)
    force = bool(payload.get("ask"))
    if not raw and not answers.get("topic"):
        return {"ok": False, "error": "先说一句你想搜什么，比如「想学剪辑，免费有效果的」"}
    plan = ai_build_plan(raw, answers)
    qs = ai_clarify(plan, answers, asked, force)
    if qs:
        return {"ok": True, "stage": "clarify", "plan": ai_public(plan),
                "say": ("我再确认两件事，答完就直接搜：" if force else
                        "这句信息不太够，我猜不准。补一个信息就行："),
                "questions": qs}
    return ai_run(plan, payload)


def ai_deep(payload):
    """可选：让免费 LLM 从候选里挑 3 个并给理由。失败不影响主流程。"""
    q = (payload.get("q") or "").strip()
    items = payload.get("items") or []
    if not q or not items:
        return {"ok": False, "error": "缺参数"}
    lines = []
    for i, it in enumerate(items[:8]):
        lines.append("%d. %s｜UP:%s｜播放:%s｜时长:%d分｜点赞:%s｜收藏:%s" % (
            i + 1, it.get("title", "")[:56], it.get("author", "")[:14],
            _wnum(it.get("play")), int((it.get("dur") or 0) / 60.0),
            _wnum(it.get("like")), _wnum(it.get("fav"))))
    prompt = ("用户需求：%s\n候选视频：\n%s\n\n"
              "任务：挑出最符合需求的 3 个（只用序号），每条给一句不超过 22 字的推荐理由，"
              "必须具体说明为什么符合用户需求（提到视频里的做法/结构/数据），不要套话；"
              "最后给一句 18 字以内的总体学习建议。\n"
              "只输出 JSON：{\"picks\":[{\"i\":1,\"why\":\"...\"}],\"advice\":\"...\"}") % (
        q, "\n".join(lines))
    payload = {"model": "openai", "messages": [
        {"role": "system", "content": "你是 B 站视频策展人，说话短、准、不吹。只输出 JSON。"},
        {"role": "user", "content": prompt}],
        "temperature": 0.35, "stream": False, "seed": random.randint(1, 10 ** 9),
        "reasoning_effort": "low"}
    try:
        status, txt = http_post_json("https://text.pollinations.ai/openai", payload, timeout=50)
    except Exception as e:
        return {"ok": False, "error": "AI 连不上：%s" % e, "retry": True}
    if status == 402 or "FREE_LIMIT" in txt:
        return {"ok": False, "error": "免费 AI 引擎限流（30 秒 1 次），等会儿再点", "retry": True}
    try:
        data = json.loads(txt)
        msg = ((data.get("choices") or [{}])[0].get("message") or {})
        content = msg.get("content") or ""
        if isinstance(content, list):
            content = "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in content)
        if not str(content).strip():
            content = msg.get("reasoning_content") or ""
    except Exception:
        content = txt
    m = re.search(r"\{[\s\S]*\}", str(content))
    if not m:
        return {"ok": False, "error": "AI 这轮没给出结构化结果，重试一下", "retry": True}
    try:
        d = json.loads(m.group(0))
    except Exception:
        return {"ok": False, "error": "AI 输出格式歪了，重试一下", "retry": True}
    picks = []
    for p in (d.get("picks") or [])[:4]:
        try:
            i = int(p.get("i"))
        except Exception:
            continue
        if 1 <= i <= len(items[:8]):
            picks.append({"bvid": items[i - 1].get("bvid"), "why": str(p.get("why") or "")[:80]})
    if not picks:
        return {"ok": False, "error": "AI 没挑出结果", "retry": True}
    return {"ok": True, "engine": "llm", "picks": picks,
            "advice": str(d.get("advice") or "")[:60]}


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def clean_temp():
    """启动时清掉上次崩溃/强制关闭留下的分片（没有断点续传，留着只占空间）"""
    n = 0
    try:
        for fn in os.listdir(DOWN):
            if fn.startswith("_") and fn.endswith(".m4s"):
                p = os.path.join(DOWN, fn)
                try:
                    if time.time() - os.path.getmtime(p) > 600:
                        os.remove(p)
                        n += 1
                except Exception:
                    pass
    except Exception:
        pass
    return n


def main():
    # 自动带上上次存的 Cookie（打包成 exe 后也能记住）
    cfgp = os.path.join(BASE, "config.json")
    if os.path.exists(cfgp):
        try:
            c = json.load(open(cfgp, encoding="utf-8"))
            if c.get("cookie"):
                _user_cookie["v"] = c["cookie"]
        except Exception:
            pass
    watch_load()
    gone = clean_temp()
    if gone:
        log("清理残留分片 %d 个" % gone)
    threading.Thread(target=watch_thread, daemon=True).start()
    srv = Server(("127.0.0.1", PORT), Handler)
    log("服务已启动 http://127.0.0.1:%d" % PORT, "| ffmpeg:", ffmpeg_exe())
    log("下载目录:", DOWN)
    if os.environ.get("BILI_NO_BROWSER") != "1":
        try:
            import webbrowser
            threading.Timer(1.0, lambda: webbrowser.open("http://127.0.0.1:%d/" % PORT)).start()
        except Exception:
            pass
    srv.serve_forever()


if __name__ == "__main__":
    main()
