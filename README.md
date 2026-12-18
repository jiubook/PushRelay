<div align="center">

<img src="logo.svg" alt="PushRelay logo" width="160" />

# pushrelay

**轻量、纯推送的群消息定时工具**

用 `AppID` + `AppSecret`，按 cron 向指定群发送纯文本消息

[![CI](https://github.com/jiubook/PushRelay/actions/workflows/ci.yml/badge.svg)](https://github.com/jiubook/PushRelay/actions/workflows/ci.yml)
[![Release](https://github.com/jiubook/PushRelay/actions/workflows/release.yml/badge.svg)](https://github.com/jiubook/PushRelay/actions/workflows/release.yml)
[![Python](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)](#)
[![Docker](https://img.shields.io/badge/Docker-ghcr.io-2496ED?logo=docker&logoColor=white)](https://github.com/jiubook/PushRelay/pkgs/container/pushrelay)
[![License](https://img.shields.io/badge/License-AGPL--3.0-blue.svg)](https://www.gnu.org/licenses/agpl-3.0.html)

</div>

## 项目简介

pushrelay 用 QQ 机器人开放平台的 `AppID` + `AppSecret`，把「按时间往群里发一条纯文本消息」这件事做小：

- 一次 cron 调用发一条，或者扫描共享 inbox 逐条发送并归档；`jobs.json` 用 `groups` 可把同一条消息发给多个群
- **不做对话、不接 AI、不做常驻轮询**
- 运行时只用 Python 标准库，容器基于 `python:3.13-alpine`（定时由 busybox `crond` 提供）
- 目标群、凭据、发送节奏都在 pushrelay 侧配置

它适合和 [MCTTK](https://github.com/jiubook/MCTTK) 这类内容生产者搭配：生产者只负责把待发文本写进共享的
inbox 目录，pushrelay 负责投递、失败归档与重试，两边不用互相知道对方的账号和配置。

> 许可：**AGPL-3.0**（见 [LICENSE](LICENSE)）。
> 本项目与任何平台官方无关，仅按公开文档调用其开放接口；文档中提到的 QQ / 腾讯仅作事实性引用。

## 工作流程

```mermaid
flowchart LR
  subgraph 触发
    A1[jobs.json 文本任务] --> C[crontab]
    A2[jobs.json inbox 任务] --> C
  end
  subgraph 发送
    C --> D[pushrelay send / drain]
    D --> E[换取 access_token]
    E --> F[POST 群消息 msg_type=0]
  end
  subgraph 归档
    F -->|成功| G[sent/]
    F -->|业务错误| H[failed/]
    F -->|网络错误 / 429 / 5xx| I[留在 inbox/ 等下轮]
  end
  P[MCTTK 等内容生产者] -.->|原子写入 .txt| A2
```

一次 cron 调用由容器内 busybox `crond` 触发：文本任务走 `send`（读 `messageFile` 发一条），inbox 任务走
`drain`（按文件名排序逐条发送，单次条数与间隔可配）。同一 inbox 的 `drain` 用文件锁互斥，重叠的定时 / 手动调用会跳过。
inbox 多群任务由同一个 `drain` 把每条消息依次发给所有目标群，全部成功才归档；message 多群任务则为每个群生成一条 `send`。

## 核心特性

### 推送与调度

- 主动发送纯文本群消息（`msg_type=0`）
- `jobs.json` 配 cron，容器内 `TZ=Asia/Shanghai` 按东八区时间触发
- 任务可用 `group` 指定一个群，或用 `groups` 一次指定多个群共享同一条消息
- 仅对网络错误 / HTTP 429 / 5xx 有限重试；业务 `err_code` 不重试，原样输出并失败退出

### 队列与可靠投递

- `drain` 扫描共享 inbox：发送成功移入 `sent/`，业务错误移入 `failed/`，网络错误留在 `inbox/` 等下一轮
- 多群 inbox 任务部分成功时用 inbox 同级的状态文件记录进度，下一轮只补发剩余群，不重复发给已成功的群；首次目标数为多群的真实 drain 会把 inbox 绑定到目标群集合，后续手动/任务目标不一致会报错并保留消息
- 跳过符号链接、`.` 开头的临时文件和非 `.txt` 文件；非法 UTF-8 或空文件移入 `failed/`
- 归档重名时加时间戳后缀，不覆盖历史文件；`inbox` 与 `sent` / `failed` 不能是同一目录
- 文件锁按 inbox 独立，锁文件是 inbox 同级目录的 `.<inbox 目录名>.pushrelay-drain.lock`

### 安全与调试

- `--dry-run` 只打印请求结构：不联网、不移动 inbox 文件、预览里的 token 是占位符
- 输出只包含群名、消息 ID、时间戳、文件名与平台 `err_code` / `message` / `trace_id`，不打印凭据
- 零第三方运行时依赖

## 配合 MCTTK 使用

两个项目各自独立部署，只通过一个共享目录耦合：

```text
MCTTK/output/notify/          pushrelay 容器内
├── inbox/        ──────────▶ /notify/inbox     生产者写入，drain 消费
├── sent/         ◀────────── /notify/sent      发送成功归档
└── failed/       ◀────────── /notify/failed    业务错误归档
```

- MCTTK 侧打开 `notify.enabled`，审核通过的群推送文本会写入 `output/notify/inbox/<stem>.txt`
- pushrelay 侧在 `docker-compose.yml` 里把 `../MCTTK/output/notify` 挂到 `/notify`，并在 `jobs.json`
  配一条 `"type": "inbox"` 任务
- 目标群、凭据、发送节奏只在 pushrelay 侧配置；两个项目在 NAS 上的相对位置不同时，按实际路径改挂载行

完整配置与部署步骤见 [docs/USAGE.md](docs/USAGE.md)。

## 快速开始

**环境**：Docker（Compose），或本地 Python 3.13（只用标准库，无需安装依赖）。

```powershell
# 1. 准备本地配置与任务（data/ 已被 .gitignore 忽略）
mkdir data\messages -Force
Copy-Item examples\config.example.json data\config.json
Copy-Item examples\jobs.example.json data\jobs.json
Copy-Item examples\messages\morning.txt data\messages\morning.txt

# 2. 把 data\config.json 里的占位符替换为真实值（不要提交到 git）

# 3. 只打印请求结构，不联网（先在 NAS 上验证配置）
docker compose run --rm pushrelay send --dry-run --group daily --text "hello"

# 4. 启动：校验配置与任务、安装 crontab，然后常驻 crond
docker compose up -d --build
docker logs -f pushrelay
```

本地直接运行（不经过容器）：

```powershell
python pushrelay.py send --dry-run --config data\config.json --group daily --text "hello"
python pushrelay.py crontab --jobs data\jobs.json --config data\config.json
```

> 真实发送与真实 `drain` 是对外副作用，可能触发频控；确认配置无误后再执行，平时用 `--dry-run`、
> 单元测试或 mock 验证。

## 文档

| 文档 | 内容 |
| --- | --- |
| [docs/USAGE.md](docs/USAGE.md) | 完整用法：前置条件、部署、配置项、jobs.json、inbox 约定、CLI 参数、升级回滚、错误码、安全约定 |
| [CONTRIBUTING.md](CONTRIBUTING.md) | 贡献指南：环境与命令、代码规范、测试与验证、commit / PR 标准、发版流程 |
| [examples/](examples/) | 配置、任务与消息示例（仅占位符） |

## 注意事项

- **凭据**：`AppID` / `AppSecret` / `access_token` 不得出现在代码、git 历史、日志、截图、issue 或任何对话中；
  只放在本地未跟踪的 `data/config.json` 或环境变量 `PUSHRELAY_APP_ID` / `PUSHRELAY_APP_SECRET`
- **平台前置条件**：机器人已在目标群内、**群主**已开启「机器人主动在群聊内发言」、拿到该群的 `group_openid`
- **合规**：本工具不是平台官方产品；内容发送须遵守平台运营规范（禁止垃圾信息、骚扰、过度营销）

## 许可证

[AGPL-3.0](LICENSE)。通过网络提供服务时，请遵守 AGPL-3.0 的源码提供义务。
