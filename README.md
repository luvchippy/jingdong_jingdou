# 京东每日签到领京豆（jd-bean-checkin）

一个零第三方依赖的 Python 脚本：每天自动调用京东 App 的签到接口领京豆，支持多账号、风控重试、结构化日志、Webhook 通知，可直接在服务器上用 systemd timer / cron / 青龙面板定时运行。

> 接口：`signBeanIndex`（查询今日状态）+ `signBeanAct`（执行签到），域名 `api.m.jd.com`。
> 脚本只做签到领京豆；东东农场、种豆得豆等需要 `h5st` 签名的活动不在范围内。

## 特性

- **纯标准库**：只需要 Python 3.8+，不需要 `pip install` 任何包。
- **多账号**：`JD_COOKIE` 中用 `&` 或换行分隔多个账号。
- **风控重试**：遇到 `402 / 活动现在挤不进去 / VH304 / TI120` 等限流时按指数退避重试，并自动在 App 请求体与 H5 请求体之间切换。
- **准确分类**：签到成功、今日已签到、Cookie 失效、风控限流、其他失败；返回码和日志都能区分。
- **签到前登录态校验**：先只读调用 `queryJDUserInfo`，Cookie 明确失效时直接报告，不再请求签到接口。
- **脱敏日志**：只打印 `jd_d***ne` 形式的账号名，绝不输出 `pt_key`、`pt_pin` 原值。
- **灵活输出**：默认人类可读报告；`--json` 输出结构化结果，方便接入监控。
- **可选通知**：`JD_NOTIFY_WEBHOOK` 会在运行结束后 POST 一份摘要。
- **可测试**：内置本地 Mock 服务器测试，不需要真实京东账号或网络。

## 目录结构

```text
jd-bean-checkin/
├── jd_bean.py                    # 主程序
├── tests/test_jd_bean.py        # 单元 + Mock 集成测试
├── deploy/
│   ├── install.sh               # 安装/更新 systemd 服务与定时器
│   ├── jd-bean-checkin.service
│   ├── jd-bean-checkin.timer
│   ├── jd-bean-checkin.env.example
│   ├── webhook_relay.py         # 可选：Webhook 签名中转（给访问 Cloudflare 受限的服务器）
│   ├── webhook-relay.service
│   └── webhook-relay.env.example
├── .env.example                  # 本地运行配置示例
├── .gitignore
└── LICENSE
```

## 快速开始

```bash
# 1) 配置 Cookie（必须同时包含 pt_key 和 pt_pin）
export JD_COOKIE='pt_key=REPLACE_ME; pt_pin=REPLACE_ME'

# 2) 只检查配置，不发起请求
python3 jd_bean.py --dry-run

# 3) 立即签到
python3 jd_bean.py

# 多个账号：用 & 分隔
export JD_COOKIE='pt_key=...; pt_pin=...&pt_key=...; pt_pin=...'
python3 jd_bean.py
```

输出示例：

```text
[2026-12-25 08:30:05] INFO 京东每日签到开始：共 1 个账号
[2026-12-25 08:30:05] INFO (1/1) 开始处理账号 [jd_d***ne]
[2026-12-25 08:30:06] INFO [jd_d***ne] 签到成功，获得 5 京豆
===== 京东每日签到结果 =====
[jd_d***ne] 成功：签到成功，获得 5 京豆
汇总：共 1 个账号，成功 1，已签到 0，失败 0，风控 0，Cookie失效 0
```

### 获取 Cookie

Cookie 必须同时包含 `pt_key` 和 `pt_pin`，形如：

```text
pt_key=AAJ...; pt_pin=jd_xxx;
```

**有效期说明（重要）**：

