# 纯 HTTP 主线（学工平台，不使用浏览器）

本页说明 `deploy/xgdt/` 的**纯 HTTP 通路**：登录走 `idm` 图形码（`ddddocr` 本机识别）加 `strEnc`，瑞数 412 挑战由 vendored 的 `gateway/` 纯算求解，业务调用直接打到 `MobileJrqdController`，因此**不启动 Chromium、不触发 TAC 滑块**。接口契约与两条通路共用的判定口径见 [瑞数 WAF 与 TAC 滑块适配](ruishu-waf.md)。

## 为什么值得换

2027-01-01 在 aarch64 主服务器上的只读实测（同一台机器、同一 venv）：

| | 通路 | 登录方式 | 一轮实测 |
| --- | --- | --- | --- |
| 主线候选 | `deploy/xgdt/checkin_http.py` | `idm` 图形码 + 瑞数纯算 | **5.07 秒**，无浏览器 |
| 现产线 | `deploy/ruishu/ruishu.py` | `ywtb` 门户 + TAC 滑块 | 约 50 秒、内存峰值 337 MB、单轮 8 张滑块图 |

装成真实 unit 之后（`swu-checkin` 用户、`ProtectSystem=strict`、状态目录 `/var/lib/swu-checkin`）：首次 3.8 秒 / 峰值 78.1 MB，紧接着第二次 **0.9 秒且 `reused=True`**——会话库落在 `.private/swu.db`（`0600`，属主 `swu-checkin`），说明一晚五个时点通常只登录一次。

滑块自身的历史统计更说明问题：2026-12-29 起 9 次运行、57 个 attempt 中 `hole=None` 33 个（58 %），225 次校验提交命中 6 次（2.7 %）。滑块之所以存在，只是因为 `ywtb` 门户登录页挂了它——`idm` 直连本来就是图形码。

## 组成

- `deploy/xgdt/gateway/`、`deploy/xgdt/src/`：vendored 上游实现，逐字保留（来源、同步方式见 [VENDORED.md](../deploy/xgdt/VENDORED.md)）；不参与本仓库 `ruff check` / `ruff format --check`。
- `deploy/xgdt/checkin_http.py`：适配层。负责凭据读取、单写者锁、窗口与重复判定、状态写入与退出码——这些一律**复用** `deploy/ruishu/ruishu.py`，因此两条通路写出的 `status.json` 完全同构，通知器无需改动。

## 运行

```bash
# 只读验证：登录 + 读取签到状态，不提交、不写 status.json
/opt/swu-checkin-v4/venv/bin/python /opt/swu-checkin-xgdt/checkin_http.py --probe

# 正式提交（窗口内且未签才提交，提交后按 HAS_QD 回查）
/opt/swu-checkin-v4/venv/bin/python /opt/swu-checkin-xgdt/checkin_http.py
```

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `SWUDK_USERNAME` / `SWUDK_PASSWORD` | — | 缺失时回落到 `sudo -n cat /etc/swu-checkin/credentials.env` |
| `SWUDK_STATUS_FILE` | `/var/lib/swu-checkin/status.json` | 与 v4、通知器共用 |
| `SWUDK_LOCK_FILE` | `/var/lib/swu-checkin/checkin.lock` | **两条通路共用同一把 flock**，不会同时提交 |
| `SWUDK_XGDT_STATE_DIR` | 取 `SWUDK_STATUS_FILE` 所在目录 | 会话库根，上游在其下写 `.private/swu.db`；手工 `--probe` 建议指到临时目录，免得留下 root 属主的库文件 |
| `SWUDK_RUISHU_DIR` | 仓库内为 `deploy/ruishu` | `ruishu.py` 所在目录。装到服务器后两条通路分居 `/opt/swu-checkin-rust-v4` 与 `/opt/swu-checkin-xgdt`，由 unit 指定；**不要复制第二份 `ruishu.py`**，否则退出码与状态语义会分叉 |
| `SWUDK_SKIP_IF_DONE` | `1` | 当天已记成功终态时直接跳过（`--probe` 不受影响） |

退出码沿用既有语义：`0` 今日已了结（已签到 / 不在打卡时段）、`1` 签到成功、`3` 登录失败、`4` 数据或协议异常（含「提交已受理，待平台确认」）。

## 部署

与 v4 共用同一个 venv（实测该 venv 已具备 `requests`、`ddddocr`、`sqlite3`，无需新建环境）：

```bash
sudo install -d -m 0755 /opt/swu-checkin-xgdt
sudo install -m 0644 deploy/xgdt/checkin_http.py deploy/xgdt/VENDORED.md /opt/swu-checkin-xgdt/
sudo cp -a deploy/xgdt/gateway deploy/xgdt/src /opt/swu-checkin-xgdt/
# ruishu.py 仍由 v4 的 /opt/swu-checkin-rust-v4 提供，unit 已用 SWUDK_RUISHU_DIR 指过去
sudo install -m 0644 deploy/systemd/swu-checkin-http.service /etc/systemd/system/
sudo install -m 0644 deploy/systemd/swu-checkin-http.timer /etc/systemd/system/
sudo systemctl daemon-reload
systemd-analyze verify swu-checkin-http.service swu-checkin-http.timer
sudo systemctl start swu-checkin-http.service     # 真实提交，须本人确认
```

> [!IMPORTANT]
> `swu-checkin-http.timer` 与 `swu-checkin-v4.timer` **只启用一个**。两者共用状态文件与 `checkin.lock`，同时启用不会重复提交，但会重复登录。切换时先 `systemctl disable --now` 旧 timer，再 `systemctl enable --now` 新 timer。

