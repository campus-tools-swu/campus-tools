# 仓库布局（单仓库整合后）

本仓库 `campus-tools-swu/campus-tools` 由四个仓库合并而来，目标是**一个 `swu` 命令 + 一个 Chrome 会话容器，覆盖查寝打卡、教务与步道乐跑**。

## 目录职责

| 路径 | 内容 | 状态 |
| --- | --- | --- |
| `crates/`、`deploy/`、`tests/`、`scripts/` | 查寝打卡：Rust 工作区（6 crates）、systemd 单元、v4 瑞数适配与纯 HTTP 主线 | **主线，路径不变** |
| `rust/cli/` | 教务 / 办事大厅 / 宿舍水电的 Rust workspace（原 `swu-cli`，9 crates，独立 workspace） | 已并入，尚未与 `crates/` 合并 |
| `py/happyrun/` | 步道乐跑：协议研究、契约、调度服务、Windows 交付（原 `swu-happyrun`） | 已并入，待收敛 |
| `py/runhelper/` | 同学的乐跑 + 查寝实现（`rebornnight/run-helper`，MIT） | 已并入，内核待移植进主链 |
| `docs/` | 打卡侧文档（本次整合保持原位） | 主线 |

## 导入来源与可追溯性

| 目录 | 上游 | 导入时的上游 commit | 提交数 |
| --- | --- | --- | --- |
| `rust/cli/` | `matchallcode/swu-cli` | `99b7dd6`（2026-12-26） | 12 |
| `py/happyrun/` | `matchallcode/swu-happyrun` | `c80b670`（2026-12-18） | 213 |
| `py/runhelper/` | `rebornnight/run-helper`（MIT，见 `py/runhelper/LICENSE`） | `18b622e`（2026-12-30） | 22 |

三者都用 `git filter-repo --to-subdirectory-filter` 改路径后以 `--allow-unrelated-histories` 合并，**原历史完整可读**（`git log -- py/runhelper`）。导入时统一排除了各自的 `.github/`（workflow 由本仓库根 `.github/` 统一提供）。

## 工具作用域约定

- **Rust**：根 `Cargo.toml` 的 workspace 只含 `crates/*`（6 个）；`rust/cli/` 是**独立 workspace**，构建要 `cd rust/cli`，两侧同名 crate（`swu-core`/`swu-notify`/`swu-ocr`/`swu-cli`）暂不合并。
- **Python**：`pyproject.toml` 的 `[tool.ruff] extend-exclude` 排除了三个导入目录，外来代码保持上游原样，不参与本仓库 lint/format；`pytest` 的 `testpaths = ["tests"]` 只跑打卡测试。
- **导入代码要动就先「移植进主链」**（改成本仓库风格 + 补契约测试），不要在原地顺手格式化。

## CI 覆盖缺口（重要）

导入时排除了各自的 `.github/`，所以 **`rust/cli`、`py/happyrun`、`py/runhelper` 的测试目前都不在本仓库 CI 内**；本仓 CI 只对打卡主链与 `contracts/` 负责。细节与后续加 job 的做法见 [开发与发布 · 第 10 节](development.md#10-单仓库导入项目的-ci-覆盖缺口)。

## 「一个 Chrome 套件」的目标形态

```
swu-browser.service      唯一 Chrome 实例：持久 profile、CDP 127.0.0.1:9222、专用用户、无头
  ├─ swu checkin …       自动（systemd timer 五时点）：纯 HTTP 主线优先，瑞数改版才借 Chrome 兜底
  ├─ swu lpt …           手动：login（扫微信码）→ gen → push → verify（回查学校有效记录）
  └─ swu jw …            教务/办事大厅：纯 HTTP，本来就不需要 Chrome
```

要点：**Chrome 只负责登录态与瑞数兜底**，业务一律走接口。打卡（`crates/` + `deploy/`）与 `py/runhelper/xgdt_checkin.py` 是同一套结论的两种实现（都用页面上下文发请求绕过瑞数 412），乐跑内核（`protocol`/`crypto_util`/`run_replica`/`runner`/`storage`）完全不依赖浏览器。互斥由文件锁负责，提交类动作串行。
