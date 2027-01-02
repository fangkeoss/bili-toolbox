# -*- coding: utf-8 -*-
"""
B站工具箱 · 单文件启动器
========================
一个 exe 里同时跑三样东西：
  · 8765  账号检测工具（bili_detect.py + detect.html）
  · 8766  视频工具箱 / 迷你客户端 / 更新挂件（toolbox_server.py + web/*.html）
  · 8770  本启动器自带的欢迎页（唯一入口，点卡片跳对应功能）

资源（HTML/py）打进 exe，运行时解到临时目录只读；
数据（config.json / watch.json / downloads）落到 exe 同目录的 data 文件夹，
这样关掉重开 Cookie、关注基线、下载的视频都还在。
"""
import os
import sys
import json
import time
import socket
import threading
import importlib.util
import urllib.request
import urllib.error
import webbrowser
import http.server
import urllib.parse

PORT_DETECT = 8765
PORT_TOOLBOX = 8766
PORT_HOME = 8770

FROZEN = getattr(sys, "frozen", False)
RES = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))


def _pick_data_dir():
    """数据目录：优先 exe 旁边（用户能看到下载的文件），不可写就退到 LOCALAPPDATA。"""
    cands = []
    if FROZEN:
        cands.append(os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "BiliBox_data"))
    else:
        cands.append(os.path.join(RES, "data"))
    la = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    cands.append(os.path.join(la, "BiliBox", "data"))
    for d in cands:
        try:
            os.makedirs(d, exist_ok=True)
            t = os.path.join(d, ".w")
            with open(t, "wb") as f:
                f.write(b"1")
            os.remove(t)
            return d
        except Exception:
            continue
    return cands[-1]


DATA = _pick_data_dir()
LOGIN = []          # 启动过程记录，欢迎页上能看到
SVC = {}            # 起成功的服务


def seed_data():
    """首次运行：把打包时带上的 Cookie / 关注基线复制到数据目录，省得重填。"""
    for src, dst in (("config.seed.json", "config.json"), ("watch.seed.json", "watch.json")):
        s = os.path.join(RES, src)
        d = os.path.join(DATA, dst)
        if os.path.exists(s) and not os.path.exists(d):
            try:
                with open(s, "rb") as f:
                    b = f.read()
                with open(d, "wb") as f:
                    f.write(b)
            except Exception:
                pass


def log(*a):
    line = " ".join(str(x) for x in a)
    LOGIN.append(line)
    try:
        print(line, flush=True)
    except Exception:
        pass


def port_alive(port, timeout=0.6):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except Exception:
        return False


def http_json(port, path, timeout=2.0):
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d%s" % (port, path), timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception:
        return None


if RES not in sys.path:
    sys.path.insert(0, RES)


def load_module(name):
    """两个服务模块直接 import（PyInstaller 靠静态分析才能把依赖收全）。"""
    if name in sys.modules:
        return sys.modules[name]
    return importlib.import_module(name)