- `pt_key` 是京东登录会话凭证，不是永久密钥，失效时间由京东服务端决定，常见约 30 天。
- 2026 年社区实测：通过手机版网页 `https://m.jd.com` 的「手机号 + 短信验证码」登录签发的 `pt_key`，有效期约 365 天（非官方保证，京东可随时作废）。
- 2026 年起 PC 扫码登录可能只下发 `pin/thor` 等会话 Cookie，不再签发 `pt_key`；如果在 PC 端拿不到 `pt_key`，请改用手机版网页短信登录。
- 有效期取决于京东服务端识别的**登录渠道/会话**，不是“电脑打开就 30 天、手机打开就 365 天”。用电脑 Chrome 的手机设备模式访问 `m.jd.com` 走短信登录，仍是同一套手机版网页流程；不要跳到 `passport.jd.com` 的 PC 扫码登录。
- 参考：[908468180/qinglong-JDLogin](https://github.com/908468180/qinglong-JDLogin)、[nevancheung/jd-actions](https://github.com/nevancheung/jd-actions)。

**获取步骤（电脑 Chrome / Edge）**：

1. 打开 `https://m.jd.com`（建议 F12 切换到手机设备视图）。
2. 点击登录，使用京东账号绑定的手机号 + 短信验证码登录。
3. 按 F12 → **Network（网络）** → 过滤 `api.m.jd.com` → 点任意请求 → **Request Headers** → 复制 `Cookie` 中的 `pt_key=...` 和 `pt_pin=...`。
4. 拼接为 `pt_key=...; pt_pin=...;`，写入服务器的 `/etc/jd-bean-checkin.env`（权限 `600`）。

脚本本身不能替代京东登录；Cookie 失效时需要重新登录一次并更新配置。也可以配置 `JD_NOTIFY_WEBHOOK`，让每次失败/风控重试耗尽时收到通知。

Cookie 等同于登录凭证，请只保存在服务器的环境变量或 `chmod 600` 的文件中，切勿提交到 Git。

## 配置项

命令行参数优先于环境变量，环境变量优先于默认值。

| 命令行参数 | 环境变量 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `--cookie` | `JD_COOKIE` | 空 | 京东 Cookie；也可用 `--cookie-file` / `--env-file` / 当前目录 `.env` |
| `--cookie-file` | — | — | 从文件读取 Cookie（支持 `&` 或换行） |
| `--env-file` | — | 当前目录 `.env` | 读取 `KEY=VALUE` 配置文件 |
| `--api-url` | `JD_API_URL` | `https://api.m.jd.com/client.action` | 接口地址（测试时可指向 Mock） |
| `--userinfo-url` | `JD_USERINFO_URL` | `https://api.m.jd.com/client.action?functionId=queryJDUserInfo&appid=jd-cphdeveloper-m&body=%7B%7D` | 只读登录态校验地址 |
| `--no-login-check` | — | 关闭 | 跳过签到前的登录态校验 |
| `--retries` | `JD_RETRIES` | `3` | 每个账号最多尝试次数 |
| `--retry-delay` | `JD_RETRY_DELAY` | `30` | 首次重试等待秒数，之后翻倍 |
| `--retry-jitter` | `JD_RETRY_JITTER` | `5` | 重试随机抖动秒数 |
| `--timeout` | `JD_TIMEOUT` | `15` | 单次请求超时秒数 |
| `--random-delay-max` | `JD_RANDOM_DELAY` | `0` | 启动前随机等待的最大秒数 |
| `--account-delay` | `JD_ACCOUNT_DELAY` | `3` | 多账号之间的等待秒数 |
| `--webhook` | `JD_NOTIFY_WEBHOOK` | 空 | 结束后发送 Webhook 通知 |
| `--webhook-secret` | `JD_NOTIFY_SECRET` | 空 | Webhook HMAC-SHA256 签名密钥 |
| `--webhook-user-id` | `JD_NOTIFY_USER_ID` | `jd-bean-checkin` | Webhook 消息分类 `userId` |
| `--json` | — | 关闭 | stdout 输出 JSON |
| `--dry-run` | — | 关闭 | 只检查配置，不发请求 |
| `--log-file` | — | 空 | 追加写入日志文件 |
| `--verbose` | — | 关闭 | 调试日志 |

常见环境变量放宽示例：

```bash
export JD_RETRIES=5
export JD_RETRY_DELAY=60
export JD_RETRY_JITTER=15
python3 jd_bean.py --random-delay-max 900
```

## 接口与状态判断

1. `queryJDUserInfo`：只读校验登录态；`retcode == 0` 视为已登录，`retcode == 13 / 1001 / not login` 视为 Cookie 失效并直接结束。2026-12 起旧的 `me-api.jd.com/GetJDUserInfoUnion` 对有效 Cookie 也会返回 `1001 not login`，因此不再使用它。
2. `signBeanIndex`：查询今天是否已签到（仅作参考，不决定最终结果）。
3. `signBeanAct`：真正执行签到；默认先用 App 请求体 `{"flag":"cp_sign","version":2,"channel":"签到领京豆"}`，失败重试时切换为 H5 请求体 `{"rpFlag":"{}","pbErrBody":true}`。
4. 结果分类：
   - `success`：`code == "0"`，且无错误码；会从 `beanNum` / `beanCount` / `dailyAward.beanAward.beanCount` 或文案里的 `N 京豆` 提取京豆数。
   - `already_signed`：返回文案含“已签到/已经签到/已领取”或 `data.signed == true`，按成功处理（退出码 0）。
   - `throttled`：`code` 为 `402/429/503`、`errorCode` 为 `VH304/TI120`，或文案含“挤不进去/火爆/人数较多/稍后再试/请求过于频繁”。
   - `auth_error`：`code == "3"` 或文案含“用户未登录/登录失效”，不重试，提示重新获取 Cookie。
   - `failed`：网络错误、非 JSON、其他未知返回。

退出码：

- `0`：所有账号都是成功 / 已签到 / 演练。
- `1`：至少一个账号失败、风控重试耗尽或 Cookie 失效。
- `2`：配置错误（未提供 `JD_COOKIE`，或 Cookie 文件读取失败）。

## 本地测试

```bash
python3 -m unittest discover -s tests -v
```

测试会启动一个本地 HTTP Mock 京东接口（`127.0.0.1` 随机端口），覆盖：

- Cookie 拆分、去重、URL 解码、脱敏
- 京豆数量提取、返回分类
- 签到成功 / 已签到（`signBeanIndex` 和 `signBeanAct` 两种路径）
- 用户信息接口返回未登录时提前结束（不调用签到接口）、`--no-login-check` 跳过校验
- `402` 风控后重试成功、重试耗尽
- Cookie 失效不重试
- 多账号、JSON 输出、Webhook 通知
- 缺少配置退出码 2、`--dry-run`、`--cookie-file`、`--env-file`
- 输出中不泄露原始 `pt_key` / 完整 `pt_pin`

## 部署到服务器

### 方式一：systemd timer（推荐）

```bash
# 在项目目录执行（需要 root）
sudo ./deploy/install.sh
sudo vim /etc/jd-bean-checkin.env   # 填入真实 JD_COOKIE
sudo systemctl start jd-bean-checkin.service
journalctl -u jd-bean-checkin.service -n 50 --no-pager
```

- timer 默认每天 `20:00` 左右触发，`RandomizedDelaySec=15min` 自动错开。
- 环境文件权限为 `600`，只存在服务器上。
- 查看下次执行时间：`systemctl list-timers --all | grep jd-bean`
- 手动运行：`systemctl start jd-bean-checkin.service`

### 方式二：cron

```bash
sudo install -m 600 /dev/null /etc/jd-bean-checkin.env
sudo vim /etc/jd-bean-checkin.env   # 填入 JD_COOKIE
crontab -e
```

```cron
30 8 * * * bash -c 'set -a; . /etc/jd-bean-checkin.env; set +a; /usr/bin/python3 /opt/jd-bean-checkin/jd_bean.py --random-delay-max 900 >> /var/log/jd-bean-checkin.log 2>&1'
```

### 方式三：青龙面板

1. 把 `jd_bean.py` 上传到青龙脚本目录（例如 `/ql/data/scripts/jd_bean.py`）。
2. 青龙「环境变量」中新建 `JD_COOKIE`（已存在则复用）。
3. 新建定时任务，命令：

   ```bash
   python3 /ql/data/scripts/jd_bean.py --retries 3 --retry-delay 30 --random-delay-max 600
   ```

   定时规则例如 `30 8 * * *`。

## 通知 Webhook

设置 `JD_NOTIFY_WEBHOOK` 后，运行结束时向该地址 POST JSON：

```json
{
  "userId": "jd-bean-checkin",
  "content": "## 京东每日签到\n\n===== 京东每日签到结果 =====\n[jd_d***ne] 成功：签到成功，获得 5 京豆\n汇总：...",
  "contentType": "text/markdown",
  "attachments": []
}
```

如果配置了 `JD_NOTIFY_SECRET`，脚本会用标准库 `hmac` 计算签名并附加请求头：

```text
X-Webhook-Timestamp: <unix 秒>
X-Webhook-Signature: sha256=<hex(HMAC-SHA256(secret, timestamp + "." + body))>
X-Delivery-Id: <uuid>
```

其中 `body` 就是实际发送的原始 JSON 字符串，签名方式与 Webhook 控制台给出的 Python 模板一致（脚本用 `urllib` 实现，不需要 `requests`）。密钥只从环境变量/受保护的环境文件读取，不会写入日志。Webhook 发送失败只记录 warning，不影响签到退出码。

### 可选：经海外 VPS 中转

如果签到服务器所在网络访问 `*.workers.dev` 时 TLS 握手被重置（常见于国内机房），可以在海外 VPS（香港等）部署一个只转发签名请求的中转服务，保持端到端 HMAC 签名不变：

```bash
# 海外 VPS
sudo install -d -m 755 /opt/webhook-relay
sudo install -m 755 deploy/webhook_relay.py /opt/webhook-relay/relay.py
sudo cp deploy/webhook-relay.env.example /etc/webhook-relay.env
sudo chmod 600 /etc/webhook-relay.env   # 填入 WEBHOOK_SECRET 与 UPSTREAM_URL
sudo cp deploy/webhook-relay.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now webhook-relay.service
```

然后把签到服务器的 `JD_NOTIFY_WEBHOOK` 指向 `http://<中转机IP>:18080/hooks/channel`，`JD_NOTIFY_SECRET` 与中转机的 `WEBHOOK_SECRET` 保持一致即可。中转服务会校验 `X-Webhook-Timestamp` 与 `X-Webhook-Signature`，校验失败返回 `401`，只接受 `POST /hooks/channel`。

## 常见问题

- **`402 活动现在挤不进去呀，待会再来试试吧`**：京东风控/活动繁忙，不是登录失效。脚本会自动退避重试并切换请求体；如果长期 402，可提高 `--retries` 和 `--retry-delay`，或换时间段运行。
- **`用户未登录` / `Cookie 已失效`**：Cookie 过期或被挤下线，重新获取 `pt_key` 和 `pt_pin`。
- **`今日已签到`**：当天已经签到过，属于正常结果，退出码仍为 0。
- **部分活动无法自动完成**：京东已把部分活动升级为 `h5st` 签名体系，纯 HTTP 脚本无法直接支持；本项目只负责签到领京豆。
- **想先确认不会误操作**：使用 `--dry-run`，只检查配置，不发任何请求。

## 数据脱敏与安全

- 仓库中**不包含**任何真实 Cookie、`pt_key`、`pt_pin`、账号信息、服务器地址或令牌。
- `.gitignore` 排除了 `.env`、`cookies.txt`、`*.log`、`__pycache__` 等本地文件。
- 日志只输出 `mask_pin()` 处理后的账号名（保留前 4 位和后 2 位），不会打印完整账号或 Cookie。
- 测试中的 Cookie 均为 `FAKE_KEY_*` / `jd_demo_account_*` 占位数据；接口地址为本地 Mock。
- 服务器上的真实 Cookie 请放在权限 `600` 的 `/etc/jd-bean-checkin.env` 中。

## License

[MIT](LICENSE)
