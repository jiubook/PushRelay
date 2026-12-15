# pushrelay

轻量、纯推送的群消息定时工具：用开放平台给的 `AppID` + `AppSecret`，按 cron 向指定群发送纯文本消息。
**不做对话、不接 AI、不常驻轮询**；运行时只需 Python 标准库，容器基于 `python:3.13-alpine`。

> 许可：**AGPL-3.0**（见 `LICENSE`）。
> 本项目与任何平台官方无关，仅按公开文档调用其开放接口。

## 功能

- 主动发送纯文本群消息（`msg_type=0`）
- 扫描共享目录 inbox 逐条发送并归档（`drain` 子命令）：发送成功移入 `sent/`，业务错误移入 `failed/`，
  网络错误留在 `inbox/` 等下一轮重试；单次条数与间隔可配置
- `drain` 用文件锁互斥（锁文件为 inbox 同级目录的 `.<inbox 目录名>.pushrelay-drain.lock`，每个 inbox 独立），重叠的定时/手动调用会跳过；
  跳过符号链接，非 UTF-8 或空文件移入 `failed/`，归档重名时加时间戳后缀不覆盖历史文件
- 容器内 busybox `crond` 定时（`TZ=Asia/Shanghai`）
- `--dry-run` 只打印请求结构、不联网、不打印凭据
- 仅对网络错误 / HTTP 429 / 5xx 有限重试；业务 `err_code` 原样输出并失败退出
- 零第三方运行时依赖

## 前置条件

1. 机器人已加入目标群。
2. **群主**已在群设置里开启「机器人主动在群聊内发言」。
3. 目标群的 `group_openid`（本工具不抓取；可从现有 OpenClaw 配置/日志或群事件里取得）。
4. `AppID` / `AppSecret`。

## NAS 上的目录

容器内固定读取 `/data`，建议在项目目录旁准备：

```text
data/
├── config.json          # 凭据 + 群映射（已被 .gitignore 忽略）
├── jobs.json            # 定时任务
└── messages/
    └── morning.txt      # 消息文本
```

`data/config.json`：

```json
{
  "appId": "YOUR_APP_ID",
  "clientSecret": "YOUR_APP_SECRET",
  "groups": {
    "daily": "YOUR_GROUP_OPENID"
  }
}
```

`data/jobs.json`（`cron` 为 5 段，按 `Asia/Shanghai` 时区；`messageFile` 相对 `jobs.json` 所在目录）：

```json
{
  "jobs": [
    {
      "name": "morning",
      "cron": "0 8 * * *",
      "group": "daily",
      "messageFile": "messages/morning.txt"
    },
    {
      "name": "news",
      "cron": "*/2 * * * *",
      "type": "inbox",
      "group": "daily",
      "inbox": "/notify/inbox",
      "sent": "/notify/sent",
      "failed": "/notify/failed",
      "limit": 5,
      "interval": 1
    }
  ]
}
```

- 不写 `type`（或写 `"message"`）就是原来的定时文本任务。
- `"type": "inbox"` 是 inbox 扫描任务，上面这些 `inbox` / `sent` / `failed` / `limit` / `interval`
  都可省略，省略时用默认值（`/notify/inbox`、`/notify/sent`、`/notify/failed`、`5`、`1`）。
- `limit`: 单次最多发送条数（`0` = 不限）；`interval`: 相邻两条之间的等待秒数。
- 同一个 inbox 只能绑定一个 `group`：不同群请使用各自独立的 `inbox` / `sent` / `failed` 目录。
  `crontab` 生成时会拒绝把同一 inbox 配给不同群的任务（相对路径按命令的 `workdir` 解析，并解析符号链接后比较）；
  多个队列也不要共用 `sent` / `failed` 目录，避免并发归档同名文件时互相覆盖。
- 修改 `config.json` 中群名称对应的 QQ 群会影响同一 inbox 的全部文件（包括待重试文件）以及仍持有旧映射的
  `drain` 进程。变更前先停止定时任务并确认所有 `drain` 进程已退出（例如 `docker compose stop pushrelay`，
  再确认没有手动 `docker compose run`），然后修改映射并启动；不要只以 inbox 为空作为安全依据。
- `limit: 0` 会一次发完所有积压；`limit` 较大或 `interval` 较长时，单批耗时也可能超过 access_token
  有效期（约 2 小时），导致后续消息因 token 过期进入 `failed/`。建议保持较小的 `limit` 与 `interval`
  （如默认 5 / 1 秒）分批发送。

> 凭据也可用环境变量 `PUSHRELAY_APP_ID` / `PUSHRELAY_APP_SECRET` 覆盖配置文件中的值。
>
> 生产者约定：写入方需先把内容写到以 `.` 开头的临时文件，写完后原子重命名为唯一的 `.txt` 文件名，
> 避免 `drain` 读到半写文件；不得覆盖已存在的同名 inbox 文件——`drain` 读取后按原路径归档，
> 同名覆盖会把未发送的新内容一并归档。`drain` 会跳过符号链接与 `.` 开头的文件。

## 部署（Docker Compose）

```powershell
mkdir data\messages -Force
Copy-Item examples\config.example.json data\config.json
Copy-Item examples\jobs.example.json data\jobs.json
Copy-Item examples\messages\morning.txt data\messages\morning.txt
```

把 `data/config.json` 里的占位符替换为真实值（不要提交到 git）。

`docker-compose.yml` 已把同机的 MCTTK 共享目录挂到容器内 `/notify`：

```yaml
volumes:
  - ./data:/data
  - ../MCTTK/output/notify:/notify
```

