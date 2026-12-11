# -*- coding: utf-8 -*-
"""douyin_scheduler —— 用本地 Chrome 的调试端口，把视频定时发到抖音创作者中心。

纯标准库，不用 selenium / playwright，也不需要逆向签名：
    1) 用你已登录的 Chrome 用户目录起一个带 --remote-debugging-port 的实例
    2) 走 Chrome DevTools Protocol 打开上传页，把本地文件塞进 input[type=file]
    3) 填标题/简介、点「定时发布」、写时间、传竖封面、点发布
    4) 回列表核对是否真的进了「定时发布」

用法：
    python douyin_scheduler.py login                 # 首次：弹出窗口扫码登录
    python douyin_scheduler.py publish jobs.json    # 按 jobs 批量定时发布
    python douyin_scheduler.py publish --one 0      # 只发 jobs 里第 0 条
    python douyin_scheduler.py list                 # 打印作品列表前 10 条

配置文件：同目录 config.json（参考 config.example.json），或环境变量
    DY_CHROME    Chrome 可执行文件路径
    DY_PROFILE   抖音专用 Chrome 用户目录
"""
import argparse
import base64
import json
import os
import socket
import struct
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = 9222
UPLOAD = "https://creator.douyin.com/creator-micro/content/upload"
MANAGE = "https://creator.douyin.com/creator-micro/content/manage"

DEFAULT_CHROME = {
    "win32": [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    ],
    "darwin": ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"],
    "linux": ["/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser"],
}