## 作为浏览器线的兜底（`OnFailure`）

`swu-checkin-v4.service` 带 `OnFailure=swu-checkin-http.service`：**v4 退非 0（TAC 滑块没过、CAS 没落地、数据异常）就自动用纯 HTTP 再兜一次**，退 0 不触发。2027-01-01 当晚就是它救的场——浏览器线 21:10 / 21:29 / 21:45 连着三次都倒在天窗滑块（分别记 `4`），21:50 用 `--probe` 只读探针验证纯 HTTP 通路 `authenticated=True already_signed=False in_time=True`（4.5 秒），21:51 真提交 2.1 秒记 **`1 签到成功`**。

启用只要把 service 装上即可，**`swu-checkin-http.timer` 继续保持 disabled**（它是「把 HTTP 当主线」时才需要的另一套调度）：

```bash
sudo install -m 0644 deploy/systemd/swu-checkin-http.service /etc/systemd/system/
sudo systemctl daemon-reload
systemd-analyze verify swu-checkin-v4.service    # 应能解析到 OnFailure 目标
systemctl start swu-checkin-v4.service --wait    # 之后看两条 unit 的 journal
```

### 两条线都挂了：即时报警（`OnFailure` → alert unit）

`swu-checkin-http.service` 再带一条 `OnFailure=swu-checkin-notify-alert.service`：v4 与 HTTP **都**失败（两条 unit 依次退非 0）就立刻发一条 Telegram，不用干等到 23:35。

```bash
sudo install -m 0644 deploy/systemd/swu-checkin-notify-alert.service /etc/systemd/system/
sudo systemctl daemon-reload
systemctl cat swu-checkin-http.service | grep OnFailure   # 确认链条末端
# 演练（会真发一条消息；测完记得删掉当天守卫，否则今晚不再报）
sudo systemctl start swu-checkin-notify-alert.service
sudo rm -f /var/lib/swu-checkin-alert/notified-$(TZ=Asia/Shanghai date +%F)*
```

> [!IMPORTANT]
> alert unit 的 `SWUDK_NOTIFY_STATE_DIR` 是**独立目录** `/var/lib/private/swu-checkin-alert`（`StateDirectory=swu-checkin-alert` 在 `DynamicUser=` 下的实体位置）。通知 CLI 靠该目录里的 `notified-<date>` 实现「每天只发一次」，两条线共用同一目录的话，第一次失败（如 21:10）就会把守卫写掉，之后 21:51 成功时 23:35 的汇总会被跳过——2027-01-01 正是那种夜晚（21:10/21:29/21:45 挂、21:51 成），共用守卫就只剩一条 ❌ 且永远等不到 ✅。分目录后：**告警每天最多一条，汇总照常发**。

路径必须写 `/var/lib/private/…` 这一份：CLI 的私有目录校验只对 `/var/lib/swu-checkin-notify` 一个路径容忍 `DynamicUser=` 的符号链接，写 `/var/lib/swu-checkin-alert` 会直接 `notify stage=guard reason=state_error`（2027-01-02 实测，已记 issue）。

兜底之所以安全，靠的是三条既有约束：

- **同一把锁**：`checkin_http.py` 与 `ruishu.py` 抢同一把 `SWUDK_LOCK_FILE`（`flock` 非阻塞），不会与浏览器通路并发提交；
- **提交前回读**：`decide()` 先看 `already_signed`，已打卡就记 `2`、退 0，绝不重复提交；
- **判定不松口**：只有响应 `code == "0"` 且复查 `QD_INFO.HAS_QD == "1"` 才记 `1`。

> [!NOTE]
> 「不在打卡时段」（`0`）与「今日已打卡」（`2`）都是退 0，不会惊动兜底。v4 记 `4`（细节「提交已受理，待平台确认」在 journal）时兜底会跑，回读平台后通常落到 `2`——把「已受理」升级成平台确认过的「已打卡」；最坏情况是平台还没反映、再撞一次「不可重复打卡」，仍记 `4` 交给下个时点，**不会出现假成功**。

## 降级与已知边界

- **瑞数改版**：`gateway/` 的纯算绑定当前构建（`SUPPORTED_SCRIPT_PATH` / `ALPHABET` / `BROWSER_FIELDS`），改版会显式抛错而不会假成功；适配层把它归到 `4` 并标「瑞数通路异常，需人工确认」。
- **回落到浏览器**：只有 `3`（登录失败）适合自动回落 `ruishu.py`；`4` 含「提交已受理，待平台确认」，此时再提交一次只会撞上「不可重复打卡」，交给后续时点重查更干净。
- **请假保护**：`xsqjxj/listSelfLeaveData` 在学工域下 404，与 v4 一样降级为「未知即跳过」。
- **会话复用**：会话有效时不重复登录（`session_reused=True`），因此五个时点的实际登录次数通常是一晚一次。
- **瞬时协议错误**：真实 unit 首跑遇到过一次 `ProtocolError`（2.6 秒即失败，未落到业务判定），两分钟后重跑正常。它记 `4`（当天未了结），交给下一个时点重试即可；因此 journal 会记下 `msg=`（上游消息压成一行，最长 120 字），只有类型名时分不出是登录页缺字段还是网关回了非 JSON。
- **判定不松口**：无论哪条通路，成功当且仅当 `code == "0"` 且复查 `QD_INFO.HAS_QD == "1"`。
