# `deploy/lpt` —— 步道乐跑手动上传（`swu lpt`）

乐跑与查寝不同：**不做定时任务**，由人手动生成并上传记录。这个 CLI 是 `py/runhelper/`（同学的实现，MIT，保持上游原样）与 `py/happyrun/` 之外的**主链实现**——协议常量与「用真实轨迹生成记录」的思路移植自 `py/runhelper/{protocol,crypto_util,run_replica,storage}.py`，但状态语义直接落在本仓库的契约上。

状态契约：<https://github.com/campus-tools-swu/campus-tools/blob/main/contracts/run-record-status-v1.json>。核心不变式一句话：**上传请求成功不等于学校有效记录**。

## 用法

```bash
python3 deploy/lpt/lpt.py doctor                      # 离线自检：配置、轨迹、本地权限
python3 deploy/lpt/lpt.py login --token <微信登录态>   # 过期时人工扫码后写入
python3 deploy/lpt/lpt.py gen                          # 按真实轨迹生成今天的待上传记录（--date 可指定）
python3 deploy/lpt/lpt.py push                        # 上传并立即回查学校侧
python3 deploy/lpt/lpt.py verify                      # 只回查，不上传
```

`gen` 不写 `--date` 就是今天；日期写法必须是 `YYYY-MM-DD`，`2027-1-1` 会被直接拒绝（账本按字符串存日期，松写法会多出一份互不相认的记录）。

全局参数放在子命令**前面**：`--json` 输出 JSON 信封、`--state-dir` 换账本目录、`--trace-dir` 换轨迹目录。

## 五个命令在做什么

| 命令 | 行为 | 是否访问网络 |
| --- | --- | :---: |
| `doctor` | 检查 API base、账本目录可写、token 是否存在且权限为 `0600`、三份轨迹文件可读 | 否 |
| `login` | 从 `--token` 或 `SWU_LPT_TOKEN` 取登录态，写入账本目录的 `token` 文件（`0600`） | 是 |
| `gen` | 读取轨迹点列表（`{"a": 纬度, "o": 经度, "s": 速度}`），按大圆距离累加里程，写一条 `generated` 记录 | 否 |
| `push` | 上传 → **立即回查** → 回查见记录才算 `school_recorded`；`--recheck-only` 只回查 | 是 |
| `verify` | 只回查学校侧记录 | 是 |

## 业务码与退出码

业务码位由契约定义，`tests/test_lpt.py` 会逐项对齐，改契约不改代码会直接测试红。

| code | status | 含义 | 退出码 | 允许重传 |
| ---: | --- | --- | ---: | :---: |
| 0 | `school_recorded` | 回查确认学校已有该条有效记录 | 0 | 否 |
| 1 | `not_logged_in` | 登录态缺失或过期 → **需要扫码** | 1 | — |
| 2 | `upload_unconfirmed` | 上传已受理但学校尚未记录 → **只能重查** | 2 | 否 |
| 3 | `duplicate` | 平台已存在该记录，无害终态 | 0 | 否 |
| 4 | `rejected` | 平台拒绝（配速、距离、时长、时间窗） | 3 | 是 |
| 5 | `not_generated` | 没有待上传记录 | 4 | — |
| 6 | `data_error` | 配置或数据错误 | 5 | 是 |

「只能重查、不得重传」是代码行为而不是文档约定：`upload_unconfirmed` 的账本行处于 `pending_recheck`，此时不带 `--recheck-only` 的 `push` **不会**再发上传请求，直接返回 `upload_unconfirmed`。

## 环境变量

| 变量 | 默认 | 用途 |
| --- | --- | --- |
| `SWU_LPT_BASE_URL` | `https://api2.lptiyu.com/v3/api.php` | 平台 API base |
| `SWU_LPT_TOKEN` | 无 | `login` 读取的登录态 |
| `SWU_LPT_STATE_DIR` | `~/.local/state/swu-lpt` | 账本 `ledger.sqlite3` 与 `token` 所在目录 |
| `SWU_LPT_TRACE_DIR` | `deploy/lpt/traces` | 轨迹 JSON 目录 |

## 首次真实验收（runbook）

按顺序做，每步都有明确的「算过」标准；任何一步给出非零退出都**不要跳过继续**。

1. `login --token <微信登录态>` → `doctor` 应报 `token_present: true` 且 `token_mode: "0600"`。
   登录态过期也走这一步（平台是微信扫码，CLI 只能人工拿到 token 再写入）。
2. `verify` → 只读地列出学校侧已有记录；这一步不该改账本，也不该出现「已上传」字样。
3. `gen --date <当天>` → 里程应在 2 km 上下（first 2045 / second 1990 / third 2086 m）；
   里程或时长明显不对就先别 `push`，配速规则会直接拒。
4. `push` → 按退出码决定下一步：
   - `0`（`school_recorded` / `duplicate`）：完成；
   - `2`（`upload_unconfirmed`）：**不要重传**，等几分钟只跑 `verify`；
   - `3`（`rejected`）：提示里带平台原因，换 `--distance-m` 或换日期重新 `gen`；
   - `1`（`not_logged_in`）：回到第 1 步。
5. 验收成立的唯一凭据：`verify` 返回 `school_recorded`，且学校 App 里能看到这条记录。
   `push` 返回 0 之外的现象都不作结论。

验收跑通后把日期与平台记录 id 记在本节末尾（当前：**尚未验收**）。

## 目前的边界（不要当成已完成）

- **只用标准库**：根项目没有运行期依赖，所以 token 以 `0600` 文件保存而非 AES-GCM 加密（`py/runhelper` 用 `cryptography`）。`doctor` 会在权限不是 `0600` 时报错。
- **线上尚未验收**：五个命令的分支逻辑由离线测试覆盖（假传输，12 项），真实账号的 `login → gen → push → verify` 还没有跑通过一次；第一次真实上传成功后应当用 `verify` 确认 `school_recorded`，不要把 `push` 返回 0 之外的现象当结论。
- 账本只记录本地状态与平台 id，不做多设备同步。
## 平台差异

| 平台 | 命令写法 | token 权限检查 |
| --- | --- | --- |
| Linux / macOS | `python3 deploy/lpt/lpt.py …` | `doctor` 检查 token 文件是否 `0600`，不是就报 `token_mode` |
| Windows | `python deploy\lpt\lpt.py …`（或 `py -3 deploy\lpt\lpt.py …`） | **跳过**权限判定（Windows 的 `chmod` 只映射只读位，权限值不可比），`doctor` 只报不判 |

账本与 token 默认放在 `~/.local/state/swu-lpt/`（Windows 即 `%USERPROFILE%\.local\state\swu-lpt\`），可用 `--state-dir` 或 `SWU_LPT_STATE_DIR` 改。