# ─────────────────────── 8765 账号检测工具 ───────────────────────
def start_detect():
    if port_alive(PORT_DETECT):
        j = http_json(PORT_DETECT, "/api/ping")
        if j and j.get("ok"):
            log("[检测工具] 已在运行，直接复用")
            SVC["detect"] = PORT_DETECT
            return
        log("[检测工具] 端口 8765 被别的程序占用，跳过")
        return
    try:
        m = load_module("bili_detect")
        m.ROOT = RES                       # 静态页从 exe 内部取
        m.HOME_PAGE = "detect.html"
        srv = m.ThreadingHTTPServer(("127.0.0.1", PORT_DETECT), m.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        SVC["detect"] = PORT_DETECT
        log("[检测工具] 已启动 8765")
    except Exception as e:
        log("[检测工具] 启动失败：", e)


# ─────────────────── 8766 视频工具箱 / 客户端 / 挂件 ───────────────────
def start_toolbox():
    if port_alive(PORT_TOOLBOX):
        j = http_json(PORT_TOOLBOX, "/api/state")
        if j and j.get("ok"):
            log("[视频工具箱] 已在运行，直接复用")
            SVC["toolbox"] = PORT_TOOLBOX
            return
        log("[视频工具箱] 端口 8766 被别的程序占用，跳过")
        return
    try:
        m = load_module("toolbox_server")
        down = os.path.join(DATA, "downloads")
        os.makedirs(down, exist_ok=True)
        m.BASE = DATA
        m.DOWN = down
        m.WEB = os.path.join(RES, "web")
        m.WATCH_FILE = os.path.join(DATA, "watch.json")

        cfgp = os.path.join(DATA, "config.json")
        if os.path.exists(cfgp):
            try:
                c = json.load(open(cfgp, encoding="utf-8"))
                if c.get("cookie"):
                    m._user_cookie["v"] = c["cookie"]
                    log("[视频工具箱] 已读取上次保存的 Cookie")
            except Exception:
                pass
        m.watch_load()
        threading.Thread(target=m.watch_thread, daemon=True).start()

        srv = m.Server(("127.0.0.1", PORT_TOOLBOX), m.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        SVC["toolbox"] = PORT_TOOLBOX
        log("[视频工具箱] 已启动 8766 · 下载目录", down)
    except Exception as e:
        import traceback
        log("[视频工具箱] 启动失败：", e)
        log(traceback.format_exc(-3))


# ───────────────────────── 8770 欢迎页 ─────────────────────────
HOME_HTML = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>B站工具箱</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'%3E%3Crect width='64' height='64' rx='16' fill='%23fb7299'/%3E%3Cpath d='M20 26h24v16a4 4 0 0 1-4 4H24a4 4 0 0 1-4-4z' fill='%23fff'/%3E%3C/svg%3E">
<style>
  :root{
    --bg:#0d0d10; --card:#17171c; --card2:#1e1e25; --line:#2a2a33;
    --fg:#f2f2f5; --dim:#8b8b96; --pink:#fb7299; --blue:#4aa8ff; --green:#3ddc97; --gold:#ffc44d;
  }
  *{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
  html,body{height:100%}
  body{
    margin:0;background:radial-gradient(1200px 700px at 50% -10%,#1b1b24 0%,var(--bg) 60%);
    color:var(--fg);font-family:-apple-system,BlinkMacSystemFont,"Segoe UI Variable","Segoe UI",
    "PingFang SC","Microsoft YaHei",sans-serif;
    display:flex;align-items:center;justify-content:center;padding:40px 24px;
  }
  .wrap{width:100%;max-width:920px}
  .top{display:flex;align-items:center;gap:14px;margin-bottom:6px}
  .logo{width:46px;height:46px;border-radius:13px;background:linear-gradient(135deg,#fb7299,#e0547e);
    display:flex;align-items:center;justify-content:center;font-weight:800;font-size:20px;color:#fff;
    box-shadow:0 8px 24px rgba(251,114,153,.28)}
  h1{font-size:23px;margin:0;letter-spacing:.3px;font-weight:650}
  .sub{color:var(--dim);font-size:13.5px;margin:3px 0 0}
  .grid{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin-top:26px}
  @media(max-width:720px){.grid{grid-template-columns:1fr}}
  .card{
    background:var(--card);border:1px solid var(--line);border-radius:16px;padding:20px 20px 18px;
    cursor:pointer;transition:.18s ease;position:relative;overflow:hidden;text-align:left;
  }
  .card:hover{background:var(--card2);border-color:#3a3a46;transform:translateY(-2px)}
  .card:active{transform:translateY(0)}
  .ico{width:38px;height:38px;border-radius:11px;display:flex;align-items:center;justify-content:center;
    font-size:19px;margin-bottom:13px}
  .c1 .ico{background:rgba(251,114,153,.15);color:var(--pink)}
  .c2 .ico{background:rgba(74,168,255,.15);color:var(--blue)}
  .c3 .ico{background:rgba(61,220,151,.15);color:var(--green)}
  .c4 .ico{background:rgba(255,196,77,.15);color:var(--gold)}
  .c5 .ico{background:rgba(74,168,255,.15);color:var(--blue)}
  .c6 .ico{background:rgba(255,196,77,.15);color:var(--gold)}
  .c7 .ico{background:rgba(178,141,255,.15);color:#b28dff}
  .card h2{font-size:16px;margin:0 0 6px;font-weight:600;letter-spacing:.2px}
  .card p{margin:0;color:var(--dim);font-size:12.8px;line-height:1.6}
  .badge{position:absolute;top:18px;right:18px;font-size:11px;color:var(--dim);
    background:#0f0f14;border:1px solid var(--line);border-radius:20px;padding:3px 9px}
  .ok{color:var(--green);border-color:rgba(61,220,151,.35)}
  .off{color:#ff7b7b;border-color:rgba(255,123,123,.35)}
  .foot{margin-top:22px;color:#5f5f6b;font-size:12px;display:flex;justify-content:space-between;
    align-items:center;flex-wrap:wrap;gap:8px;border-top:1px solid var(--line);padding-top:14px}
  .foot b{color:#83838f;font-weight:500}
  .dot{width:7px;height:7px;border-radius:50%;background:var(--green);display:inline-block;margin-right:6px}
</style></head>
<body><div class="wrap">
  <div class="top">
    <div class="logo">B</div>
    <div>
      <h1>B站工具箱</h1>
      <p class="sub">本地运行 · 数据不上传 · 选一个开始</p>
    </div>
  </div>

  <div class="grid">
    <div class="card c1" data-go="/go/detect">
      <div class="badge" id="b1">检查中</div>
      <div class="ico">◎</div>
      <h2>账号检测</h2>
      <p>填 UID 或 BV 号，看播放/涨粉/同赛道位置，AI 给下一步该发什么</p>
    </div>
    <div class="card c2" data-go="/go/toolbox">
      <div class="badge" id="b2">检查中</div>
      <div class="ico">↓</div>
      <h2>视频下载 · 弹幕导出</h2>
      <p>拖进 BV 号或链接，多线程下 1080P，顺手带弹幕/封面/字幕</p>
    </div>
    <div class="card c3" data-go="/go/docu">
      <div class="badge" id="b3">检查中</div>
      <div class="ico">▤</div>
      <h2>纪录片专区</h2>
      <p>按人文 / 自然 / 历史 / 美食搜长片，整季分P自动展开，攒片单一次批量下</p>
    </div>
    <div class="card c4" data-go="/go/compress">
      <div class="badge" id="b4">检查中</div>
      <div class="ico">⤡</div>
      <h2>视频压缩</h2>
      <p>按目标大小（MB）或画质档位压缩纪录片，实时看进度和省了多少空间</p>
    </div>
    <div class="card c5" data-go="/go/client">
      <div class="badge" id="b5">检查中</div>
      <div class="ico">▷</div>
      <h2>迷你客户端</h2>
      <p>不开网页刷 B 站：热门、排行、搜索、UP 主页，带弹幕的播放器</p>
    </div>
    <div class="card c6" data-go="/go/widget">
      <div class="badge" id="b6">检查中</div>
      <div class="ico">☆</div>
      <h2>UP 更新提醒</h2>
      <p>小窗挂着盯你的关注，有新投稿弹通知，点了直接播</p>
    </div>
    <div class="card c7" data-go="/go/reverse" style="grid-column:1/-1">
      <div class="badge" id="b7">检查中</div>
      <div class="ico">⚡</div>
      <h2>逆向工作台</h2>
      <p>wbi / appkey 签名算法全程可视化 · 24 条已破解接口随意发 · 字幕 / 收藏夹 / 历史一键导出 · 弹幕 protobuf 解剖</p>
    </div>
  </div>

  <div class="foot">
    <span><span class="dot"></span>__STATUS__</span>
    <span>数据目录 <b>__DATA__</b></span>
  </div>
</div>
<script>
  document.querySelectorAll(".card").forEach(function(c){
    c.onclick = function(){ location.href = c.getAttribute("data-go"); };
  });
  fetch("/api/status").then(function(r){ return r.json(); }).then(function(s){
    [["b1", s.detect, 8765], ["b2", s.toolbox, 8766], ["b3", s.toolbox, 8766], ["b4", s.toolbox, 8766],
     ["b5", s.toolbox, 8766], ["b6", s.toolbox, 8766], ["b7", s.toolbox, 8766]]
    .forEach(function(t){
      var el = document.getElementById(t[0]);
      el.textContent = t[1] ? ("端口 " + t[2] + " 在线") : "未启动";
      el.className = "badge " + (t[1] ? "ok" : "off");
    });
  }).catch(function(){});
</script>
</body></html>"""


class HomeHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _html(self, s, code=200):
        b = s.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def _json(self, o):
        b = json.dumps(o, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        p = urllib.parse.urlparse(self.path).path
        if p in ("/", "/index.html"):
            st = "检测工具 :%s ｜ 视频工具箱 :%s" % (
                SVC.get("detect") or "未启动", SVC.get("toolbox") or "未启动")
            return self._html(HOME_HTML.replace("__STATUS__", st).replace("__DATA__", DATA))
        if p == "/api/status":
            return self._json({"ok": True, "detect": SVC.get("detect"), "toolbox": SVC.get("toolbox")})
        if p.startswith("/go/"):
            k = p[4:]
            port = SVC.get("detect") if k == "detect" else SVC.get("toolbox")
            if not port:
                return self._html("<meta charset=utf-8><h2 style='font-family:sans-serif;color:#c33'>"
                                  "这个功能没启动成功，看黑窗口里的提示</h2>", 503)
            path = {"detect": "/", "toolbox": "/index.html", "docu": "/docu.html",
                    "compress": "/compress.html", "client": "/client.html",
                    "widget": "/widget.html", "reverse": "/reverse.html"}.get(k, "/")
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:%d%s" % (port, path))
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self._html("<meta charset=utf-8>404", 404)


def main():
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    print("=" * 60)
    print("  B 站工具箱")
    print("=" * 60, flush=True)
    log("数据目录：", DATA)
    seed_data()

    start_detect()
    start_toolbox()

    srv = None
    home_port = PORT_HOME
    for i in range(4):
        try:
            srv = http.server.ThreadingHTTPServer(("127.0.0.1", home_port), HomeHandler)
            break
        except OSError:
            home_port = PORT_HOME + i + 1
            time.sleep(0.2)
    if srv:
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        url = "http://127.0.0.1:%d/" % home_port
        log("入口页：", url)
        if os.environ.get("BILI_NO_BROWSER") != "1":
            threading.Timer(0.9, lambda: webbrowser.open(url)).start()
    else:
        log("入口页端口被占用，直接打开检测工具")
        if os.environ.get("BILI_NO_BROWSER") != "1":
            webbrowser.open("http://127.0.0.1:%d/" % (SVC.get("detect") or PORT_DETECT))

    print("-" * 60)
    print("  浏览器已打开。关掉这个黑窗口 = 全部退出")
    print("-" * 60, flush=True)

    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        print("\n已退出", flush=True)


if __name__ == "__main__":
    main()
