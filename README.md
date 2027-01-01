# campus-tools · 西南大学校园工具集（MatchAll 独立维护）

**当前发布的产品是 SWU 查寝打卡（`v4.0.0`，Rust 原生版）。** 同一个仓库还托管教务 / 办事大厅 CLI（`rust/cli/`）与步道乐跑（`py/happyrun/`、`py/runhelper/`）：四个仓库已于 2027-01-01 合并到这里，目录职责、导入来源与「一个 Chrome 套件干多种事」的目标形态见 [仓库布局](docs/repository-layout.md)。

[![CI](https://github.com/campus-tools-swu/campus-tools/actions/workflows/ci.yml/badge.svg)](https://github.com/campus-tools-swu/campus-tools/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/campus-tools-swu/campus-tools)](https://github.com/campus-tools-swu/campus-tools/releases/latest)
[![License](https://img.shields.io/github/license/campus-tools-swu/campus-tools)](LICENSE)

西南大学钉钉查寝工具，现已正式切换为 **Rust 原生跨平台工作区（`v4.0.0`）**：涵盖独立 Linux/macOS/Windows CLI 与通知器、Slint 原生 Windows 桌面版 / macOS 桌面预览版、Linux systemd timer 与 GitHub Actions 自动调度。全端共用严格 `Fail-Closed` 的认证与签到业务核心，安装包体积相比原 Python 基线缩减 **80%–88%**。

> [!IMPORTANT]
> 这是由 [MatchAll](https://github.com/matchallcode) 独立维护的非官方社区项目，源自 [Sorynthia/swu-checkin](https://github.com/Sorynthia/swu-checkin)。MatchAll 自有源码、原创应用标志和界面线条图标采用非商业许可（根 [`LICENSE`](LICENSE)），桌面端 UI（仅 `crates/swu-desktop`）采用 `Slint Royalty-free 2.0`，上游与三方依赖保留各自开源许可。路线、发布和支持均由当前仓库独立负责；它不代表西南大学、钉钉或原上游作者。

---

## 这个仓库现在干两件事

一句话：**打卡是「装完别管」，乐跑是「每天两下」。** 下表最后一列区分「已合并」与「已验收」，别把它们混起来读。

| | 查寝打卡 | 步道乐跑 |
| --- | --- | --- |
| 谁触发 | systemd timer（服务器）或桌面版计划任务 | 人 |
| 自动 / 手动 | **自动** | **手动**（乐跑不做定时任务） |
| 现在能敲什么 | `swu-checkin probe` / `status` / `run`；瑞数适配线 `deploy/ruishu/ruishu.py` | `python3 deploy/lpt/lpt.py doctor` / `login` / `gen` / `push` / `verify`（Windows：`py -3 deploy\lpt\lpt.py …`） |
| 成功判据（唯一来源） | [`contracts/checkin-status-v1.json`](contracts/checkin-status-v1.json)：必须回读 `QD_INFO.HAS_QD == "1"`，接口返回成功不算 | [`contracts/run-record-status-v1.json`](contracts/run-record-status-v1.json)：**上传成功 ≠ 学校有效记录** |
| 真实状态 | 生产在用（服务器 timer 每晚窗口内触发 5 次） | 命令、契约与离线测试已就绪；**真实账号线上尚未验收** |

### 查寝打卡怎么干

**第一次（Linux 服务器，照抄就行）**

```bash
sudo bash deploy/ruishu/install-v4-server.sh                   # 1. 装：Rust 包 + venv + Chromium + unit（只装，不开定时）
sudo systemctl start swu-checkin-v4.service                    # 2. 试一次（注意：这一步是真实提交，不是演练）
sudo journalctl -u swu-checkin-v4.service -n 20 --no-pager     # 3. 看日志（不会出现账号 / 密码 / token / 坐标）
systemctl list-timers swu-checkin-v4.timer --no-pager          # 4. 看清下一次触发时间
sudo systemctl enable --now swu-checkin-v4.timer               # 5. 看准了再开定时，之后就不用管了
```

**看什么算成功**：日志里出现 TAC 通过、`getKqInfo code=0`、`status recorded: [...]` 且 `Result=success`；`sudo cat /var/lib/swu-checkin/status.json` 里 `successful` 为 `true`。若记 `3`（TAC 12 轮没过，登录失败）属正常保护，**不要盲目连续重跑**。

**平时想知道今天怎么样**

```bash
swu-checkin status   # 读本地 status.json，并用退出码告诉脚本今天怎么样
swu-checkin probe    # 只读体检：请假 / 任务 / 是否已完成 / 位置核验，不提交
swu-checkin run      # 手动提交当日查寝（提交后仍会回读学校接口确认）
```

- **定时**：`swu-checkin-v4.timer` 在 **21:10 / 21:29 / 21:45 / 22:30 / 23:00**（Asia/Shanghai）触发（学校开窗实测 21:00–23:30，第一个时点留了开窗余量，后四个是兜底）；通知由 `swu-checkin-notify.timer` 在 **23:35** 发一次。
- **Windows / macOS 想让它自己打卡**：装 Setup 安装版或 Portable 免安装版，在桌面版里开计划任务（Windows 走原生 `ITaskService`，定时触发不弹黑框）；学校认证挂了时用「钉钉扫码登录」或「导入令牌 / Cookie」应急。见 [Windows 桌面版](docs/windows-desktop.md)、[免安装版](docs/windows-portable.md) 与 [macOS 预览](docs/macos-desktop.md)。
- 深入：[Linux systemd 部署](DEPLOYMENT.md)、[瑞数 WAF 与 TAC 滑块适配](docs/ruishu-waf.md)、[纯 HTTP 主线](docs/http-mainline.md)、[CLI 与状态码参考](docs/cli-reference.md)。

### 步道乐跑怎么干

第一次用按这个顺序（`<...>` 是要你填的）：

```bash
python3 deploy/lpt/lpt.py doctor                               # 1. 离线自检：配置 / 轨迹 / token 权限
read -rs TOKEN && export SWU_LPT_TOKEN="$TOKEN"                 # 2. 仅登录态过期时要做，别让 token 进 shell 历史
python3 deploy/lpt/lpt.py login                                 #    写入登录态（token 文件自动 0600）
python3 deploy/lpt/lpt.py gen                                   # 3. 生成今天的待上传记录（不联网；--date 可补历史）
python3 deploy/lpt/lpt.py push                                  # 4. 上传 + 立即回查学校侧
python3 deploy/lpt/lpt.py verify                                # 5. 结论：它说 school_recorded 才算成
```

**看什么算成功**：只有 `verify` 给出 `school_recorded`（退出码 `0`）**并且学校 App 里能看到这条记录**。`push` 返回 `0` 之外的一切现象都不作结论。

**各平台怎么敲**（同一个脚本，只是解释器写法不同；需要 Python ≥ 3.11，仓库按 3.13 测试，**零第三方依赖**）

| 平台 | 写法 | 注意点 |
| --- | --- | --- |
| Linux / macOS | `python3 deploy/lpt/lpt.py <命令>` | `doctor` 会检查 token 文件是否 `0600` |
| Windows 10/11 | `py -3 deploy\lpt\lpt.py <命令>`（或 `python deploy\lpt\lpt.py …`） | 跳过权限检查（Windows 的 `chmod` 只映射只读位）；账本落在 `%USERPROFILE%\.local\state\swu-lpt\` |

- 平时一天就两个动作：`gen` 一次、`push` 一次。
- `push` 给出 `2 upload_unconfirmed`（上传已受理、学校侧还没记录）时**不要重传**——重复上传会被平台判重复，等几分钟只跑 `verify`。
- 名字要说准：目标形态写作 `swu lpt …`，但**当前实际入口就是上面这行 `python3 deploy/lpt/lpt.py`**（`rust/cli` 的 `swu` 里还没有 `lpt` 子命令）。
- 逐步操作与各退出码含义见 [`deploy/lpt/README.md`](deploy/lpt/README.md)（含「首次真实验收」runbook、平台差异与当前边界）。

### 两件事共用的三条规矩

1. **业务码只有一个来源**：`contracts/*.json`。改实现不改契约（或反过来）都会被 `tests/test_contracts.py` 拦住。
2. **两边都在 CI 里**：主链由必需的 `quality` 把关；并入的 `rust/cli`、`py/happyrun`、`py/runhelper` 由 `imported-quality` 按改动路径把关。
3. **许可不统一**：根是 MatchAll 非商业许可，但 `rust/cli/` 是 AGPL-3.0、`py/runhelper/` 与 `deploy/xgdt/` 是 MIT——**根 `LICENSE` 不代表整个仓库**，逐目录判定见 [仓库布局](docs/repository-layout.md)。

---

## AI Agent 辅助部署（推荐）

想直接让你的 AI Agent（**Antigravity / Claude Code / Codex / OpenClaw / Cursor**）帮你检查环境、下载校验、安装或从旧版无缝升级？

👉 直接打开 **[AI Agent 辅助部署指南（`docs/agent-deployment.md`）](docs/agent-deployment.md)**，复制对应场景的提示词发给你的 Agent 即可（内建安全防泄密、SHA-256 核验、只读 probe 先行与回滚保护规范）。

现在共 **8 个场景**：场景一~六是自动打卡（Linux 服务器、Windows、macOS、GitHub Actions、日常巡检、v4 瑞数适配），**场景七~八是步道乐跑**（Linux·macOS 与 Windows 的手动上传，含「`push` 给出 2 不许重传」这类硬规则）。

---

## 核心特性与 Rust 架构优化

- **单文件零依赖交付，体积缩减 80%–88%**：Windows 含 OCR 便携版 ≤ 35 MiB、Linux 含 OCR CLI ≤ 25 MiB（零 OCR 版仅 ~2.6 MiB）、macOS `.app` 含 OCR ≤ 35 MiB，彻底无需在终端部署 Python、`uv` 或虚拟环境。
- **懒加载 OCR 与运行期供应链防篡改**：桌面端与 `with-ocr` CLI 内置 `ddddocr 1.6.1` 同源模型与 `ONNX Runtime 1.23.2`（`OnceLock` 按需懒加载，`status`、`notify` 或已持有有效缓存 token 时完全不加载 ORT），打开模型前强制执行防符号链接句柄检查与 `SHA-256` 校验。
- **原生桌面与无黑框定时调度**：Windows / macOS 采用 Slint `1.16.1` 中文原生窗口；Windows 通过原生 COM `ITaskService` 探测计划任务并在入口短路 `--scheduled`，彻底消除定时触发控制台黑框，并与 `v2.4.1` 共用安装 ID 和 `%LOCALAPPDATA%\SWUCheckin` 凭据目录。
- **内置无浏览器应急授权（CLI / 桌面端）**：CLI 新增 `qr-login`（纯终端 UTF-8 二维码扫码，单次上限 120 秒）与 `import-cookie`（适配 Safari 与短信/邮箱验证码登录，仅内存提取白名单 CAS Cookie 换取令牌后立即丢弃），Windows / macOS 桌面端内置「钉钉扫码登录」、「导入令牌/Cookie…」与「清除临时令牌」。均纯 HTTPS 直连并校验 `student_id == SWUDK_USERNAME`，绝不自动读取系统浏览器 Cookie 数据库；所得 `fighter-auth-token` 实测有效期约 **2 小时**，仅作学校统一认证故障期应急，日常定时仍应使用账号密码。
- **v4 瑞数 WAF 适配（Chromium 方案）**：`deploy/ruishu/ruishu.py` 启动无头 Chromium 完成 CAS 登录（TAC 滑块由 OpenCV 孔检测定位），进入 EMAP 应用页后经页面自身 jQuery 发出业务请求（天然带瑞数签名）；复用 `swu-checkin` 专用用户与 `/var/lib/swu-checkin/status.json`，与 Rust CLI 共存互不替换，详见 [瑞数 WAF 与 TAC 滑块适配](docs/ruishu-waf.md)。
- **跨版本兼容与安全边界**：
  - 提交后严格回读学校接口确认，HTTP 200 不会直接判为成功；
  - 动态发现并校验 SWU OAuth/CAS 登录链，异常主机/重定向/结构均 Fail-Closed；
  - 日志全脱敏，严禁输出账号、密码、验证码、token、ticket、OAuth 回调或宿舍坐标；
  - Rust 与 Python `v2.4.1` 共享同一套 `status.json`（`0640`）、`coordinate-history.json`（`0600`）、`auth-token-cache` 和跨进程锁（POSIX `flock` / Windows `LockFileEx`），支持无缝升级与分钟级回滚。

---

## 版本与下载

> 仓库已于 2027-01-01 从 `matchallcode/swu-checkin` transfer 并改名为 `campus-tools-swu/campus-tools`；旧地址与旧 release 资产链接均已 **301** 重定向，21 个历史 release（含最后一个 APK `SWUCheckin-2.0.3-android.apk`，随 v3.1.1 发布）都保留。

当前源码与最新正式版为 **`v4.0.0 · MatchAll`**，下载见 **[Latest Release](https://github.com/campus-tools-swu/campus-tools/releases/latest)**，完整变更与修复细节见 **[v4.0.0 发布说明](docs/releases/v4.0.0.md)**、[v3.1.0 发布说明](docs/releases/v3.1.0.md)、[v3.0.1 发布说明](docs/releases/v3.0.1.md) 与 [v3.0.0 发布说明](docs/releases/v3.0.0.md)。末代 Python 实现与历史脚本已归档至分支 `archive/python-v2.4.1` 与标签 [`v2.4.1`](https://github.com/campus-tools-swu/campus-tools/releases/tag/v2.4.1)（连同 `rust-v2.4.1-pre.1` 作为历史/回滚归档保留）。

| 平台 | 推荐下载文件名 | 说明 |
| --- | --- | --- |
| **Windows 10/11 x64（安装版）** | `SWUCheckin-4.0.0-win-x64-Setup.exe` | 内置 OCR 与 CLI、DPAPI 保存、可选 `SWUCheckin-Desktop` 无黑框定时；未代码签名，详见 [桌面指南](docs/windows-desktop.md) |
| **Windows 10/11 x64（免安装版）** | `SWUCheckin-4.0.0-win-x64-Portable.zip` | 全部解压即可运行；与安装版共用用户目录和锁，详见 [免安装指南](docs/windows-portable.md) |
| **macOS 15（预览版）** | `SWUCheckin-4.0.0-macos15-{arm64,x86_64}-preview.zip`<br>`swu-checkin-4.0.0-macos15-{arm64,x86_64}.tar.gz` | 原生分架构 `.app`（含 OCR）与独立 CLI；可选系统钥匙串、内存 token、无后台任务、ad-hoc 未公证预览，详见 [macOS 指南](docs/macos-desktop.md) |
| **Linux 服务器 / CLI** | `swu-checkin-4.0.0-linux-{x86_64,aarch64}-with-ocr.tar.gz`<br>`swu-checkin-4.0.0-linux-{x86_64,aarch64}-no-ocr.tar.gz` | `GLIBC_<=2.28`，含 `swu-checkin` 与 `swu-checkin-notify`（Telegram Bot API / SMTP）；详见 [服务器部署](DEPLOYMENT.md) |

> 仅公开发布页中列出的文件为官方交付资产，下载后务必用同页 `SHA256SUMS.txt` 核对哈希。本工具沿用学校记录的寝室坐标，不测量真实 GPS，仅可在本人确实在寝且符合学校规定时启用正式签到。
>
> [!NOTE]
> **Android 通路已弃用（2027-01-01）**：仓库不再包含 `android/`、`scripts/android/`、`packaging/android/` 与 `crates/swu-android-ffi`，也不再构建模拟器矩阵。最后一个 APK `SWUCheckin-2.0.3-android.apk` 随 [v3.1.1](docs/releases/v3.1.1.md) 发布，`v4.0.0` 起发行包已不含 Android 资产；[Android 手动客户端](docs/android-client.md) 与 [运行环境验收](docs/android-feasibility.md) 保留为历史实现记录。

---

## 选择运行方式

| 场景 | 推荐方式 | 特点 |
| --- | --- | --- |
| 想让 AI Agent 全自动帮你部署 | [AI Agent 辅助部署](docs/agent-deployment.md) | 复制提示词即可安全完成下载校验、部署/升级与只读探活 |
| 先在本机验证账号与接口 | [快速上手（CLI）](docs/quickstart.md) | 下载单文件 CLI 或从源码编译，`setup` / `probe` 只读检查后再正式 `run` |
| 长期在线 Linux 主机 | [Linux systemd 部署](DEPLOYMENT.md) | Rust 原生二进制、`GLIBC_<=2.28`、隔离权限、晚间三次调度、可选 Telegram/邮件汇总 |
| Windows 中文窗口 / 自动任务 | [Windows 桌面版](docs/windows-desktop.md) | 独立 EXE（≤ 35 MiB）、默认不联网、无黑框 `--scheduled`、可原地升级 |
| macOS 中文窗口预览 | [macOS 桌面预览](docs/macos-desktop.md) | 原生分架构 `.app`、系统钥匙串保存、无后台任务、ad-hoc 未公证 |
| 门户被瑞数 WAF 拦截 | [瑞数 WAF 适配（v4）](docs/ruishu-waf.md) | 无头 Chromium + OpenCV 过 TAC 滑块，业务请求经页面 jQuery 带瑞数签名，与 Rust 版共存 |
| 无自己服务器 | [GitHub Actions](GITHUB_ACTIONS.md) | fork 即用，自动拉取 `v4.0.0` Rust CLI 运行；支持多账号与邮件告警（cron 可能有延迟） |

---

## 常用 CLI 命令

Linux / macOS 解压发行包中的 `bin/swu-checkin`，或 Windows 安装目录下的 `swu-checkin.exe`：

```bash
swu-checkin setup          # 交互式只读配置检查，不保存密码
swu-checkin doctor         # 7 项只读诊断，不读写 token cache
swu-checkin probe          # 登录并只读检查当前业务状态，不提交
swu-checkin run            # 正式签到；有瞬时失败重试和运行锁
swu-checkin status         # 只读本地状态文件，不发网络请求
swu-checkin qr-login       # 终端绘制钉钉二维码扫码登录（≤120 秒），校验学号后写入缓存
swu-checkin import-cookie  # 交互读取浏览器 CAS Cookie 换取令牌（仅内存使用、不落盘）
swu-checkin run --json     # 完成业务执行时输出 schema v1 JSON
swu-checkin probe --json   # probe 的 schema v1 JSON，不提交签到
```

完整参数、环境变量、JSON 字段和退出码（`0`–`6`）语义见 [CLI 与状态码参考](docs/cli-reference.md)。

---

## 状态码一览

| 代码 | 含义 | 正式签到是否正常终态 |
| ---: | --- | :---: |
| 0 | 今日无签到记录 | 否 |
| 1 | 签到成功 | 是 |
| 2 | 今日已签到 | 是 |
| 3 | 账号或密码验证失败 | 否 |
| 4 | 网络错误或服务端数据异常 | 否 |
| 5 | 请假中，跳过签到 | 是 |
| 6 | probe 检测到待签到任务，未提交 | 仅 probe 正常 |

状态 `4` 为 Fail-Closed 聚合状态，诊断仅记录脱敏固定分类（`请求超时`、`连接异常`、`HTTP 503`、`业务码已返回`、`响应结构异常`），不落盘敏感响应正文。排查指南见 [故障排查](docs/troubleshooting.md)，安全架构见 [安全模型](docs/security.md) 与 [OAuth 登录发现说明](docs/oauth-login-discovery.md)。

---

## 从源码构建与质量门禁

```bash
# 1. Rust 工作区校验（MSRV 1.89）
cargo fmt --all -- --check
cargo clippy --locked --workspace --all-targets -- -D warnings
cargo test --locked --workspace --all-targets
cargo +1.89.0 check --locked --workspace
cargo deny --frozen check

# 2. CI / 发布工具与多语言回归测试（uv 0.12.15 + Python 3.13）
uv sync --locked --all-groups --python 3.13
uv run --locked pytest -q
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy scripts/release/stage_rust_assets.py scripts/release/verify_release_tag.py scripts/rust/prepare_ocr_assets.py tests/test_rust_release_staging.py
uv lock --check
```

开发规范、CI 门禁与 Release 发布流程详见 [开发、CI 与发布](docs/development.md)、[Rust 切换计划](docs/releases/rust-cutover-plan.md) 与 [跨平台验收清单](docs/releases/rust-acceptance-checklist.md)。

---

## 文档导航

- **[AI Agent 辅助部署指南](docs/agent-deployment.md)**：给 AI Agent 使用的标准化安全部署与升级提示词
- [快速上手](docs/quickstart.md) / [CLI 与状态码参考](docs/cli-reference.md)
- [Windows 桌面版](docs/windows-desktop.md) / [Windows 免安装版](docs/windows-portable.md) / [旧脚本迁移](docs/windows.md)
- [macOS 桌面预览](docs/macos-desktop.md)
- [服务器部署（systemd）](DEPLOYMENT.md) / [GitHub Actions 指南](GITHUB_ACTIONS.md)
- [瑞数 WAF 与 TAC 滑块适配（v4）](docs/ruishu-waf.md)：无头 Chromium 过 TAC 滑块、EMAP 业务请求经页面 jQuery
- [故障排查](docs/troubleshooting.md) / [安全模型](docs/security.md) / [OAuth 登录发现](docs/oauth-login-discovery.md)
- [v4.0.0 发布说明](docs/releases/v4.0.0.md) · [v3.1.0 发布说明](docs/releases/v3.1.0.md) · [v3.0.1 发布说明](docs/releases/v3.0.1.md) · [v3.0.0 发布说明](docs/releases/v3.0.0.md) · [v2.4.1（末代 Python）](docs/releases/v2.4.1.md) · [Rust 切换计划](docs/releases/rust-cutover-plan.md) · [跨平台验收清单](docs/releases/rust-acceptance-checklist.md)
- [状态契约](contracts/README.md)：查寝业务码 / 退出码与乐跑记录状态的唯一来源，改实现必须同步改 `tests/test_contracts.py`
- [仓库布局（单仓库整合后）](docs/repository-layout.md)：`crates/`、`rust/cli/`、`py/happyrun/`、`py/runhelper/` 的职责、导入来源与「一个 Chrome 套件」目标形态
- [开发、CI 与发布](docs/development.md) / [贡献指南](CONTRIBUTING.md) / [维护与归属](MAINTAINERS.md)

## 支持、署名与许可证

- 权威仓库：[campus-tools-swu/campus-tools](https://github.com/campus-tools-swu/campus-tools)
- 版本发布：[GitHub Releases](https://github.com/campus-tools-swu/campus-tools/releases)
