# 使用手册

> README 只留最短上手路径。这里是完整用法：前置条件、部署、配置项、jobs.json、inbox 约定、
> CLI 参数、升级与回滚、错误码、安全约定。贡献与提交流程见 [CONTRIBUTING.md](../CONTRIBUTING.md)。

**目录**：[前置条件](#前置条件) · [部署](#部署) · [配置](#配置) · [任务](#任务) ·
[inbox 约定](#inbox-约定) · [手动调用与 CLI](#手动调用与-cli) · [使用发布镜像](#使用发布镜像) ·
[升级与回滚](#升级与回滚) · [输出与退出码](#输出与退出码) · [常见错误码](#常见错误码) ·
[安全约定](#安全约定) · [参考](#参考)

## 前置条件

1. 机器人已加入目标群。
2. **群主**已在群设置里开启「机器人主动在群聊内发言」。
3. 目标群的 `group_openid`：每个机器人各不相同，无法用 `AppID` / `AppSecret` 反查，也没有群列表接口；
   可由维护者提供，或从现有 OpenClaw 配置 / 日志或群事件里取得（本工具不抓取）。
4. `AppID` / `AppSecret`（QQ 机器人开放平台）。
5. 机器人状态正常，未被封禁或禁言；内容遵守平台运营规范。

平台频控（以官方当前文档为准）：Bot 维度已认证 `60/qpm`、未认证 `30/qpm`；单群 `20/qpm`、每群每日
`1000` 条。本工具不做对话、不接 AI、不做常驻轮询，只按 cron 主动发纯文本消息。

## 部署

容器内固定读取 `/data`（配置、任务、消息）和 `/notify`（MCTTK 共享的 inbox / sent / failed 挂载）。
建议在项目目录旁准备：

```text
data/
├── config.json          # 凭据 + 群映射（已被 .gitignore 忽略）
├── jobs.json            # 定时任务
└── messages/
    └── morning.txt      # 消息文本
```

### Docker Compose（本地构建）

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

入口 `entrypoint.sh` 的行为：无参数时校验 `/data/config.json` 与 `/data/jobs.json`，用
`pushrelay.py crontab` 生成 `/etc/crontabs/root`，然后 `exec crond -f -l 2`；带参数时直接执行子命令
（便于 `docker compose run --rm pushrelay send ...` 这类手动调用）。

### 不用 Compose

```powershell
docker build -t pushrelay:latest .
docker run -d --name pushrelay --restart unless-stopped -e TZ=Asia/Shanghai -v "${PWD}/data:/data" -v "${PWD}/../MCTTK/output/notify:/notify" pushrelay:latest
```

### 配合 MCTTK 的共享目录

MCTTK 的群通知功能（`notify.enabled`）在 B 站专栏审核通过后，把「标题 + 摘要 + 短链接」写入
`output/notify/inbox/<stem>.txt`。pushrelay 把同一个 `output/notify` 挂到 `/notify`，并在 `jobs.json`
里配置一条 `"type": "inbox"` 任务扫描 `/notify/inbox`：

```json
{
  "jobs": [
    {
      "name": "news",
      "cron": "*/2 * * * *",
      "type": "inbox",
      "groups": ["daily", "news"],
      "inbox": "/notify/inbox",
      "sent": "/notify/sent",
      "failed": "/notify/failed",
      "limit": 5,
      "interval": 1
    }
  ]
}
```

目标群、凭据、发送节奏都只在 pushrelay 侧配置；MCTTK 侧只需要知道共享目录。生产者约定见
[inbox 约定](#inbox-约定)。MCTTK 的完整说明见其仓库 [jiubook/MCTTK](https://github.com/jiubook/MCTTK)。

## 配置

`config.json` 顶层字段：`appId`、`clientSecret`、`groups`（群名称 → `group_openid`）。

```json
{
  "appId": "YOUR_APP_ID",
  "clientSecret": "YOUR_APP_SECRET",
  "groups": {
    "daily": "YOUR_GROUP_OPENID",
    "news": "YOUR_OTHER_GROUP_OPENID"
  }
}
```

- 凭据也可用环境变量 `PUSHRELAY_APP_ID` / `PUSHRELAY_APP_SECRET` 覆盖配置文件中的值，环境变量优先。
- 配置路径优先级（`resolve_config_path`）：显式 `--config` → 环境变量 `PUSHRELAY_CONFIG` →
  `/data/config.json`（存在时）→ 当前目录 `config.json`。
- 容器入口另外读取 `PUSHRELAY_CONFIG`（默认 `/data/config.json`）与 `PUSHRELAY_JOBS`
  （默认 `/data/jobs.json`）。
- 配置文件不存在时，只要环境变量同时提供 `AppID` 与 `AppSecret` 仍可运行（此时用
  `--group-openid` 指定目标群；`groups` 为空）。
- `config.json` 顶层或 `groups` 类型不对会直接报错，不会被当成空配置静默跳过。
- `groups` 的值必须是非空且首尾无空白的字符串（`group_openid`）；类型或内容不合法时解析目标群会报错，不会发请求。

## 任务

`jobs.json` 必须是非空的 `jobs` 数组；`cron` 为 5 段，按容器时区 `Asia/Shanghai` 触发；
`messageFile` 相对 `jobs.json` 所在目录解析。

```json
{
  "jobs": [
    {
      "name": "morning",
      "cron": "0 8 * * *",
      "groups": ["daily", "news"],
      "messageFile": "messages/morning.txt"
    },
    {
      "name": "news",
      "cron": "*/2 * * * *",
      "type": "inbox",
      "groups": ["daily", "news"],
      "inbox": "/notify/inbox",
      "sent": "/notify/sent",
      "failed": "/notify/failed",
      "limit": 5,
      "interval": 1
    }
  ]
}
```

| 字段 | 适用任务 | 说明 |
| --- | --- | --- |
| `name` | 全部 | 可选；只用于报错时定位任务（缺省为 `job-<序号>`） |
| `cron` | 全部 | 必填；5 段 cron，允许字符 `0-9 A-Z a-z * / , -` |
| `group` | 全部 | `config.json` 中 `groups` 的键（非空、首尾无空白的字符串）；与 `groups` 二选一 |
| `groups` | 全部 | 群名称数组，每项是 `config.json` 中 `groups` 的键（非空、首尾无空白）；与 `group` 二选一，空数组、非字符串项与重复项都会被拒绝 |
| `type` | 全部 | 可选；缺省或 `"message"` 是定时文本任务，`"inbox"` 是队列任务；其他值会被拒绝 |
| `messageFile` | `message` | 必填；相对路径按 `jobs.json` 所在目录解析 |
| `inbox` | `inbox` | 可选；默认 `/notify/inbox` |
| `sent` | `inbox` | 可选；默认 `/notify/sent` |
| `failed` | `inbox` | 可选；默认 `/notify/failed` |
| `limit` | `inbox` | 可选；单次最多发送条数，非负整数，`0` = 不限；默认 `5` |
| `interval` | `inbox` | 可选；相邻两次发送请求之间的等待秒数（含重试，多群任务也按请求节流），非负有限数；默认 `1` |

约定与校验：

- 不写 `type`（或写 `"message"`）就是原来的定时文本任务。
- `"type": "inbox"` 任务同时写 `messageFile`（即使值为 null/空串/false）会被拒绝（意图不明确）。
- `group` 与 `groups` 不能同时指定；多群任务用 `groups`，同一条消息会发给数组里的每个群。
  - `message` 任务：每个群生成一条相同 cron 的 `send` 命令，某个群失败不影响其他群；
    消息文件只读不消费。
  - `inbox` 任务：生成一条 `drain` 命令，按文件名逐条处理，每条消息依次发给所有目标群。
    全部群成功才移入 `sent/`；出现平台业务错误（不可重试）时整条消息移入 `failed/`（其他群仍会继续尝试）；
    网络错误 / 429 / 5xx 时留在 `inbox/`。已成功的群和已被明确拒绝的群都会记录在状态文件里，
    下一轮跳过它们、只补发尚未完成的目标，不会重复发给已成功或已明确拒绝的群。
    该跳过保证只对已成功写入且仍与当前消息匹配的进度记录成立；进度写入失败或在落盘前中断时，
    下一轮可能再次尝试该目标。若移入 `failed/` 也失败，下一轮只补归档、不再重发。
    详见 [inbox 约定](#inbox-约定)。
- 使用 `groups` 的任务生成 crontab 时会读取 `--config` 中的 `groups` 解析目标（即使数组只有一个元素也校验）：
  未知群名或非法 openid 直接报错；旧版 `group` 单群任务仍在运行时解析。
  不同群名映射到同一 openid 时按 openid 去重（保留第一个）并输出 warn，避免向同一群重复发送或让队列卡住。
  crontab 参数中的换行、NUL 与 `%` 会被拒绝，避免破坏 crontab 行结构或触发 `%` 特殊语义。
- 同一个 inbox 只能绑定同一组群目标：`crontab` 生成时会拒绝把同一 inbox 配给不同群（或群集合不同）的任务
  （相对路径按命令的 `workdir` 解析并解析符号链接后比较；群集合相同的多个任务共用 inbox 是允许的）。
  不同群请使用各自独立的 `inbox` / `sent` / `failed` 目录。
- 多个队列也不要共用 `sent` / `failed` 目录，避免并发归档同名文件时互相覆盖（这条不做强制校验）。
- 修改 `config.json` 中群名称对应的 QQ 群会影响同一 inbox 的全部文件（包括待重试文件）以及仍持有
  旧映射的 `drain` 进程。变更前先停止定时任务并确认所有 `drain` 进程已退出（例如
  `docker compose stop pushrelay`，再确认没有手动 `docker compose run`）；若目标 openid 集合发生变化，
  还必须按下方 inbox 绑定说明中的更换接收群步骤先核对待重试消息/状态并删除旧 `targets` 绑定
  （绑定不会因为 inbox 为空而消失），
  然后修改映射并启动；不要只以 inbox 为空作为安全依据。
- `limit: 0` 会一次发完所有积压；`limit` 或群数量较大、`interval` 较长时，单批耗时也可能超过 access_token
  有效期（约 2 小时），导致后续消息因 token 过期进入 `failed/`。建议保持较小的 `limit` 与 `interval`
  （如默认 `5` / `1` 秒）分批发送，并留意 Bot 维度与单群频控。
- 生成 crontab 时会把每个任务展开成 `cd /app && python /app/pushrelay.py <send|drain> ... >> /proc/1/fd/1 2>&1`，
  cron 输出直接进容器 stdout（`docker logs`）。

改完 `jobs.json` 先用生成命令校验（不联网、不发消息）：

```powershell
python pushrelay.py crontab --jobs data\jobs.json --config data\config.json
```

## inbox 约定

生产者约定：

- 写入方先把内容写到以 `.` 开头的临时文件，写完后原子重命名为唯一的 `.txt` 文件名，避免 `drain`
  读到半写文件。
- 不得覆盖已存在的同名 inbox 文件——`drain` 读取后按原路径归档，同名覆盖会把未发送的新内容一并归档。
- 消息文件必须是 UTF-8 纯文本；`drain` 会去掉结尾的 `\r\n` 后原样发送其余内容。

`drain` 的行为：

- 只处理 inbox 目录下非隐藏的普通 `.txt` 文件，按文件名排序；跳过 `.` 开头的文件、非 `.txt` 与符号链接
  （符号链接会输出 warn 到 stderr）。
- 单群任务：成功发送移入 `sent/`；平台业务 `err_code` 或内容问题（空文件、非法 UTF-8）移入 `failed/`；
  网络错误 / HTTP 429 / 5xx 留在 `inbox/` 等下一轮重试。
- 多群任务：每条消息依次发给所有目标群。全部群成功才移入 `sent/`；任一平台业务 `err_code`
  不可重试时整条消息移入 `failed/`（其他群仍会继续尝试发送；若拒绝决定无法写入状态，则停止后续目标
  并直接按失败归档）；仅网络错误 / HTTP 429 / 5xx 时留在 `inbox/`，已成功的群记录到状态文件，
  下一轮只补发剩余群。不可重试的群也会立即写入状态，进程中断恢复后跳过该群并继续尝试尚未完成的目标，
  最终仍归档到 `failed/`。跳过只在进度已成功写入且仍与当前消息匹配时成立；写入失败或在落盘前中断时，
  下一轮可能再次尝试该群。
- 若「不可重试失败」后移入 `failed/` 本身失败，状态文件会记录终态失败；下一轮只重试将该消息移入
  `failed/`，不再向任何群重发。
- 读取失败（权限不足、不是普通文件等）会报错并把文件留在 inbox；归档失败同样报错并留在 inbox。
  特别是「已发送但移入 `sent/` 失败」会输出 stderr 且以非 0 退出，下一轮会按状态文件补归档，避免重复发送。
- 多群部分进度与终态保存在 inbox 同级目录的 `.<inbox 目录名>.pushrelay-state/`：消息状态文件名是
  消息文件名的哈希（避免长文件名超过单级目录项长度限制，并支持 POSIX 上非 UTF-8 文件名），内容记录
  原文件名、文件大小与 mtime、设备/inode/ctime 文件实例身份、消息内容哈希、目标群集合、已成功 openid、
  已明确拒绝 openid 与是否终态失败。归档残留回执不会匹配同名同内容的新文件（文件实例身份不同）。
  每成功一个群、或收到不可重试拒绝时都会立即写入进度；单群任务出现「已发送但归档失败」或终态失败时
  也会写入；消息移出 inbox 后自动清理。状态文件损坏、格式不兼容，或文件身份/内容已变化时输出 warn 并按
  未发送处理（可能重复发送），确认损坏的状态文件会在下一轮启动时被清理；因权限等 `OSError`
  无法读取的状态文件会保留，对应消息本轮报错且不发送，权限恢复后仍按原进度只补发剩余群。
- 状态目录和 `targets` 绑定位于共享挂载中，状态会被当作「已送达」的依据；请确保只有 pushrelay 进程与
  受信任的运维者能写入该目录或绑定文件，否则可能被用来跳过发送或影响归档判定。
- inbox 级目标群绑定保存在同目录的 `targets` 文件：多群任务首次非 dry-run `drain` 时，如果本次目标
  数量大于 1，会先检查 inbox 内仍待处理消息对应的状态（不受单次 `limit` 限制；归档后残留或无关的
  状态文件不参与判断）；若有效状态记录了不同的目标群集合，本轮直接报错且不写入新绑定（用原目标集合
  重试即可），确认无冲突后才把目标 openid 集合写入绑定；之后该 inbox 的每次
  `drain`（包括手动单群调用）都必须与绑定集合完全一致；不一致会直接报错，本轮不发送也不归档任何消息，
  消息与状态保留。绑定不随消息归档删除，也不会被过期状态清理；`crontab` 生成阶段不检查已有绑定，
  变更目标后会在运行期首次 `drain` 报错。
  需要更换接收群时，先停止所有 `drain` 并确认没有进程运行，再人工删除 `targets` 绑定文件（以及按需
  清理仍留在 inbox 的消息/对应状态文件），然后用新目标集合重试。
- 绑定的重要限制：绑定由**首次真实 `drain` 的调用目标**决定，而不是由 `jobs.json` 决定。
  - 首次真实 `drain` 只传单群时不会创建绑定，消息会按该单群发送并归档，计划中的其他群漏发；
  - 首次真实 `drain` 传入两个或更多目标时，会按**本次实际传入的集合**创建绑定，即使它只是计划目标的
    子集；之后用完整目标集合调用会因绑定不一致而失败，需要先停止 drain 并人工删除 `targets` 文件；
  - 单群 inbox 若先执行了多目标手动 `drain`，会创建多目标绑定，之后原单群定时任务会因集合不一致而
    失败。首次运行前请确保多群 cron 以完整目标集合先运行一次，且不要对共享多群 inbox 执行单群真实 `drain`。
- 消息级状态也会校验目标群集合：即使用人工删除了 `targets` 绑定文件，只要某条消息的状态还在，
  用不同目标集合处理它会报「目标群集合与当前任务不一致」并保留消息与状态在 inbox，不发送也不归档；
  请用原目标群集合重试，或停止 drain 后人工清理对应状态/移出消息再按新目标处理。
- 归档重名时加时间戳后缀（必要时追加 `-1`、`-2`……），不覆盖已有 `sent/` / `failed/` 文件。
- `inbox` 与 `sent` / `failed` 不能是同一目录（按解析后的路径比较）；inbox 目录不存在会直接报错。
- 同一 inbox 的 `drain` 用排他文件锁互斥：锁文件是 inbox 同级目录的
  `.<inbox 目录名>.pushrelay-drain.lock`（每个 inbox 独立），重叠的定时 / 手动调用会输出
  `drain: 已有另一个 drain 在运行，跳过本轮` 并以 0 退出。文件锁依赖 POSIX `fcntl`，容器（Linux）内生效。
- `--dry-run` 不取文件锁、不取 token、不移动文件，只逐个打印请求预览；多群任务按目标群各打印一份
  预览（带 `group` 字段）。若已存在 `targets` 绑定且与当前目标不一致，dry-run 也会只读报错，
  但不会创建绑定。读取失败或空文件仍会报错到 stderr。

## 手动调用与 CLI

容器内（有对外副作用的命令先确认）：

```powershell
# 只打印请求结构，不联网（可在 NAS 上先验证配置）
docker compose run --rm pushrelay send --dry-run --group daily --text "hello"

# 真实发送（有对外副作用，先确认）
docker compose run --rm pushrelay send --group daily --text "hello"

# 只预览单群 inbox：不联网、不移动文件（默认示例 inbox 已绑定 daily 和 news，不能只传 daily）
docker compose run --rm pushrelay drain --dry-run --group daily
# 多群任务：重复 --group，把同一条 inbox 消息发给多个群
docker compose run --rm pushrelay drain --dry-run --group daily --group news

# 手动消费一次 inbox（真实发送，有对外副作用）
# 多群 inbox 必须重复 --group 与任务的目标集合完全一致；首次多群真实 drain 会建立 inbox 级绑定
docker compose run --rm pushrelay drain --group daily --group news --limit 5 --interval 1
```

本地直接运行：

```powershell
python pushrelay.py send --dry-run --config examples\config.example.json --group daily --text "hello"
python pushrelay.py drain --dry-run --config examples\config.example.json --group daily --inbox examples\messages
python pushrelay.py crontab --jobs examples\jobs.example.json --config data\config.json
```

### pushrelay send

发送一条群消息。

| 参数 | 说明 |
| --- | --- |
| `--config PATH` | 配置文件路径；缺省按[配置](#配置)的优先级解析 |
| `--group NAME` | 配置中的群名称 |
| `--group-openid OPENID` | 直接指定群 openid（优先于 `--group`；必须提供其一） |
| `--text TEXT` | 消息文本（与 `--text-file` 二选一，必填） |
| `--text-file PATH` | 从 UTF-8 文件读取消息文本（与 `--text` 二选一，必填） |
| `--dry-run` | 只打印请求结构，不联网、不打印真实 token |
| `--timeout SECONDS` | 请求超时秒数，默认 `15.0` |

### pushrelay drain

扫描 inbox 逐条发送并归档。

| 参数 | 说明 |
| --- | --- |
| `--config PATH` | 配置文件路径；缺省按[配置](#配置)的优先级解析 |
| `--group NAME` | 配置中的群名称；可重复指定多个，按出现顺序发送 |
| `--group-openid OPENID` | 直接指定群 openid；可重复指定多个；同时提供 `--group` 时以 openid 为准（沿用旧版行为）；至少提供其中一种 |
| `--inbox DIR` | 待发消息目录，默认 `/notify/inbox` |
| `--sent DIR` | 发送成功归档目录，默认 `/notify/sent` |
| `--failed DIR` | 发送失败归档目录，默认 `/notify/failed` |
| `--limit N` | 单次最多发送条数，默认 `5`（`0` = 不限） |
| `--interval SECONDS` | 相邻两次发送请求之间的间隔秒数（含重试），默认 `1.0` |
| `--dry-run` | 只打印请求结构，不联网、不移动文件 |
| `--timeout SECONDS` | 单个请求超时秒数，默认 `15.0` |

### pushrelay crontab

读取 `jobs.json`，输出 busybox `crond` 可用的 crontab 行（用于校验与调试；容器入口会自动生成）。

| 参数 | 说明 |
| --- | --- |
| `--jobs PATH` | `jobs.json` 路径（必填） |
| `--config PATH` | cron 任务使用的配置文件路径，默认 `/data/config.json` |

## 使用发布镜像

使用 GitHub Release 或 GHCR 上由发布流水线构建的镜像，不在本地构建代码：

```bash
# 直接拉取 GHCR 镜像
docker pull ghcr.io/jiubook/pushrelay:0.1.0

# 或在 NAS 上用 release compose（不在本地构建）
PUSHRELAY_VERSION=0.1.0 docker compose -f docker-compose.release.yml up -d

# 离线包（未压缩 tar）
docker load -i pushrelay-v0.1.0.tar
```

- 正式版镜像标签：`0.1.0`、`0.1`、`latest`；预发布（如 `v0.1.0-rc1`）只推 `0.1.0-rc1`，
  不覆盖 `0.1` 与 `latest`。
- 镜像目前只出 `linux/amd64`。
- 离线包名为 `pushrelay-v<tag>.tar`，由发布流水线在 GitHub Release 上自动挂出。
- `docker-compose.release.yml` 同样把 `../MCTTK/output/notify` 挂到容器 `/notify`；路径不同就改那一行。
- 不指定 `PUSHRELAY_VERSION` 时用 `latest`。

发版流程（维护者）见 [CONTRIBUTING.md](../CONTRIBUTING.md#持续集成与发版)。

## 升级与回滚

升级前先用新版校验现有 `data/jobs.json`：

```powershell
python pushrelay.py crontab --jobs data\jobs.json --config data\config.json
```

旧任务若带有未知的 `type` 取值，或同时带 `"type": "inbox"` 与 `messageFile`，会被拒绝生成 crontab；
升级前用上面的命令校验，并逐条核对生成的任务命令，确认原有文本任务仍生成 `send`、新队列任务生成 `drain`。

旧版本不识别 `"type": "inbox"` 任务；若 `data/jobs.json` 仍保留 inbox 任务就直接切回旧镜像，
旧版 `crontab` 生成会失败，`entrypoint.sh` 直接退出，连原有 `message` 任务也不会执行。

旧版本也不识别 `groups` 字段：回滚前需把多群任务改回 `group`（每群一条任务，或只保留一个群），
否则旧版 `crontab` 生成会因缺少 `group` 失败。

回滚顺序：

1. 暂停定时与手动 `drain`，确认没有正在进行的消费；
2. 从 `data/jobs.json` 删除 `"type": "inbox"` 任务（或换回只含 `message` 任务的旧配置），
   并把 `groups` 改回 `group`；
3. 确认至少保留一条有效的 `message` 任务——旧版拒绝空 `jobs` 数组；若部署仅配置 inbox 任务，
   应停止该服务，直到配置了需要恢复的消息任务，不要添加占位推送任务绕过校验；
4. 切回旧镜像，确认容器启动且 crontab 已重新安装、原有任务恢复；
5. `inbox/` 中尚未发送的文件不会自动迁移，按需人工核对或移回。

锁文件本身可能留在共享目录（进程退出后锁已释放，不影响下一轮）；如果之前只跑过 `drain --dry-run`，
它不会移动任何文件。

## 输出与退出码

- 成功发送：`ok group=<群名或 openid> id=<消息ID> timestamp=<时间戳>`；`drain` 还会带
  `file=<文件名>`，多群任务每个成功群各输出一行。
- `drain` 结束：`drain: 共 N 条，已发 X，失败 Y，待重试 Z`；状态读取/保存/清理/删除失败时追加 `，状态错误 E`，
  有失败、待重试或状态错误时退出码为 `1`，否则为 `0`。
- inbox 为空输出 `drain: inbox 为空` 并返回 `0`（若同时存在状态读取/保存/清理/删除错误则输出
  `drain: inbox 为空，状态错误 E` 并返回 `1`）；锁被占用输出跳过提示并返回 `0`。
- 预期失败统一向 stderr 输出 `error: ...`（或 `error file=<文件名>: ...`）；多群任务的发送错误带
  `group=<群名>`，例如 `error group=news file=<文件名>: ...`；真实调用出现失败或待重试时返回非 0。
  仅需归档的状态恢复路径不会获取 token。
- 容器内 cron 任务的输出重定向到 `/proc/1/fd/1`，用 `docker logs -f pushrelay` 查看。
- 输出只包含群名、消息 ID、时间戳、inbox 文件名、平台 `err_code` / `message` / `trace_id`；
  绝不打印 `AppSecret`、`access_token` 或完整请求头。

## 常见错误码

| `err_code` | 含义 | 处理 |
| --- | --- | --- |
| `40034105` | 主动消息发送失败、无权限 | 检查群主是否开启「机器人主动在群聊内发言」 |
| `40034101` | 机器人非群成员 | 先把机器人拉进群 |
| `40034100` | 主动消息超过频控 | 降低频率（单群 20/qpm、1000/天） |
| `40054002` | 机器人被禁言 | 等待解禁 |
| `40054010` | 不允许发送 URL | 去掉 `http://` / `https://` 协议头；实测不带协议头的 `bilibili.com/...` 可以发送 |

## 安全约定

- `AppID` / `AppSecret` / `access_token` **不得**出现在代码、注释、commit message、git 历史、日志、
  截图、issue 或任何对话中。
- 只放在本地未跟踪的 `data/config.json` 或环境变量 `PUSHRELAY_APP_ID` / `PUSHRELAY_APP_SECRET`；
  `config.json` 与 `data/` 已加入 `.gitignore`、`.dockerignore`。
- 怀疑泄露时，立即在开放平台重置 `AppSecret`，并检查历史提交与日志。
- 真实发送与真实 `drain` 有对外副作用且可能触发频控；没有明确授权时只用 `--dry-run`、单元测试或 mock 验证。
- 项目名、镜像名、容器名等使用中性的 `pushrelay`，不得暗示与平台官方或腾讯存在合作、授权关系。

## 参考

平台接口与频控可能变化，以官方当前文档为准：

- 规则《安全使用须知》：https://rule.tencent.com/rule/202603270003
- Agent 接入（含 OpenClaw 接入、群主动消息权限）：https://bot.q.qq.com/wiki/agent-qqbot/
- 获取访问凭证：https://bot.q.qq.com/wiki/develop/api-v2/dev-prepare/access-token.html
- API 调用指南：https://bot.q.qq.com/wiki/develop/api-v2/dev-prepare/api-call-guide.html
- 发送群聊消息：https://bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_groups_group_openid_messages.post.html
- 消息收发概述（主动消息与频控）：https://bot.q.qq.com/wiki/develop/api-v2/server-inter/message/overview.html
- 运营规范：https://bot.q.qq.com/wiki/business/

## 许可证

[AGPL-3.0](../LICENSE)。通过网络提供服务时，请遵守 AGPL-3.0 的源码提供义务。
