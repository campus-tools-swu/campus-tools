# Linux systemd 部署（`v4.0.0` Rust 原生版 + v4 瑞数 WAF 适配）

macOS 手动桌面预览请参见 [macOS 指南](docs/macos-desktop.md)，Android 手动客户端请参见 [Android 指南](docs/android-client.md)；这些前端不使用本文的 systemd timer。  
如果你想直接交给 AI Agent 完成部署、升级与探活，可直接参考 **[AI Agent 辅助部署指南](docs/agent-deployment.md)**。

本文适用于可信的长期在线 Linux 主机（`x86_64` 或 `aarch64`，`GLIBC >= 2.28`）。程序为一次性任务，不需要常驻 Web 服务；systemd timer 在北京时间 21:10、21:29、21:45 调度，后续运行会识别已签到状态。units 设置 `AccuracySec=30s`，不承诺精确到秒；主机关机、网络异常或学校服务不可用仍可能导致漏签。

> [!IMPORTANT]
> **v3.0.0 起默认采用官方编译的 Rust 原生二进制发行包**，不再需要目标服务器安装 Python、`uv` 或虚拟环境。只使用 [matchallcode/swu-checkin](https://github.com/matchallcode/swu-checkin) 同一稳定 tag 的发行压缩包与校验清单，不要混用第三方 fork 或不同版本的单元文件。

> **两条部署线**：本仓库有两条运行线——**Rust 协议线**（`swu-checkin.service`，纯 Rust 客户端，无需 Python）与 **v4 瑞数适配线**（`swu-checkin-v4.service`，无头 Chromium 完成 CAS 登录与 TAC 滑块，需 Python ≥ 3.13 venv + `ruishu.py`）。门户被瑞数动态安全拦截（裸 `requests` 返回 403/412）时用 v4 线；直连可成功时两者皆可。两条线共用同一份 `/var/lib/swu-checkin/status.json`、`checkin.lock` 与 `/etc/swu-checkin/credentials.env`，同一账号只启用其中一条正式 timer。v4 线的 venv、`ruishu.py` 与 unit 可由 [`deploy/ruishu/install-v4-server.sh`](deploy/ruishu/install-v4-server.sh) 一次装齐，详见下文「v4 瑞数 WAF 适配（统一主线）」。

启用自动任务表示允许以后按时正式提交，不会每次再确认。程序优先使用学校提供的寝室坐标。学校只返回地址时，程序按校区和楼栋匹配地图结果，或使用此前验证的坐标；这些来源均不能证明本人实际位置。仅在能确保每次运行都符合学校规则时启用，不符合时提前停用。

## 部署模型

```text
swu-checkin-v4.timer (21:10 / 21:29 / 21:45)
        ↓
swu-checkin-v4.service (专用 swu-checkin 用户, TimeoutStartSec=600)
        ↓ /opt/swu-checkin-v4/venv/bin/python /opt/swu-checkin-rust-v4/ruishu.py
        ↓ CAS 登录（TAC 滑块）→ EMAP 应用页经 jQuery 发业务请求 → 回读确认
/var/lib/swu-checkin/status.json + checkin.lock + auth-token-cache + coordinate-history.json

可选：swu-checkin-notify.timer (21:50) → Telegram（Bot API 或 OpenClaw）/ 邮件汇总
```

### 工作原理

整条链路四步：**调度**（`swu-checkin-v4.timer` 在 21:10 / 21:29 / 21:45 触发 `swu-checkin-v4.service`）→ **认证**（无头 Chromium 完成 CAS 登录，TAC 滑块由 OpenCV 孔检测定位后拖动通过，页面主机经 `SWUDK_TRUSTED_HOSTS` 校验）→ **业务**（进入 EMAP 应用页，业务请求经页面自身 jQuery 发出、天然携带瑞数签名：`getKqInfo` 读今日任务、请假检查、`addKqInfo.do` 提交并回读确认）→ **写状态与通知**（写 `/var/lib/swu-checkin/status.json` 前对 `checkin.lock` 取 `flock`，`swu-checkin-notify` 读同一文件生成汇总）。

Rust CLI（`/opt/swu-checkin-rust/bin/swu-checkin`）与 v4 适配器共用同一套 `status.json`、`checkin.lock` 与 `/etc/swu-checkin/credentials.env`：CLI 负责手动签到、`doctor` / `probe` 只读诊断与 `import-token`；v4 适配器为统一签到入口。协议细节见[瑞数 WAF 与 TAC 滑块适配](docs/ruishu-waf.md)、[安全模型](docs/security.md)。

安全边界：

- 安装包与二进制核对外层及包内两级 `SHA256SUMS.txt`；运行路径位于版本化 `/opt/swu-checkin-releases/<tag>` 目录，`/opt/swu-checkin-rust` 为可回滚 symlink；
- 如主机网络可稳健访问学校接口或希望携带 OCR，推荐使用 `with-ocr`（内含 `libonnxruntime.so`、`common_old.onnx` 与 `charset.json`，运行时按需懒加载，`≤ 25 MiB`）；无验证码直连需求时可选 `no-ocr`（`≤ 6 MiB`）；
- 主任务和 probe 使用无登录 shell 的 `swu-checkin` 用户；
- 账号密码（及可选临时预置 `SWUDK_AUTH_TOKEN`）保存在 `/etc/swu-checkin/credentials.env`，权限 `0600 root:root`；认证缓存另保存在 `/var/lib/swu-checkin/auth-token-cache`（POSIX `0600`），严禁把缓存当成普通状态文件分享；
- 正式服务显式使用 `/var/lib/swu-checkin/checkin.lock`（POSIX `flock` 与旧 Python 版互通），避免定时与手动并发；
- timer 设置 `Persistent=false`，主机错过窗口后不会补跑过期任务；
- 启用 timer 前必须通过只读 probe。运行锁不协调另一台主机或 GitHub Actions，同一账号只应保留一套正式自动调度。

---

## 1. 准备用户和目录

```bash
if ! id -u swu-checkin >/dev/null 2>&1; then
  sudo useradd --system --no-create-home --shell /usr/sbin/nologin swu-checkin
fi
sudo install -d -m 0755 /opt/swu-checkin-releases
sudo install -d -m 0700 -o root -g root /etc/swu-checkin
```

---

## 2. 下载、校验并安装 Rust 原生发行包

从 [Releases](https://github.com/matchallcode/swu-checkin/releases) 确认最新稳定 tag（如 `v4.0.0`），在服务器执行：

```bash
release_tag="v4.0.0"
arch="$(uname -m)"      # x86_64 或 aarch64
variant="with-ocr"      # 或 no-ocr
base_url="https://github.com/matchallcode/swu-checkin/releases/download/${release_tag}"
stage="$(mktemp -d)"

curl -fsSL -o "${stage}/SHA256SUMS.txt" "${base_url}/SHA256SUMS.txt"
tarball="$(awk -v a="$arch" -v v="$variant" '$2 ~ ("swu-checkin-.*-linux-" a "-" v "\\.tar\\.gz$") { print $2; exit }' "${stage}/SHA256SUMS.txt")"
test -n "$tarball"
curl -fsSL -o "${stage}/${tarball}" "${base_url}/${tarball}"

(
  cd "$stage"
  awk -v t="$tarball" '$2 == t && $1 ~ /^[0-9a-f]{64}$/ { print $1 "  " $2 }' SHA256SUMS.txt > outer.sha256
  test "$(wc -l < outer.sha256)" -eq 1
  sha256sum -c outer.sha256
)

release_dir="/opt/swu-checkin-releases/${release_tag}"
sudo rm -rf -- "${release_dir}.tmp"
sudo mkdir -p "${release_dir}.tmp"
sudo tar --no-same-owner -xzf "${stage}/${tarball}" -C "${release_dir}.tmp"
(cd "${release_dir}.tmp" && sha256sum -c SHA256SUMS.txt)
sudo chown -R root:root "${release_dir}.tmp"
sudo chmod 0755 "${release_dir}.tmp" "${release_dir}.tmp/bin" "${release_dir}.tmp/bin/swu-checkin"
sudo mv "${release_dir}.tmp" "$release_dir"

sudo ln -sfn "$release_dir" /opt/swu-checkin-rust.next
sudo mv -Tf /opt/swu-checkin-rust.next /opt/swu-checkin-rust
rm -rf -- "$stage"

sudo -u swu-checkin /opt/swu-checkin-rust/bin/swu-checkin --version
sudo -u swu-checkin /opt/swu-checkin-rust/bin/swu-checkin --help
```

> 离线核验最高 GLIBC 版本不超过 `2.28`：`readelf --version-info -W /opt/swu-checkin-rust/bin/swu-checkin | grep -oE 'GLIBC_[0-9]+\.[0-9]+' | sort -Vu`

---

## 3. 安装 units 与凭据录入工具

解包后的发行包自带配套的 `deploy/systemd/` units（与仓库 `deploy/systemd/` 同名同内容；`deploy/systemd-rust/` 已并入，不再单独存在）：

```bash
sudo install -m 0644 /opt/swu-checkin-rust/deploy/systemd/swu-checkin.service /etc/systemd/system/swu-checkin.service
sudo install -m 0644 /opt/swu-checkin-rust/deploy/systemd/swu-checkin-probe.service /etc/systemd/system/swu-checkin-probe.service
sudo install -m 0644 /opt/swu-checkin-rust/deploy/systemd/swu-checkin-notify.service /etc/systemd/system/swu-checkin-notify.service
sudo install -m 0644 /opt/swu-checkin-rust/deploy/systemd/swu-checkin-notify.timer /etc/systemd/system/swu-checkin-notify.timer
```

若为全新部署（尚未有 `swu-checkin.timer`），写入触发 timer（每日 21:10 / 21:29 / 21:45）：

```bash
sudo tee /etc/systemd/system/swu-checkin.timer >/dev/null <<'EOF'
[Unit]
Description=Run SWU dormitory check-in three times each evening

[Timer]
OnCalendar=*-*-* 21:10:00 Asia/Shanghai
OnCalendar=*-*-* 21:29:00 Asia/Shanghai
OnCalendar=*-*-* 21:45:00 Asia/Shanghai
AccuracySec=30s
RandomizedDelaySec=0
Persistent=false
Unit=swu-checkin.service

[Install]
WantedBy=timers.target
EOF
```

再创建一个调用 Rust `swu-checkin admin set-credentials` 的根命令封装（同时兼容后续管理凭据与 `--sync-notify`）：

```bash
sudo tee /usr/local/sbin/swu-checkin-set-credentials >/dev/null <<'EOF'
#!/bin/sh
exec /opt/swu-checkin-rust/bin/swu-checkin admin set-credentials "$@"
EOF
sudo chmod 0755 /usr/local/sbin/swu-checkin-set-credentials
sudo systemctl daemon-reload
systemd-analyze verify /etc/systemd/system/swu-checkin*.service /etc/systemd/system/swu-checkin*.timer
```

---

## 4. 安全录入凭据并启用 timer

```bash
sudo swu-checkin-set-credentials
```

账号输入回显，密码无回显二次确认；录入器原子写入 `0600 root:root` 的 `/etc/swu-checkin/credentials.env`，自动执行不提交签到的 `swu-checkin-probe.service`，通过后再按确认启用主 timer。

更换已有凭据前先停用两个 timer 并等待运行中的 service 退出。不要用 `echo` 把密码写入 shell 历史或提交到仓库。

### 可选：学校 OAuth 故障期间配置预置令牌（临时方案）

当学校 OAuth 登录链出现临时故障时，支持与旧版一致的两种应急通道（`SWUDK_USERNAME` 始终必填）：

1. **`credentials.env` 环境变量**：`sudoedit /etc/swu-checkin/credentials.env` 追加 `SWUDK_AUTH_TOKEN=<token>`（保留 `SWUDK_PASSWORD` 以便令牌失效时自动回退）。
2. **导入到 `auth-token-cache`**（不改 `credentials.env`）：
   ```bash
   sudo -u swu-checkin env \
     SWUDK_STATUS_FILE=/var/lib/swu-checkin/status.json \
     SWUDK_USERNAME='<学号>' \
     /opt/swu-checkin-rust/bin/swu-checkin import-token
   # 或标准输入：... /opt/swu-checkin-rust/bin/swu-checkin import-token --stdin
   # 清理缓存：... /opt/swu-checkin-rust/bin/swu-checkin clear-token
   ```

---

## 5. 可选 Telegram / 邮件日汇总

Rust 版内置 `swu-checkin-notify`（指向 `/opt/swu-checkin-rust/bin/swu-checkin` 的软链），支持直接调用 **Telegram Bot API（HTTPS）** 或 **SMTP 邮件**。将配置写入 `0600 root:root` 的 `/etc/swu-checkin/notify.env` 后，使用预检同步通知调度：

```bash
# sudoedit /etc/swu-checkin/notify.env 后执行（先确认凭证与路径权限再启用通知）
sudo swu-checkin-set-credentials --sync-notify
```

| 变量 | 用途 |
| --- | --- |
| `SWUDK_NOTIFY_CHANNEL` | 默认 `telegram`，也支持 `email` |
| `SWUDK_NOTIFY_TARGET` | Telegram 原生会话 ID（纯数字或 `@频道`）或收件邮箱 |
| `SWUDK_TELEGRAM_BOT_TOKEN` | Telegram 必填。直连 Bot API 需要 `<bot_id>:<secret>`，仅写于 root 私有配置 |
| `SWUDK_STATE_DIR` | 读取签到状态，默认 `/var/lib/swu-checkin` |
| `SWUDK_NOTIFY_STATE_DIR` | 专属投递记录目录，默认 `/var/lib/swu-checkin-notify` |
| `SWUDK_NOTIFY_DRY_RUN` | 设为 `1` 时仅校验配置与读权限，不联网、不落盘标记 |
| `SWUDK_NOTIFY_SEND_TIMEOUT` | 发送子进程总超时，默认 120 秒（允许 `30–180` 秒） |

> [!NOTE]
> **既有 OpenClaw 通知主机的无缝迁移说明**：如果当前服务器原本使用 Python 版 + `User=root` + OpenClaw（`notify.env` 中只有 `SWUDK_NOTIFY_TARGET` 而没有 `SWUDK_TELEGRAM_BOT_TOKEN`），升级主签到服务至 Rust `v4.0.0` 时**可以继续保留原有的 `swu-checkin-notify.service` 及 drop-in 不动**——Rust 与 Python 的 `/var/lib/swu-checkin/status.json` 格式（`0640`）完全双向兼容；如果打算改用原生 Bot API 直连通知，补充 `SWUDK_TELEGRAM_BOT_TOKEN` 后再安装 `swu-checkin-notify.service` 并运行 `sudo swu-checkin-set-credentials --sync-notify`。

---

## 6. 验证

```bash
sudo systemctl start swu-checkin-probe.service
systemctl show swu-checkin-probe.service -p Result -p ExecMainStatus
systemctl list-timers swu-checkin.timer swu-checkin-notify.timer --no-pager
sudo -u swu-checkin /opt/swu-checkin-rust/bin/swu-checkin status --file /var/lib/swu-checkin/status.json
sudo journalctl -u swu-checkin-probe.service -n 50 --no-pager
sudo journalctl -u swu-checkin.service -n 100 --no-pager
sudo journalctl -u swu-checkin-notify.service -n 50 --no-pager
```

正式服务创建 `/var/lib/swu-checkin`（`0770 swu-checkin:swu-checkin`），原子写入 `status.json`（`0640`）。`probe` 是 oneshot，正常完成后显示 `inactive (dead)`，应通过 `Result=success` 与 `ExecMainStatus=0` 判断。提交日志前按 [故障排查](docs/troubleshooting.md) 脱敏，严禁泄露 `credentials.env`、`notify.env`、`auth-token-cache` 或 `coordinate-history.json`。

---

## 升级与回滚

### 从旧 Python `v2.4.1` 升级到 Rust `v4.0.0`（可保留回滚路径）

1. 记录旧目标并确认无任务正在运行：
   ```bash
   readlink -f /opt/swu-checkin
   systemctl is-active swu-checkin.service swu-checkin-probe.service swu-checkin-notify.service || true
   ```
2. 按上文第 2 步下载并验证 `v4.0.0` 到 `/opt/swu-checkin-releases/v4.0.0` 并原子更新 `/opt/swu-checkin-rust`（保留原 `/opt/swu-checkin -> .../v2.4.1` 目录）。
3. 备份原 unit 到 `/etc/swu-checkin/*.bak-v2.4.1` 后，切换 `swu-checkin.service` 与 `swu-checkin-probe.service` 至 Rust 路径（如仍沿用 OpenClaw，保留原 `swu-checkin-notify.service` 不变）。
4. `sudo systemctl daemon-reload` → `systemd-analyze verify` → `sudo systemctl start swu-checkin-probe.service` 验证通过。

### 从 Rust 回滚至 Python `v2.4.1`

```bash
sudo systemctl disable --now swu-checkin.timer swu-checkin-notify.timer 2>/dev/null || true
systemctl is-active swu-checkin.service swu-checkin-probe.service swu-checkin-notify.service || true
sudo cp -a /etc/swu-checkin/swu-checkin.service.bak-v2.4.1 /etc/systemd/system/swu-checkin.service
sudo cp -a /etc/swu-checkin/swu-checkin-probe.service.bak-v2.4.1 /etc/systemd/system/swu-checkin-probe.service
sudo systemctl daemon-reload
sudo systemctl start swu-checkin-probe.service
sudo systemctl enable --now swu-checkin.timer
sudo swu-checkin-set-credentials --sync-notify
```

（同日切换通知器时保留 `/var/lib/swu-checkin-notify` 与 `/var/lib/swu-checkin` 中的 `notified-*` / `notify-attempt-*` 防重标记，必要时次日再恢复通知 timer。）

### v4 瑞数 WAF 适配（统一主线）

一条命令装齐 v4 线：`sudo bash deploy/ruishu/install-v4-server.sh`（tag 默认 `v4.0.0`，variant 默认 `with-ocr`；`SWU_PY=/path/to/python` 可指定 ≥ 3.13 的解释器）。脚本校验并解压 Rust 发行包、按 `requirements-v4.txt` 建 `/opt/swu-checkin-v4/venv`、放置 `/opt/swu-checkin-rust-v4/ruishu.py`、拉取 Playwright Chromium、安装 `swu-checkin-v4.{service,timer}` 并 `systemd-analyze verify`；**不自动 `enable` timer**——首次 `start` 即经 `addKqInfo.do` 真实提交，须本人确认后再启用。下方 bash 块为脚本的手动等价步骤，供验收与排错对照：

学校门户升级为瑞数 WAF 后，纯 `requests` 客户端可能被拦截；v4 适配器改用本机 Chromium 在无头模式完成 CAS 登录（含 TAC 滑块）并进入 EMAP 应用页，业务请求经页面自身 jQuery 发出（自动带瑞数签名）。v4 即统一主线：`swu-checkin-v4.service` 取代 `swu-checkin.service` 成为正式签到入口，状态仍写同一 `/var/lib/swu-checkin/status.json`（`0640`），通知器无需改动。

验收与安全契约（v4 适配器内置）：

- **可信来源**：凭据交付前校验页面为 `https://` 且 host 属于 `SWUDK_TRUSTED_HOSTS`（默认 `ywtb.swu.edu.cn`、`ehallxgdt.swu.edu.cn`），非可信来源直接中止；
- **沙箱**：Chromium 保留默认沙箱（不再 `--no-sandbox`），环境不支持沙箱时停止并报告；
- **请假保护**：提交前读取请假记录，未知（malformed）→ `DATA_ERROR` 拒写，已同意请假 → `OnLeave`（5）不提交；
- **单写者**：状态写入前对 `checkin.lock` 取 `flock`，已有写者时记 `ProbePending`（6）退出，不与旧版并发写同一文件；
- **白名单日志**：日志只输出阶段、非敏感状态与耗时，不打印账号、密码、token、坐标或原始业务 body。

验收分级（静态验收与实际系统操作分开）：静态验收（`ruff`、`pytest`、`systemd-analyze verify`、离线合成数据回放）不需要访问学校接口，可在本地完成；对真实系统的操作——`systemctl start swu-checkin-v4.service` 会经 `addKqInfo.do` **真实提交一次签到**——须先取得校方允许并由本人确认，未确认前只做只读检查（`systemctl status`、`journalctl`、`list-timers`）。

目录与权限（P2.8，可复现部署清单）：

| 路径 | 属主 / 权限 | 内容 |
| --- | --- | --- |
| `/opt/swu-checkin-v4/` | `root:root` `0755` | v4 venv 根目录 |
| `/opt/swu-checkin-v4/venv/` | `root:root` `0755` | Python 3.13 venv（`bin/python`、`bin/pip`） |
| `/opt/swu-checkin-rust-v4/ruishu.py` | `root:root` `0755` | v4 适配器（unit `WorkingDirectory`） |
| `/opt/swu-checkin-v4/ms-playwright/` | `root:root` `0755` | Playwright Chromium，unit 设 `PLAYWRIGHT_BROWSERS_PATH` |
| `/etc/swu-checkin/credentials.env` | `root:root` `0600` | `SWUDK_USERNAME` / `SWUDK_PASSWORD` |
| `/var/lib/swu-checkin/` | `swu-checkin:swu-checkin` `0700` | `status.json`（`0640`）、`checkin.lock`、`notified-*` |
| `/etc/systemd/system/swu-checkin-v4.{service,timer}` | `root:root` `0644` | unit 文件 |

依赖锁定（venv freeze，2026-12-30 实测）：`playwright==1.66.1`、`opencv-python-headless==5.1.0.95`、`numpy==2.5.5`、`ddddocr==1.6.1`、`onnxruntime==1.32.0`。复现时以 `requirements-v4.txt` 锁定版本安装，避免 pip 浮动到不兼容版本：

```bash
# 1. 准备 venv（python >= 3.13），依赖版本按 venv freeze 锁定
sudo install -d -m 0755 /opt/swu-checkin-v4
python3.13 -m venv /opt/swu-checkin-v4/venv
/opt/swu-checkin-v4/venv/bin/pip install -r requirements-v4.txt

# 2. 放置适配器与浏览器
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

v4 unit 复用既有 `swu-checkin` 专用用户与 `/var/lib/swu-checkin/status.json`（`0640`），因此通知器无需改动；切换到 v4 后停用旧 `swu-checkin.timer` 即可，回滚时反向操作（恢复 `/etc/swu-checkin/*.bak-*` unit 并重新 enable 旧 timer）。`TimeoutStartSec=600` 为页面加载与状态写入留余量；TAC 循环另受适配器 `SWUDK_TAC_BUDGET`（默认 240 秒）约束，`do_tac` 耗尽即记 `4` 退出，状态写入失败时 `finish()` 返回 `1`，systemd 侧可直接区分“业务失败”与“状态未落盘”。详见 [瑞数 WAF 与 TAC 滑块适配](docs/ruishu-waf.md)。

---

## 故障排查与手动控制

- 停用调度：`sudo systemctl disable --now swu-checkin.timer` / `swu-checkin-notify.timer`
- unit 启动失败：检查 `/opt/swu-checkin-rust` symlink、二进制权限（`0755`）与 `credentials.env`（`0600 root:root`）
- 提示运行锁：已有正式实例在运行，等待退出，不要删除活跃 `checkin.lock`
- 更多排障见 [故障排查](docs/troubleshooting.md)，问题反馈请附版本号、状态码与脱敏日志提交至 [Issues](https://github.com/matchallcode/swu-checkin/issues)。