# ---------------------------------------------------------------- 配置
def load_config():
    cfg = {}
    p = os.path.join(HERE, "config.json")
    if os.path.exists(p):
        with open(p, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    chrome = os.environ.get("DY_CHROME") or cfg.get("chrome")
    if not chrome:
        for c in DEFAULT_CHROME.get(sys.platform if sys.platform in DEFAULT_CHROME else "linux", []):
            if c and os.path.exists(c):
                chrome = c
                break
    profile = os.environ.get("DY_PROFILE") or cfg.get("profile") or os.path.join(HERE, ".profile")
    return {"chrome": chrome, "profile": os.path.abspath(profile)}


CFG = load_config()


# ---------------------------------------------------------------- CDP 客户端
def _http_json(path):
    with urllib.request.urlopen("http://127.0.0.1:%d%s" % (PORT, path), timeout=8) as r:
        return json.loads(r.read().decode("utf-8"))


class WS:
    """极简 WebSocket 客户端，够用就行（文本帧 + 掩码 + 分片拼接）"""

    def __init__(self, ws_url):
        path = ws_url.split(str(PORT), 1)[1]
        self.s = socket.create_connection(("127.0.0.1", PORT), timeout=30)
        key = base64.b64encode(os.urandom(16)).decode()
        req = ("GET %s HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nUpgrade: websocket\r\n"
               "Connection: Upgrade\r\nSec-WebSocket-Key: %s\r\n"
               "Sec-WebSocket-Version: 13\r\n\r\n") % (path, PORT, key)
        self.s.sendall(req.encode())
        head = b""
        while b"\r\n\r\n" not in head:
            c = self.s.recv(4096)
            if not c:
                raise RuntimeError("handshake closed")
            head += c
        if b"101" not in head.split(b"\r\n", 1)[0]:
            raise RuntimeError("websocket handshake failed")
        self.buf = head.split(b"\r\n\r\n", 1)[1]
        self._id = 0

    def _read(self, n):
        while len(self.buf) < n:
            c = self.s.recv(65536)
            if not c:
                raise EOFError("socket closed")
            self.buf += c
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def send(self, text):
        payload = text.encode("utf-8")
        n = len(payload)
        h = bytearray([0x81])
        if n < 126:
            h.append(0x80 | n)
        elif n < 65536:
            h.append(0x80 | 126)
            h += struct.pack(">H", n)
        else:
            h.append(0x80 | 127)
            h += struct.pack(">Q", n)
        mask = os.urandom(4)
        h += mask
        self.s.sendall(bytes(h) + bytes(payload[i] ^ mask[i % 4] for i in range(n)))

    def recv(self):
        h = self._read(2)
        op, masked, ln = h[0] & 0x0F, h[1] & 0x80, h[1] & 0x7F
        if ln == 126:
            ln = struct.unpack(">H", self._read(2))[0]
        elif ln == 127:
            ln = struct.unpack(">Q", self._read(8))[0]
        mask = self._read(4) if masked else None
        data = self._read(ln) if ln else b""
        if mask:
            data = bytes(data[i] ^ mask[i % 4] for i in range(ln))
        return op, data

    def call(self, method, params=None, session_id=None, timeout=30):
        self._id += 1
        mid = self._id
        msg = {"id": mid, "method": method, "params": params or {}}
        if session_id:
            msg["sessionId"] = session_id
        self.send(json.dumps(msg, ensure_ascii=False))
        self.s.settimeout(timeout)
        acc = ""
        while True:
            op, data = self.recv()
            if op == 0x8:
                raise RuntimeError("ws closed")
            if op not in (0x0, 0x1):
                continue
            acc += data.decode("utf-8", "replace")
            try:
                obj = json.loads(acc)
            except Exception:
                continue
            acc = ""
            if obj.get("id") == mid:
                if "error" in obj:
                    raise RuntimeError("CDP error: " + json.dumps(obj["error"], ensure_ascii=False))
                return obj.get("result", {})


# ---------------------------------------------------------------- 页面操作
class Page:
    def __init__(self, url_kw="douyin.com"):
        tabs = _http_json("/json")
        pages = [t for t in tabs if t.get("type") == "page"]
        page = next((t for t in pages if url_kw in (t.get("url") or "")), pages[0] if pages else None)
        if not page:
            raise RuntimeError("没有可用的标签页")
        ver = _http_json("/json/version")
        self.ws = WS(ver["webSocketDebuggerUrl"])
        self.sid = self.ws.call("Target.attachToTarget", {"targetId": page["id"], "flatten": True})["sessionId"]
        self.url = page.get("url")

    def js(self, expr, timeout=30):
        r = self.ws.call("Runtime.evaluate",
                         {"expression": expr, "returnByValue": True, "awaitPromise": True},
                         session_id=self.sid, timeout=timeout)
        if "exceptionDetails" in r:
            raise RuntimeError("JS 异常: " + str(r["exceptionDetails"].get("exception", {}).get("description"))[:200])
        return r.get("result", {}).get("value")

    def jsj(self, expr):
        v = self.js(expr)
        if isinstance(v, str):
            try:
                return json.loads(v)
            except Exception:
                return v
        return v

    def click_xy(self, x, y):
        for t in ("mousePressed", "mouseReleased"):
            self.ws.call("Input.dispatchMouseEvent",
                         {"type": t, "x": x, "y": y, "button": "left", "clickCount": 1,
                          "buttons": 1 if t == "mousePressed" else 0}, session_id=self.sid)
        time.sleep(0.25)

    def _rect(self, js_find):
        return self.jsj(js_find)

    def click_text(self, text, tag="*"):
        """按可见文字点元素。注意：scrollIntoView 是平滑滚动，必须停一下再量坐标。"""
        find = """(()=>{const t=%s;const els=[...document.querySelectorAll(%s)];
        const hit=els.filter(e=>e.children.length===0&&(e.innerText||'').trim()===t);
        const e=hit[0]||els.filter(e=>(e.innerText||'').trim()===t)[0];
        if(!e)return null;e.scrollIntoView({block:'center'});
        const r=e.getBoundingClientRect();
        return JSON.stringify({x:r.x+r.width/2,y:r.y+r.height/2});})()""" % (json.dumps(text), json.dumps(tag))
        r = self.jsj(find)
        if not r:
            raise RuntimeError("找不到文字元素: " + text)
        time.sleep(0.7)
        r2 = self.jsj(find)
        if r2:
            r = r2
        self.click_xy(r["x"], r["y"])

    def focus(self, selector):
        ok = self.js("""(()=>{const e=document.querySelector(%s);if(!e)return false;
        e.scrollIntoView({block:'center'});e.focus();try{e.select()}catch(_){ }
        return document.activeElement===e})()""" % json.dumps(selector))
        time.sleep(0.3)
        return ok

    def insert(self, text):
        self.ws.call("Input.insertText", {"text": text}, session_id=self.sid)
        time.sleep(0.3)

    def key(self, key, code=None, vk=0):
        p = {"type": "keyDown", "key": key, "code": code or key, "windowsVirtualKeyCode": vk}
        self.ws.call("Input.dispatchKeyEvent", p, session_id=self.sid)
        p["type"] = "keyUp"
        self.ws.call("Input.dispatchKeyEvent", p, session_id=self.sid)
        time.sleep(0.15)

    def set_file(self, selector, path):
        doc = self.ws.call("DOM.getDocument", {"depth": -1, "pierce": True}, session_id=self.sid)
        node = self.ws.call("DOM.querySelector", {"nodeId": doc["root"]["nodeId"], "selector": selector},
                            session_id=self.sid)
        nid = node.get("nodeId")
        if not nid:
            raise RuntimeError("页面上没有这个文件框: " + selector)
        self.ws.call("DOM.setFileInputFiles", {"nodeId": nid, "files": [path]}, session_id=self.sid)

    def shot(self, path):
        s = self.ws.call("Page.captureScreenshot", {"format": "png"}, session_id=self.sid)
        with open(path, "wb") as f:
            f.write(base64.b64decode(s["data"]))
        return path

    def goto(self, url, kw, wait=8):
        try:
            self.js("(()=>{location.href=%s;return 1})()" % json.dumps(url))
        except Exception:
            pass
        for _ in range(wait * 2):
            time.sleep(0.5)
            try:
                if kw in (self.js("location.href") or ""):
                    return True
            except Exception:
                # 有些页面离开时会弹 beforeunload，无头模式下会卡死，必须自动确认
                try:
                    self.ws.call("Page.handleJavaScriptDialog", {"accept": True}, session_id=self.sid, timeout=5)
                except Exception:
                    pass
        return False

    def wait_for(self, expr, timeout=240, step=4, tag=""):
        t0 = time.time()
        while time.time() - t0 < timeout:
            time.sleep(step)
            if self.js(expr):
                return True
            log("  ...等待%s %ds" % (tag, int(time.time() - t0)))
        return False


# ---------------------------------------------------------------- 浏览器
def port_open():
    s = socket.socket()
    s.settimeout(1.5)
    try:
        s.connect(("127.0.0.1", PORT))
        return True
    except Exception:
        return False
    finally:
        s.close()


def ensure_chrome(headless=True):
    if port_open():
        return
    if not CFG["chrome"] or not os.path.exists(CFG["chrome"]):
        raise SystemExit("找不到 Chrome，请在 config.json 里写 chrome 路径")
    os.makedirs(CFG["profile"], exist_ok=True)
    args = [CFG["chrome"], "--remote-debugging-port=%d" % PORT,
            "--user-data-dir=" + CFG["profile"], "--no-first-run",
            "--no-default-browser-check", UPLOAD]
    if headless:
        args.insert(1, "--headless=new")
        args.insert(2, "--disable-gpu")
    subprocess.Popen(args, creationflags=0x08000000 if sys.platform == "win32" else 0)
    for _ in range(40):
        time.sleep(1)
        if port_open():
            return
    raise SystemExit("Chrome 没能在 40 秒内开出调试端口，检查是否有别的 Chrome 占着同一个 profile")


def close_chrome():
    """优雅关闭，避免硬杀导致 cookie 丢写"""
    try:
        ws = WS(_http_json("/json/version")["webSocketDebuggerUrl"])
        ws.call("Browser.close", {}, timeout=8)
    except Exception:
        pass


def logged_in(p):
    try:
        return bool(p.js("(()=>{const t=document.body.innerText||'';"
                         "return !(t.includes('扫码登录')||t.includes('验证码登录'))})()"))
    except Exception:
        return False


# ---------------------------------------------------------------- 业务
def log(*a):
    print(*a, flush=True)


def publish_one(job, shot_dir=None, wait_form=240):
    """job: {video, cover, title, desc, when}"""
    title, when = job["title"], job["when"]
    log("=== %s | %s ===" % (title, when))

    p = Page("douyin.com")
    p.goto(UPLOAD, "content/upload", wait=10)
    time.sleep(2)

    p.set_file("input[type=file]", job["video"])
    log("视频已塞入，等转码…")
    if not p.wait_for("(()=>{const b=document.body.innerText||'';"
                      "return b.includes('发布时间')&&b.includes('作品描述')})()", timeout=wait_form, tag="表单就绪"):
        raise RuntimeError("上传表单一直没出来（视频太大或转码失败）")

    p.focus('input[placeholder*="填写作品标题"]')
    p.insert(title)
    p.focus('div[contenteditable="true"]')
    p.insert(job.get("desc", ""))
    time.sleep(0.5)

    # 定时发布：点不中就重试，判据是时间输入框出现
    ok = False
    for i in range(3):
        try:
            p.click_text("定时发布")
        except Exception as e:
            log("  点定时发布异常:", str(e)[:60])
        time.sleep(1.5)
        ok = bool(p.js("(()=>!!document.querySelector('input[placeholder=\"日期和时间\"]'))()"))
        if ok:
            break
        log("  定时发布没生效，第 %d 次重试" % (i + 1))
    if not ok:
        raise RuntimeError("定时发布选项点不上")

    if not p.focus('input[placeholder="日期和时间"]'):
        raise RuntimeError("时间输入框聚焦失败")
    p.insert(when)
    p.key("Enter", "Enter", 13)
    time.sleep(1)
    val = p.js('(()=>{const e=document.querySelector(\'input[placeholder="日期和时间"]\');return e?e.value:"NA"})()')
    if val != when:
        raise RuntimeError("时间没写进去（当前值 %s）" % val)
    log("时间:", val)

    # 竖封面（可选）
    cover = job.get("cover")
    if cover and os.path.exists(cover):
        try:
            p.click_text("选择封面")
            time.sleep(3)
            if not p.js("(()=>!!document.querySelector('input.semi-upload-hidden-input'))()"):
                p.click_text("选择封面")
                time.sleep(3)
            p.set_file("input.semi-upload-hidden-input", cover)
            time.sleep(6)
            p.click_text("完成")
            time.sleep(2)
            for _ in range(2):
                try:
                    p.click_text("暂不设置")   # 抖音会推“设置横封面”，跳过
                    time.sleep(1.5)
                except Exception:
                    break
            log("封面已上传")
        except Exception as e:
            log("封面跳过:", str(e)[:80])

    # 弹层没关干净就点发布，会点穿并让整页假死
    for _ in range(3):
        if not p.js("(()=>!!document.querySelector('[class*=\"dy-creator-content-modal-body\"]'))()"):
            break
        try:
            p.click_text("×")
        except Exception:
            pass
        time.sleep(1.5)
    time.sleep(2)

    btn = p.jsj("""(()=>{const bs=[...document.querySelectorAll('button')]
    .filter(b=>(b.innerText||'').trim()==='发布'&&/primary/.test(b.className));
    if(!bs.length)return null;bs[0].scrollIntoView({block:'center'});
    const r=bs[0].getBoundingClientRect();return JSON.stringify({x:r.x+r.width/2,y:r.y+r.height/2})})()""")
    if not btn:
        raise RuntimeError("找不到发布按钮")
    p.click_xy(btn["x"], btn["y"])
    log("已点发布")

    p.wait_for("(()=>location.href.includes('content/manage'))()", timeout=60, step=3, tag="跳转")
    time.sleep(2)
    # 列表必须重新加载才会出现刚定时的那条
    try:
        p.js("(()=>{location.reload();return 1})()")
    except Exception:
        pass
    time.sleep(8)
    hit = False
    for _ in range(4):
        hit = p.js("(document.body.innerText||'').includes(%s)" % json.dumps(title[:18]))
        if hit:
            break
        time.sleep(4)
    if not hit:
        raise RuntimeError("列表里没找到这条，可能没提交成功")
    log("已确认进入列表")
    if shot_dir:
        os.makedirs(shot_dir, exist_ok=True)
        p.shot(os.path.join(shot_dir, "ok_%s.png" % time.strftime("%m%d_%H%M%S")))
    return True


def cmd_login():
    ensure_chrome(headless=False)
    p = Page("douyin.com")
    p.goto(MANAGE, "creator.douyin.com", wait=10)
    print("浏览器已打开。请在弹出的窗口里用抖音扫码登录，登录后本命令会自动退出。")
    t0 = time.time()
    while time.time() - t0 < 600:
        if logged_in(p):
            print("登录成功，cookie 已存到: " + CFG["profile"])
            return 0
        time.sleep(3)
    print("等了 10 分钟还没登录上，重新跑一次 login 即可")
    return 1


def cmd_list():
    ensure_chrome()
    p = Page("douyin.com")
    p.goto(MANAGE, "content/manage", wait=10)
    time.sleep(6)
    txt = p.js("(()=>{const t=document.body.innerText||'';const i=t.indexOf('作品 (');"
               "return i<0?'（没读到列表，可能没登录）':t.slice(i,i+1200)})()")
    print(txt)
    return 0


def cmd_publish(jobs_path, only=None):
    with open(jobs_path, "r", encoding="utf-8") as f:
        jobs = json.load(f)
    if only is not None:
        jobs = [jobs[only]]
    ensure_chrome()
    p = Page("douyin.com")
    if not logged_in(p):
        print("没登录。先跑：python douyin_scheduler.py login")
        return 2
    okn = 0
    for i, job in enumerate(jobs):
        try:
            publish_one(job, shot_dir=os.path.join(HERE, "shots"))
            okn += 1
        except Exception as e:
            log("失败:", job.get("title"), str(e)[:160])
        time.sleep(15)
    log("完成 %d/%d" % (okn, len(jobs)))
    return 0 if okn == len(jobs) else 1


def main():
    ap = argparse.ArgumentParser(description="抖音创作者中心 · 定时发布（CDP 驱动）")
    ap.add_argument("cmd", choices=["login", "list", "publish", "close"])
    ap.add_argument("file", nargs="?", help="publish 时传 jobs.json")
    ap.add_argument("--one", type=int, default=None, help="只发第 N 条")
    a = ap.parse_args()
    if a.cmd == "login":
        return cmd_login()
    if a.cmd == "list":
        return cmd_list()
    if a.cmd == "close":
        close_chrome()
        return 0
    if not a.file:
        ap.error("publish 需要 jobs.json")
    return cmd_publish(a.file, a.one)


if __name__ == "__main__":
    sys.exit(main())
