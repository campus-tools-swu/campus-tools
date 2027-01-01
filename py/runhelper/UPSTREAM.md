# `py/runhelper/` 来源与归属

- **上游**：<https://github.com/rebornnight/run-helper>（同学维护，非本组织仓库）
- **许可**：MIT，见 [`LICENSE`](LICENSE)（`Copyright (c) 2026`）
- **导入时上游 commit**：`18b622e`（2026-12-30，`main`）
- **导入方式**：`git filter-repo --to-subdirectory-filter py/runhelper`（排除 `.github/`）后合并，原 22 个提交历史保留
- **导入日期**：2027-01-01

## 这里的哪部分准备进主链

| 模块 | 行数 | 依赖 | 计划 |
| --- | --- | --- | --- |
| `protocol.py` | 19 | 无 | **进主链**：乐跑 API 常量（`api2.lptiyu.com/v3/api.php` + AES key/IV + sign 盐，均可环境变量覆盖） |
| `crypto_util.py` | 58 | `cryptography` | **进主链**：本地 AES-GCM 存 token / 抓包 AES-CBC 解密 |
| `run_replica.py` | 105 | `cryptography` | **进主链**：由三个 `_field_route.json` 真实轨迹生成记录 |
| `runner.py` | 695 | `requests` | **进主链**：提交与重试编排 |
| `storage.py` | 144 | `sqlite3` | **进主链**：token 与运行账本 |
| `xgdt_checkin.py` + `des.py` | 457 | `requests` / `ddddocr` | **交叉校验参考**：独立实现的 CAS + DES(strEnc) + ddddocr + Chrome(CDP) 打卡通路 |
| `checkin.py` / `app.py` / `launcher.py` / `user-portal/` / `static/` | — | `flask` | 暂留作 Web 界面参考，不进主依赖链 |

## 修改约定

移植时按「先复制到主链、改成本仓库风格、补契约测试」处理；本目录保持上游形态，便于日后 `git subtree`/`filter-repo` 对照上游更新。上游若改动了协议常量（AES key/IV、`SIGN_KEY`），需要同步检查 `contracts/`。
