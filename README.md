![python](https://img.shields.io/badge/python-3.8%2B-blue) ![deps](https://img.shields.io/badge/dependencies-0-brightgreen) ![platform](https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey) ![license](https://img.shields.io/badge/license-MIT-green)

# douyin-scheduler

用本地 Chrome 的调试端口，把视频**定时发布**到抖音创作者中心。纯标准库，不用 selenium / playwright，不碰任何签名或加密接口。

**适合**：手上有一批剪好的片子，要按固定时间发出去的人。
**不适合**：批量养号、多账号矩阵、搬运洗稿——那类需求这个工具不解决，也不建议做。

## 30 秒看懂

- 不登录第三方平台、不填 cookie、不逆向签名：用的就是**你自己电脑上那个已经登录的 Chrome**。
- 走 CDP（Chrome DevTools Protocol）：把本地 mp4 塞进上传框 → 填标题简介 → 点「定时发布」→ 写时间 → 传竖封面 → 点发布 → 回列表核对。
- 一条命令发一条或一批；到点由抖音服务端执行，**电脑关了也照发**。

## 和其他做法比

| 做法 | 要装什么 | 会不会掉登录 | 主要麻烦 |
|---|---|---|---|
| 网页手动点 | 无 | 不会 | 每天重复 20 下，忘记就断更 |
| selenium / playwright | pip 装库 + 驱动，指纹明显 | 容易被风控踢 | 要对抗反爬，页面一改全崩 |
| 本脚本（CDP 接管真实 Chrome） | 零依赖，只要 Chrome | 用你日常那个浏览器，不会额外掉 | 页面改版要改选择器 |

## 它怎么工作

```
你的 Chrome（已登录的用户目录）+ --remote-debugging-port=9222
        │
        ├─ CDP DOM.setFileInputFiles   → 把本地 mp4 塞进上传框（不模拟按键，最快最稳）
        ├─ CDP Input.insertText        → 填标题 / 简介（React 也能收到原生 input 事件）
        ├─ CDP Input.dispatchMouseEvent→ 点「定时发布」并写入时间
        └─ CDP Page.captureScreenshot  → 出错时留证据
```

没有 OCR、没有坐标写死、没有图片识别，全靠 DOM 选择器 + 真实鼠标事件，页面改版时只需要改选择器。

## 快速开始

1. 需要：Python 3.8+、已安装 Chrome、一个能登录抖音创作者中心的账号。
2. 首次登录（会弹出一个 Chrome 窗口，扫码）：

```bash
python douyin_scheduler.py login
```

3. 写一个 `jobs.json`（参考 `examples/jobs.example.json`）：

```json
[
  {
    "video": "D:/videos/n1.mp4",
    "cover": "D:/videos/n1_cover.jpg",
    "title": "猫的三张床，全不是你买的",
    "desc": "买猫窝的钱可以省了。\n#养猫 #猫知识 #猫窝",
    "when": "2026-12-12 22:00"
  }
]
```

4. 发出去：

```bash
python douyin_scheduler.py publish jobs.json        # 全部
python douyin_scheduler.py publish jobs.json --one 0 # 只发第 0 条
python douyin_scheduler.py list                      # 看作品列表
```

`when` 必须是 **2 小时后 ~ 14 天内**，这是抖音自己的限制。发布成功后脚本会回列表 reload 一次，确认这条真的进了「定时发布」。

成功与失败的判据很清楚：日志最后一行是 `完成 1/1` 就是进去了；报「列表里没找到这条」就是没提交上，去 `shots/` 看截图。

## 配置

不写配置也能跑：自动探测 Chrome、用户目录放在 `./.profile`。要指定就复制 `config.example.json` 为 `config.json`：

```json
{
  "chrome": "C:/Program Files/Google/Chrome/Application/chrome.exe",
  "profile": "D:/dy-profile"
}
```

也可以用环境变量 `DY_CHROME` / `DY_PROFILE`。

> **用户目录是钥匙**：`profile` 里存着登录 cookie，别提交到 git，别共享给别人。

## 常见问题

**提交完能关电脑吗？**
能。定时任务是抖音服务端执行的，提交成功那一刻就跟你本机没关系了。但脚本跑的那几分钟要开着，而且别中途杀 Chrome。

**Chrome 被杀会怎样？**
cookie 可能没落盘，下次要重新扫码。脚本提供了 `python douyin_scheduler.py close`，用 `Browser.close` 优雅关闭。**别用 taskkill / Stop-Process -Force。**

**能同时管多个账号吗？**
一个 `profile` 对一个账号。多账号就复制一份目录、改 `config.json` 里的 `profile`，并把脚本里的 `PORT` 换成不同值（两个 Chrome 不能占同一个调试端口）。

**能发图文 / 合集 / 直播预告吗？**
不能，只做视频。图文笔记和合集的选择器、流程都不一样。

**需要挂服务器 / 云主机吗？**
不建议。抖音对机房 IP 和无头环境有风控，用家里的机器、你天天用的那个浏览器最安全。

**无头模式会不会被识别？**
`publish` 默认用 `--headless=new`，能跑。如果遇到转码一直不出表单、或莫名报风控，把 `ensure_chrome(headless=True)` 改成 `False`，用有头模式跑。

**视频多大能传？**
跟网页上传一致。但转码慢的大文件可能等不到表单（默认等 240 秒），把 `publish_one(..., wait_form=600)` 调大。

## 已知的四个坑（都已在代码里处理）

1. **平滑滚动会骗你**：`scrollIntoView` 之后立刻读 `getBoundingClientRect()`，读到的是滚动前的坐标，点下去是空的。代码里滚动后停 0.7 秒再量一次。
2. **弹层没关干净就点发布 → 整页假死**：点穿遮罩后渲染进程会卡住，连 `Runtime.evaluate` 都超时。发布前先确认 `[class*="dy-creator-content-modal-body"]` 已经消失。
3. **beforeunload 会卡死无头模式**：带草稿的页面跳转时弹确认框，无头 Chrome 直接冻住。需要 `Page.handleJavaScriptDialog` 自动点掉。
4. **列表是懒加载的**：刚定时完立刻查，列表里还没有这条，会误判失败。必须 `location.reload()` 后再查。

另外四条（批量连锁失败、硬杀丢 cookie、定时窗口、竖横两套封面）见 [docs/踩坑.md](docs/踩坑.md)。

## 边界与责任

- 只在**你自己的账号**上用；不要拿它做批量养号、搬运、刷量。
- 脚本走的是正常网页操作路径，但平台规则由平台定，账号风险自己承担。
- 不提供、不包含任何验证码绕过、设备指纹伪造、接口签名逆向。
- 定时任务是抖音服务端执行的：提交成功后**关电脑也会照发**。

## License

MIT，见 [LICENSE](LICENSE)。
