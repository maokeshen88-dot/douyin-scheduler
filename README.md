# douyin-scheduler

用本地 Chrome 的调试端口，把视频**定时发布**到抖音创作者中心。纯标准库，不用 selenium / playwright，不碰任何签名或加密接口。

> 只做一件事：把「上传 → 填文案 → 设定时 → 传封面 → 点发布 → 核对入列」这套每天要重复点 20 下的流程，变成一条命令。
> 适合手上有一批剪好的片子、想按固定时间发出去的人。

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

## 已知的四个坑（都已在代码里处理）

1. **平滑滚动会骗你**：`scrollIntoView` 之后立刻读 `getBoundingClientRect()`，读到的是滚动前的坐标，点下去是空的。代码里滚动后停 0.7 秒再量一次。
2. **弹层没关干净就点发布 → 整页假死**：点穿遮罩后渲染进程会卡住，连 `Runtime.evaluate` 都超时。发布前先确认 `[class*="dy-creator-content-modal-body"]` 已经消失。
3. **beforeunload 会卡死无头模式**：带草稿的页面跳转时弹确认框，无头 Chrome 直接冻住。需要 `Page.handleJavaScriptDialog` 自动点掉。
4. **列表是懒加载的**：刚定时完立刻查，列表里还没有这条，会误判失败。必须 `location.reload()` 后再查。

细节见 [docs/踩坑.md](docs/踩坑.md)。

## 边界与责任

- 只在**你自己的账号**上用；不要拿它做批量养号、搬运、刷量。
- 脚本走的是正常网页操作路径，但平台规则由平台定，账号风险自己承担。
- 不提供、不包含任何验证码绕过、设备指纹伪造、接口签名逆向。
- 定时任务是抖音服务端执行的：提交成功后**关电脑也会照发**。

## License

MIT，见 [LICENSE](LICENSE)。
