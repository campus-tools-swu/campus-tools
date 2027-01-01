# 仓库布局（单仓库整合后）

本仓库 `campus-tools-swu/campus-tools` 由四个仓库合并而来，目标是**一个 `swu` 命令 + 一个 Chrome 会话容器，覆盖查寝打卡、教务与步道乐跑**。

## 目录职责

| 路径 | 内容 | 许可 | 状态 |
| --- | --- | --- | --- |
| `crates/`、`deploy/`、`tests/`、`scripts/` | 查寝打卡：Rust 工作区（6 crates）、systemd 单元、v4 瑞数适配与纯 HTTP 主线 | MatchAll 非商业源码共享许可 1.0 | **主线，路径不变** |
| `rust/cli/` | 教务 / 办事大厅 / 宿舍水电的 Rust workspace（原 `swu-cli`，9 crates，独立 workspace） | **AGPL-3.0**（`rust/cli/LICENSE`） | 已并入，尚未与 `crates/` 合并；其独立 `release.yml` 也随 `.github/` 排除而未接入 |
| `py/happyrun/` | 步道乐跑：协议研究、契约、调度服务、Windows 交付（原 `swu-happyrun`） | 无独立 LICENSE，随根许可 | 已并入，待收敛 |
| `py/runhelper/` | 同学的乐跑 + 查寝实现（`rebornnight/run-helper`） | **MIT**（`py/runhelper/LICENSE`） | 已并入，内核待移植进主链 |
| `deploy/xgdt/` | 学工平台纯 HTTP 通路的 vendored 代码（`Sorynthia/swu-checkin`） | **MIT**（见 `deploy/xgdt/VENDORED.md`） | vendored |
| `deploy/lpt/` | 步道乐跑手动上传 CLI（`doctor` / `login` / `gen` / `push` / `verify`），状态语义取自 `contracts/run-record-status-v1.json` | 随根许可 | 已实现，线上待验收 |
| `docs/`、`contracts/` | 打卡侧文档与跨实现状态契约 | 随根许可 | 主线 |

## 许可不能想当然

单仓库里现在**并存四种许可**：根 `LICENSE` 是 MatchAll 非商业源码共享许可 1.0，但 `rust/cli/` 是 **AGPL-3.0**、`py/runhelper/` 与 `deploy/xgdt/` 是 **MIT**、`py/happyrun/` 没有独立 LICENSE（同一作者，随根许可）。

因此：**根目录的 `LICENSE` 不代表整个仓库**，任何再分发都要按上表逐目录判定；把 `rust/cli` 的代码搬进主链（或反向）会改变那部分代码的许可，属于**需要单独决定的事**，不能顺手做。

## 导入来源与可追溯性

| 目录 | 上游 | 导入时的上游 commit | 提交数 |
| --- | --- | --- | --- |
| `rust/cli/` | `campus-tools-swu/swu-cli`（导入时为 `matchallcode/swu-cli`） | `99b7dd6`（2026-12-26） | 12 |
| `py/happyrun/` | `campus-tools-swu/swu-happyrun`（导入时为 `matchallcode/swu-happyrun`） | `c80b670`（2026-12-18） | 213 |
| `py/runhelper/` | `rebornnight/run-helper`（MIT，见 `py/runhelper/LICENSE`） | `18b622e`（2026-12-30） | 22 |

三者都用 `git filter-repo --to-subdirectory-filter` 改路径后以 `--allow-unrelated-histories` 合并，**原历史完整可读**（`git log -- py/runhelper`）。导入时统一排除了各自的 `.github/`（workflow 由本仓库根 `.github/` 统一提供）。

## 工具作用域约定

- **Rust**：根 `Cargo.toml` 的 workspace 只含 `crates/*`（6 个）；`rust/cli/` 是**独立 workspace**，构建要 `cd rust/cli`，两侧同名 crate（`swu-core`/`swu-notify`/`swu-ocr`/`swu-cli`）暂不合并。
- **Python**：`pyproject.toml` 的 `[tool.ruff] extend-exclude` 排除了三个导入目录，外来代码保持上游原样，不参与本仓库 lint/format；`pytest` 的 `testpaths = ["tests"]` 只跑打卡测试。
- **导入代码要动就先「移植进主链」**（改成本仓库风格 + 补契约测试），不要在原地顺手格式化。

## CI 覆盖

导入时排除了各自的 `.github/`，因此 `ci.yml` 用一个 `imported-quality` job 接管这三个目录：按 PR 实际改到的目录**选择性运行**（`push` 全跑），结果并入必需的 `quality` 汇总。主链门禁本身仍然不跑它们的测试（happyrun 一次 6 分 47 秒），命令与实测数字见 [开发与发布 · 第 10 节](development.md#10-单仓库导入项目的-ci-覆盖)。

## 「一个 Chrome 套件」的目标形态

```
swu-browser.service      唯一 Chrome 实例：持久 profile、CDP 127.0.0.1:9222、专用用户、无头
  ├─ swu checkin …       自动（systemd timer 五时点）：纯 HTTP 主线优先，瑞数改版才借 Chrome 兜底
  ├─ swu lpt …           手动：login（扫微信码）→ gen → push → verify（回查学校有效记录）
  │                      现由 `deploy/lpt/lpt.py` 提供（Python 标准库；真实账号首次上传后要用 verify 确认 school_recorded）
  └─ swu jw …            教务/办事大厅：纯 HTTP，本来就不需要 Chrome
```

要点：**Chrome 只负责登录态与瑞数兜底**，业务一律走接口。打卡（`crates/` + `deploy/`）与 `py/runhelper/xgdt_checkin.py` 是同一套结论的两种实现（都用页面上下文发请求绕过瑞数 412），乐跑内核（`protocol`/`crypto_util`/`run_replica`/`runner`/`storage`）完全不依赖浏览器。互斥由文件锁负责，提交类动作串行。

## 组织里还有哪些仓

`campus-tools-swu` 组织下除了本仓，另有三个**独立产品**（2027-01-01 transfer 进组织，旧地址 301）：

| 仓库 | 许可 | 为什么不折叠进本仓 |
| --- | --- | --- |
| [`swu-notice`](https://github.com/campus-tools-swu/swu-notice) | AGPL-3.0 | 通知聚合索引 + 公开 AI Agent（MCP / CLI / SKILL），有独立域名与每 6 小时的 R2 同步 workflow |
| [`swu-busmini`](https://github.com/campus-tools-swu/swu-busmini) | MIT | 微信小程序形态，不是 `swu` 命令的一部分 |
| [`swu-computerscience`](https://github.com/campus-tools-swu/swu-computerscience) | MIT | 课程与算法学习记录，不是工具 |

「一个 Chrome 套件」的范围只覆盖打卡、教务 CLI 与步道乐跑；上表三个是校园生态的其他部分，各自留独立 CI 与部署回路。两个源仓 `swu-cli`、`swu-happyrun` 的代码已进本仓，**独立仓于 2027-01-01 归档（archived，只读）**；彻底删除需要 token 具备 `delete_repo` scope，未授予期间保持只读归档。因为 GitHub 删除仓库**不留重定向**，issue 讨论与未合并 PR 的 diff 已先导出到 [存档](archive/README.md)；外部同学的 `rebornnight/run-helper` 不在组织内，保留原处作上游对照。
