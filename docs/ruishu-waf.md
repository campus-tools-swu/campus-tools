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
4. **总时长预算**：`do_tac` 以 `time.monotonic()` 计时，外层循环（最多 12 轮）与内层拖拽扫描都会检查 `SWUDK_TAC_BUDGET`（默认 240 秒，环境变量可覆盖）；预算耗尽即 break 返回 `False`，由 `main()` 记 `3`（登录失败），避免单轮滑块拖拽把 systemd `TimeoutStartSec` 拖爆。

## 部署

v4 适配器位于 `deploy/ruishu/ruishu.py`，配套 unit 在 `deploy/systemd/`（`swu-checkin-v4.service` / `swu-checkin-v4.timer`）。它不依赖 Rust 发行包，需要目标服务器具备：

- Python ≥ 3.13（建议 venv，含 `playwright`、`opencv-python-headless`、`numpy`）；
- Playwright 浏览器（`PLAYWRIGHT_BROWSERS_PATH` 指向本地 Chromium 目录）。

目录与权限（P2.8，可复现部署清单）：

| 路径 | 属主 / 权限 | 内容 |
| --- | --- | --- |
| `/opt/swu-checkin-v4/` | `root:root` `0755` | v4 venv 根目录 |
| `/opt/swu-checkin-v4/venv/` | `root:root` `0755` | Python 3.13 venv |
| `/opt/swu-checkin-rust-v4/ruishu.py` | `root:root` `0755` | v4 适配器（unit `WorkingDirectory`） |
| `/opt/swu-checkin-v4/ms-playwright/` | `root:root` `0755` | Playwright Chromium |
| `/etc/swu-checkin/credentials.env` | `root:root` `0600` | `SWUDK_USERNAME` / `SWUDK_PASSWORD` |
| `/var/lib/swu-checkin/` | `swu-checkin:swu-checkin` `0700` | `status.json`（`0640`）、`checkin.lock` |
| `/etc/systemd/system/swu-checkin-v4.{service,timer}` | `root:root` `0644` | unit 文件 |

依赖锁定（venv freeze，2026-12-30 实测）：`playwright==1.66.1`、`opencv-python-headless==5.1.0.95`、`numpy==2.5.5`、`ddddocr==1.6.1`、`onnxruntime==1.32.0`。复现时以 `requirements-v4.txt` 锁定版本安装：

```bash
# 1. 创建 venv 并按锁定版本安装依赖（Python >= 3.13）
sudo install -d -m 0755 /opt/swu-checkin-v4
python3.13 -m venv /opt/swu-checkin-v4/venv
/opt/swu-checkin-v4/venv/bin/pip install -r requirements-v4.txt

# 2. 放置适配器与 Playwright 浏览器（unit 已设 PLAYWRIGHT_BROWSERS_PATH=/opt/swu-checkin-v4/ms-playwright）
sudo install -m 0755 deploy/ruishu/ruishu.py /opt/swu-checkin-rust-v4/ruishu.py
PLAYWRIGHT_BROWSERS_PATH=/opt/swu-checkin-v4/ms-playwright \
  /opt/swu-checkin-v4/venv/bin/python -m playwright install chromium

# 3. 安装 unit 并静态验证（systemd-analyze verify 不调用业务接口）
sudo install -m 0644 deploy/systemd/swu-checkin-v4.service /etc/systemd/system/swu-checkin-v4.service
sudo install -m 0644 deploy/systemd/swu-checkin-v4.timer /etc/systemd/system/swu-checkin-v4.timer
sudo systemctl daemon-reload
systemd-analyze verify swu-checkin-v4.service swu-checkin-v4.timer

# 4. 首次真实运行（须校方允许 + 本人确认：start 即经 addKqInfo.do 真实提交）
sudo systemctl start swu-checkin-v4.service
sudo systemctl enable --now swu-checkin-v4.timer   # 启用定时
```

> [!NOTE]
> `swu-checkin-v4.service` 是正式提交服务：`start` 即调用 `addKqInfo.do` 真实签到，因此首次运行须取得校方允许并由本人确认。验收分级：静态验收（`ruff`、`pytest`、`systemd-analyze verify`、离线合成数据回放）不访问学校接口，可先行完成；真实系统操作单独确认后再执行。

unit 要点：专用 `swu-checkin` 用户、`ProtectSystem=strict`、`ProtectHome=read-only`、`ReadWritePaths=/var/lib/swu-checkin`、`TimeoutStartSec=600`（TAC 最多 12 轮、每轮最多 21 档拖拽，最坏约 6–7 分钟，留足余量避免被 systemd 提前杀掉导致 status.json 不更新）；凭据仍读 `0600 root:root` 的 `/etc/swu-checkin/credentials.env`（`SWUDK_USERNAME` / `SWUDK_PASSWORD`），不要把账号写进 unit。

安全契约（v4 适配器内置）：

- **可信来源**：凭据交付前校验页面为 `https://` 且 host 属于 `SWUDK_TRUSTED_HOSTS`（默认 `ywtb.swu.edu.cn`、`ehallxgdt.swu.edu.cn`），非可信来源直接中止；
- **沙箱**：Chromium 保留默认沙箱（不再 `--no-sandbox`），环境不支持沙箱时停止并报告；
- **请假保护**：提交前读取请假记录，未知（malformed）→ `DATA_ERROR` 拒写，已同意请假 → `OnLeave`（5）不提交；
- **单写者**：状态写入前对 `checkin.lock` 取 `flock`，已有写者时记 `ProbePending`（6）退出，不与旧版并发写同一文件；
- **白名单日志**：日志只输出阶段、非敏感状态与耗时，不打印账号、密码、token、坐标或原始业务 body。

退出码与状态写入：所有终态统一经 `finish(code, message, rc)` —— 先写 `status.json` 再返回进程退出码；`record_status` 失败（磁盘满、权限不足等）时 `finish` 返回 `1`，使 systemd 的 `Result` / `ExecMainStatus` 能反映“状态未写入”的失败，避免当天记录陈旧却显示成功。TAC 总时长预算 `SWUDK_TAC_BUDGET`（默认 240 秒）限制 `do_tac`，耗尽即 break 返回 `False`，由 `main()` 记 `3`（登录失败）退出，交给 timer 下一轮重试。

实跑参考（2026-12-30，aarch64 主服务器）：TAC 第 4 轮通过（`D=107`）→ 融合门户落地 → `getKqInfo` 返回 `code=0`、`HAS_QD:"1"` → `status recorded: [2] 已签到`，`Result=success`。

## 状态与通知

- 业务状态码与 Rust `CheckinStatus` 一致：`0` 今日无签到记录、`1` 签到成功、`2` 已签到、`3` 登录失败、`4` 网络错误或数据异常；`successful` 为 `true` 表示当天出现过成功终态（`1`/`2`）。
- 通知器沿用 `swu-checkin-notify`：读取 `status.json` 生成固定文案，v4 不需要单独的通知改动。
- 定时策略：`21:10 / 21:29 / 21:45`（Asia/Shanghai），`Persistent=false`，错过不补跑。

## 已知边界

- TAC 滑块识别基于图像特征，成功率受背景与光照影响；12 次尝试内未通过会记 `3`（登录失败）并由 timer 下一轮重试。
- 瑞数签名机制或页面 DOM 变化时，需同步更新 `ruishu.py`；业务接口路径以应用页 `WIS_CONFIG.ROOT_PATH` 为准，不要硬编码。
- 本方案依赖本地 Chromium，资源占用高于纯 Rust CLI；单机运行即可，不需要并发多开。