如果两个项目在 NAS 上的相对位置不同，按实际路径调整这一行。然后：

```powershell
docker compose up -d --build
docker logs -f pushrelay
```

不用 Compose 时：

```powershell
docker build -t pushrelay:latest .
docker run -d --name pushrelay --restart unless-stopped -e TZ=Asia/Shanghai -v "${PWD}/data:/data" -v "${PWD}/../MCTTK/output/notify:/notify" pushrelay:latest
```

### 升级与回滚注意

升级前先用新版校验现有 `data/jobs.json`：

```powershell
python pushrelay.py crontab --jobs data\jobs.json --config data\config.json
```

旧任务若带有未知的 `type` 取值，或同时带 `"type": "inbox"` 与 `messageFile`，会被拒绝生成 crontab；
升级前用上面的命令校验，并逐条核对生成的任务命令，确认原有文本任务仍生成 `send`、新队列任务生成 `drain`。

旧版本不识别 `"type": "inbox"` 任务；若 `data/jobs.json` 仍保留 inbox 任务就直接切回旧镜像，
旧版 `crontab` 生成会失败，`entrypoint.sh` 直接退出，连原有 `message` 任务也不会执行。

回滚顺序：

1. 暂停定时与手动 `drain`，确认没有正在进行的消费；
2. 从 `data/jobs.json` 删除 `"type": "inbox"` 任务（或换回只含 `message` 任务的旧配置）；
3. 确认至少保留一条有效的 `message` 任务——旧版拒绝空 `jobs` 数组；若部署仅配置 inbox 任务，
   应停止该服务，直到配置了需要恢复的消息任务，不要添加占位推送任务绕过校验；
4. 切回旧镜像，确认容器启动且 crontab 已重新安装、原有任务恢复；
5. `inbox/` 中尚未发送的文件不会自动迁移，按需人工核对或移回。

## 手动调用

```powershell
# 只打印请求结构，不联网（可在 NAS 上先验证配置）
docker compose run --rm pushrelay send --dry-run --group daily --text "hello"

# 真实发送（有对外副作用，先确认）
docker compose run --rm pushrelay send --group daily --text "hello"

# 只预览 inbox：不联网、不移动文件
docker compose run --rm pushrelay drain --dry-run --group daily

# 手动消费一次 inbox（真实发送，有对外副作用）
docker compose run --rm pushrelay drain --group daily --limit 5 --interval 1
```

本地直接运行：

```powershell
python pushrelay.py send --dry-run --config examples\config.example.json --group daily --text "hello"
python pushrelay.py crontab --jobs examples\jobs.example.json --config data\config.json
```

## 发布（tag 自动出镜像与 Release）

推送一个 `v主.次.修订` 形式的 tag，`.github/workflows/release.yml` 会自动完成：

1. 复用 `ci.yml` 跑编译检查、unittest 与 `entrypoint.sh` 语法检查
2. 构建镜像并推送到 `ghcr.io/jiubook/pushrelay`，标签为 `1.0.0`、`1.0`、`latest`
3. 生成未压缩离线镜像包 `pushrelay-v1.0.0.tar`
4. 创建 GitHub Release，自动生成变更说明并挂上离线包

```bash
git tag v1.0.0
git push origin v1.0.0
```

- 预发布用 `v1.0.0-rc1` 这类后缀，只推 `1.0.0-rc1`，不覆盖 `1.0` 和 `latest`
- 镜像目前只出 `linux/amd64`
- 发布失败优先在 Actions 页面点 "Re-run all jobs"；要换 tag 内容就删掉远端 tag 后重新打
- tag 建议从 `main` 打，且 `main` 上 CI 为绿

使用官方镜像或 Release 离线包：

```bash
# 直接拉取 GHCR 镜像
docker pull ghcr.io/jiubook/pushrelay:1.0.0

# 或在 NAS 上用 release compose（不在本地构建）
PUSHRELAY_VERSION=1.0.0 docker compose -f docker-compose.release.yml up -d

# 离线包（未压缩 tar）
docker load -i pushrelay-v1.0.0.tar
```

`docker-compose.release.yml` 同样把 `../MCTTK/output/notify` 挂到容器 `/notify`；路径不同就改那一行。

## 常见错误码

| `err_code` | 含义 | 处理 |
| --- | --- | --- |
| `40034105` | 主动消息发送失败、无权限 | 检查群主是否开启「机器人主动在群聊内发言」 |
| `40034101` | 机器人非群成员 | 先把机器人拉进群 |
| `40034100` | 主动消息超过频控 | 降低频率（单群 20/qpm、1000/天） |
| `40054002` | 机器人被禁言 | 等待解禁 |
| `40054010` | 不允许发送 URL | 去掉 `http://` / `https://` 协议头；实测不带协议头的 `bilibili.com/...` 可以发送 |

## 开发与验证

```powershell
python -m py_compile pushrelay.py
python -m unittest discover -s tests -v
```

单测全程 mock，不联网、不读取真实凭据。真实发送属于对外副作用，必须由维护者确认后手动执行。

## 安全约定

- `AppID` / `AppSecret` / `access_token` **不得**出现在代码、git 历史、日志、截图、issue 或任何对话中。
- 只放在本地未跟踪的 `data/config.json` 或环境变量里；`config.json` 与 `data/` 已加入 `.gitignore`、`.dockerignore`。
- 怀疑泄露时，立即在开放平台重置 `AppSecret`。

## License

[AGPL-3.0](LICENSE)。通过网络提供服务时，请遵守 AGPL-3.0 的源码提供义务。
