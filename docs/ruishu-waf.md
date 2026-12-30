# 瑞数 WAF 与 TAC 滑块适配（v4）

本页说明 `swu-checkin` 的 **v4 瑞数 WAF 适配方案**：用本机 Chromium 在无头模式下完成 CAS 登录（含 TAC 滑块）、进入 EMAP 应用页，再通过页面自身的 jQuery 提交业务请求，从而绕过瑞数 WAF 对裸 `requests` 的拦截。

## 背景

- 门户 `ywtb.swu.edu.cn` 与统一认证 `uaaap.swu.edu.cn` 前置了瑞数动态安全网关：首次访问返回 412，注入约 296 KB 的混淆 JavaScript 虚拟机；业务 POST 会被 WAF hook 追加签名参数（形如 `?ZUY2FAwZ=<sig>`）。
- 纯 `requests` 客户端没有签名，直连业务接口返回 403；纯算法还原瑞数签名成本高且随版本变化。
- 统一认证登录页带 TAC 滑块（tianai-captcha）：拖拽滑块到孔位后 POST `/cas/check`，成功返回 `{"code":200,"data":{"token":"SLIDER2_<hex>"}}`，页面随后 `$("#loginForm").submit()`。

## 适配思路

1. **真浏览器跑 WAF**：Playwright 启动 Chromium，先访问门户触发瑞数 JS 注入，让页面自己完成环境校验与签名；后续业务 XHR 全部通过页面上下文里的 `$.ajax` 发出，天然带上瑞数签名。
2. **TAC 滑块自动识别**：读取 `tianai-captcha-slider-bg-img` 背景图，用 OpenCV 在 HSV 空间定位孔（`S<45 & V>130 & V<208`、形态学开运算、连通域筛选），把孔质心换算为拖拽距离，逐档微调直到 `/cas/check` 返回 token；失败自动重开滑块重试。
3. **复用既有通知链**：签到结果写入 `/var/lib/swu-checkin/status.json`（与 `swu-checkin-notify` 兼容），退出码沿用 Rust CLI 的状态语义，因此无需改动通知器即可复用 Telegram 汇总。

## 部署

v4 适配器位于 `deploy/ruishu/ruishu.py`，配套 unit 在 `deploy/systemd/`（`swu-checkin-v4.service` / `swu-checkin-v4.timer`）。它不依赖 Rust 发行包，需要目标服务器具备：

- Python ≥ 3.13（建议 venv，含 `playwright`、`opencv-python-headless`、`numpy`）；
- Playwright 浏览器（`PLAYWRIGHT_BROWSERS_PATH` 指向本地 Chromium 目录）。

```bash
sudo install -m 0644 deploy/systemd/swu-checkin-v4.service /etc/systemd/system/swu-checkin-v4.service
sudo install -m 0644 deploy/systemd/swu-checkin-v4.timer /etc/systemd/system/swu-checkin-v4.timer
sudo systemctl daemon-reload
systemd-analyze verify swu-checkin-v4.service swu-checkin-v4.timer
sudo systemctl start swu-checkin-v4.service        # 只读验证
sudo systemctl enable --now swu-checkin-v4.timer   # 启用定时
```

unit 要点：专用 `swu-checkin` 用户、`ProtectSystem=strict`、`ProtectHome=read-only`、`ReadWritePaths=/var/lib/swu-checkin`、`TimeoutStartSec=600`（TAC 最多 12 轮、每轮最多 21 档拖拽，最坏约 6–7 分钟，留足余量避免被 systemd 提前杀掉导致 status.json 不更新）；凭据仍读 `0600 root:root` 的 `/etc/swu-checkin/credentials.env`（`SWUDK_USERNAME` / `SWUDK_PASSWORD`），不要把账号写进 unit。

## 状态与通知

- 业务状态码与 Rust `CheckinStatus` 一致：`0` 今日无签到记录、`1` 签到成功、`2` 已签到、`3` 登录失败、`4` 网络错误或数据异常；`successful` 为 `true` 表示当天出现过成功终态（`1`/`2`）。
- 通知器沿用 `swu-checkin-notify`：读取 `status.json` 生成固定文案，v4 不需要单独的通知改动。
- 定时策略：`21:10 / 21:29 / 21:45`（Asia/Shanghai），`Persistent=false`，错过不补跑。

## 已知边界

- TAC 滑块识别基于图像特征，成功率受背景与光照影响；12 次尝试内未通过会记 `3`（登录失败）并由 timer 下一轮重试。
- 瑞数签名机制或页面 DOM 变化时，需同步更新 `ruishu.py`；业务接口路径以应用页 `WIS_CONFIG.ROOT_PATH` 为准，不要硬编码。
- 本方案依赖本地 Chromium，资源占用高于纯 Rust CLI；单机运行即可，不需要并发多开。