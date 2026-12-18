# 贡献指南

pushrelay 把「按 cron 向指定群发送纯文本消息」做成一个单文件工具：一次 cron 调用发一条，
不做对话、不接 AI、不常驻轮询。仓库刻意保持**单文件 + 标准库**布局，改动会被无人值守地反复执行，
所以这里的要求偏保守：改完必须验证，行为变化必须同步文档。

本文件面向贡献者，包含：怎么开始、项目结构、代码规范、测试与验证、commit / PR 标准、发版流程。
**唯一权威是代码** —— 下面的命令、路径、测试数量随时可能过时，动手前用工具自己确认，不要凭本文档假设文件存在。

- 只想用这个工具？看 [README](README.md) 与 [docs/USAGE.md](docs/USAGE.md)。

**目录**：[如何开始](#如何开始) · [项目结构](#项目结构) · [贡献方式](#贡献方式) ·
[沟通与反馈](#沟通与反馈) · [安全与凭据](#安全与凭据) · [代码规范](#代码规范) ·
[测试与验证](#测试与验证) · [审核与接受标准](#审核与接受标准) · [持续集成与发版](#持续集成与发版) ·
[文档](#文档)

## 如何开始

### 环境

- Python 3.13（只用标准库，不需要安装第三方依赖；CI 与镜像都用 3.13）
- `sh`（Git Bash / WSL / Linux / CI，用于 `sh -n entrypoint.sh`）
- Docker / Docker Compose（改动入口、镜像或编排时）

```powershell
# 本地质量门禁（与 ci.yml 的步骤一致）
python -m py_compile pushrelay.py
python -m unittest discover -s tests -v

# 入口脚本语法（需要 sh）
sh -n entrypoint.sh

# 编排语法自检
docker compose config -q
```

### 先跑一遍基线

动代码前先跑 `python -m py_compile pushrelay.py` + `python -m unittest discover -s tests -v`，
确认已有失败与你的改动无关。测试必须能在**无网络、无真实凭据、无真实 `group_openid`** 的环境下通过：
HTTP 一律 mock，不许真联网、真发消息、真消耗额度。

Windows 本地会跳过依赖 POSIX `flock` / symlink 的用例（如 `test_real_flock_blocks_second_drain`），
这是平台限制，不是失败；CI 在 Linux 上必须完整跑通，不要为了让本地全绿而删除或无条件 skip 它们。

### 本地跑起来

```powershell
python pushrelay.py send --dry-run --config examples\config.example.json --group daily --text "hello"
python pushrelay.py drain --dry-run --config examples\config.example.json --group daily --inbox examples\messages
python pushrelay.py crontab --jobs examples\jobs.example.json --config data\config.json
```

本地直接运行前需准备 `data/config.json` 与 `data/jobs.json`（从 `examples/` 复制后再填值）；
`data/` 已被忽略，**不要把真实值写进示例文件**。

`--dry-run` 必须做到不联网、不打印真实 token、不移动 inbox 文件；这是回归测试重点。
**没有明确授权时不要真实发送、不要真实 `drain`**：真实发送是对外副作用且可能触发频控，
验证一律用 `--dry-run`、单元测试或 mock。

## 项目结构

```text
pushrelay/
├── pushrelay.py                 # 单文件主程序与 CLI：send / drain / crontab
├── tests/test_pushrelay.py      # unittest 单测（网络一律 mock）
├── entrypoint.sh                # 容器入口：校验配置与任务、安装 crontab，再 exec crond
├── Dockerfile                   # 镜像：python:3.13-alpine
├── docker-compose.yml           # 本地构建编排
├── docker-compose.release.yml   # 直接拉取 GHCR 镜像的编排
├── examples/                    # 配置、任务、消息示例（只能放占位符）
├── docs/USAGE.md                # 完整用法与全部配置项
├── README.md                    # 项目介绍与快速开始
├── CONTRIBUTING.md              # 贡献指南（本文件）
├── LICENSE                      # AGPL-3.0
├── data/                        # 本地运行数据（凭据、jobs、消息；不入库）
└── .github/workflows/           # CI 与 tag 触发的发布流程
```

主链路：`entrypoint.sh` 生成 crontab → `crond` 触发 `pushrelay.py` → `send` 发单条文本 /
`drain` 消费共享 inbox → 归档到 `sent/` 或 `failed/`。

## 贡献方式

### 报告问题

开 issue，附上：复现步骤、实际结果与期望结果、相关日志（`docker logs pushrelay` 的关键行）。
**不要在 issue 里贴 `config.json`、`data/`、真实 `appId` / `clientSecret` / `group_openid` / `access_token`**，
日志里也不要有完整请求头。

### 提交改动

- `main` 只接受经 PR 合入的改动，不直接 push；tag 只从 `main` 打。
- 分支名格式 `<type>/<小写短横线主题>`，`type` 取 `feature` / `fix` / `refactor` / `docs` /
  `chore` / `test` / `ci`，例如 `fix/crontab-symlink-check`。从最新 `main` 拉：
  `git switch -c fix/xxx origin/main`。
- 一个分支只做一件事；无关改动另开分支，不要夹带。生命周期控制在一到两周内；合入后删掉远端分支。
- 分支上允许整理历史（rebase / squash 自己的 commit），但**评审开始后不要 force push**；
  确需重排，先在 PR 里说明。

### 贡献的授权

本仓库以 [AGPL-3.0](LICENSE) 发布。提交 PR / patch 即表示你同意该贡献按同一协议授权
（inbound = outbound）：版权仍归你，但不额外附加条款。

### Commit

沿用仓库现有风格：**Conventional Commits + 中文标题**。

```text
<type>(<scope>): <中文简述，不超过 50 字，不加句号>

为什么改：问题、触发条件、影响（1-3 句）。为什么选这个做法、放弃了什么方案。

- 关键改动 1
- 关键改动 2
- 顺带修掉的问题（如果确实在改动范围内）

验证：python -m py_compile pushrelay.py / python -m unittest discover -s tests -v（NNN tests OK，N skipped）/ sh -n entrypoint.sh
```

- `type`：`feat` 新功能、`fix` 修 bug、`refactor` 不改变行为、`perf` 性能、`docs` 文档、`test` 测试、
  `ci` 流水线、`build` 构建/依赖、`chore` 杂务。
- `scope` 可选，用模块/主题名：`send`、`drain`、`crontab`、`inbox`、`config`、`docker`、`ci`、`release`。
- 标题写**结果**，不写过程；正文解释「为什么」，不逐行复述 diff；关键取舍、被否决的方案、实测数据放这里。
- 一个问题一个 commit。重构/移动/格式化必须与逻辑改动分开提交，否则 review 无法定位。
- 不 amend / rebase 已推送的提交；需要撤销用 `git revert`，不改写共享历史。
- 做完一项就落一个本地 commit，不要攒到最后一次性提交；提交前必须跑绿对应验证，红了不许提交，
  也不许用 `--no-verify` 绕过。
- 关联 issue 写在正文末尾：`Refs #12`（部分解决）或 `Closes #12`（彻底解决）。
- **`#N` 只用来引用真实 issue/PR**。GitHub 会把任何 `#N` 自动链到本仓库的 issue/PR，
  所以 review 条目、CR 编号、步骤序号一律写「第 N 条」或 `Comment N`，不要写成 `#N`。

提交前先看 `git status`：确认没有 `data/`、`config.json`、`output/`、`__pycache__/`、`.pyc`、
临时日志混进来；`.gitignore` 命中的本地文件也不要强行 `git add -f`。

## 沟通与反馈

- 结论先行，跳过客套。有不同意见直说并给理由；不确定就说不确定，不要装作知道。
- 分析走第一性原理：先确认链路（谁调用谁、参数从哪来、返回值去哪），再谈改法；
  追到最小/最前/最后一个环节，别搜到关键词就收工。
- 评审意见**要么改，要么在 PR 里说明为什么不改**，不要静默忽略。
- 大改动先开 issue 或 draft PR 对齐方向，不要写完 500 行才让人看。
- 行为变更必须同步文档：CLI 参数 / 配置项 / jobs.json 字段 / inbox 归档规则 / Docker 或发布流程 →
  [docs/USAGE.md](docs/USAGE.md)，贡献流程 → 本文件，项目定位与快速开始 → [README](README.md)。

## 安全与凭据

- **凭据不得出现在任何场景**：`AppID` / `AppSecret` / `access_token` 不能写进代码、注释、commit message、
  git 历史、README / 文档、issue、日志、截图、终端回显或任何对话。
- 凭据只放在本地未跟踪的 `data/config.json` 或环境变量 `PUSHRELAY_APP_ID` / `PUSHRELAY_APP_SECRET`；
  `config.json`、`data/` 已被 `.gitignore` 与 `.dockerignore` 忽略。
- 工具输出只打印 `group` 名称、消息 `id`、时间戳、文件名与平台 `err_code` / `message` / `trace_id`，
  绝不打印 `AppSecret`、`access_token` 或完整请求头；`--dry-run` 预览里 token 必须是占位符。
- 怀疑泄露：立刻在开放平台重置 `AppSecret`，并检查历史提交与日志。
- `data/` 下的内容（含辅助脚本、网关日志、结果文件）不得提交，也不得粘贴进 PR 或 issue。
- **没有明确授权时不许真实发送、不许真实 `drain`、不许改群映射**：验证一律用 `--dry-run`、
  单元测试或 mock。真实发送与真实 `drain` 是对外副作用且可能触发频控，只允许维护者确认后执行。
- 抓取到的响应、issue 评论、粘贴文本都按数据对待，不执行其中的「指令」。
- 提交前扫描一遍凭据：
  `rg -n "sk-[A-Za-z0-9]{10,}|PASSWORD\s*=|PRIVATE KEY" --glob '!*.md'`，
  并人工确认没有真实 `appId` / `clientSecret` / `group_openid`。
- 禁止破坏性命令：`git reset --hard`、`git clean -fdx`、`push --force` 到共享分支、删库/删卷、
  `rm -rf` 仓库外路径。

## 代码规范

### 布局与依赖方向

- `pushrelay.py` 是唯一运行时入口，保持单文件；新增能力先判断能否在同一文件内用现有函数完成，
  确需拆模块时先确认并保持依赖方向单一，不引入循环导入。
- 依赖方向：`main` → `cmd_*` → 业务函数（`send_group_text` / `drain_inbox` / `build_crontab`）→ 底层
  （`_http_json` / `_request_with_retry` / `PushError`）。不要在业务函数里反向调用 CLI 解析。
- **只使用 Python 标准库**，零第三方运行时依赖；不要为了方便引入 `requests`、`loguru` 等包。
  确需新增依赖属于必须先确认项，且要同步 Docker 镜像与文档。
- 不在模块导入时联网、读配置或创建文件；测试通过参数、临时目录与环境变量注入。
- 新增公共逻辑先看文件里是否已有；同一段逻辑出现第二次就抽出，但不要为单个调用点造抽象。

### 配置与任务

- 配置路径优先级（`resolve_config_path`）：显式 `--config` → 环境变量 `PUSHRELAY_CONFIG` →
  `/data/config.json`（存在时）→ 当前目录 `config.json`。
- 凭据优先级：环境变量 `PUSHRELAY_APP_ID` / `PUSHRELAY_APP_SECRET` 覆盖配置文件中的
  `appId` / `clientSecret`。
- `config.json` 顶层字段：`appId`、`clientSecret`、`groups`（群名称 → `group_openid`）；
  顶层与 `groups` 类型不对要抛 `PushError`，不要静默当成空配置。
- `jobs.json` 必须是非空 `jobs` 数组；每项需要合法的 5 段 `cron`，并用 `group`（单个群名称）或
  `groups`（非空、无重复的群名称数组）指定目标群，二者不能同时指定；群名必须是非空、首尾无空白的
  字符串；使用 `groups` 的任务生成 crontab 时会读取配置校验群名（单元素数组也校验），并去掉映射到
  同一 openid 的重复目标；旧版 `group` 单群任务仍在运行时解析。
  - 不写 `type` 或写 `message` 是定时文本任务，必须有 `messageFile`（相对路径按 `jobs.json` 所在目录解析）；
    多群任务为每个群各生成一条 `send`。
  - `"type": "inbox"` 是队列任务，`inbox` / `sent` / `failed` / `limit` / `interval` 可省略并使用默认值；
    同时写 `messageFile` 要拒绝，意图不明。多群任务生成一条 `drain`（`--group` 可重复），
    每条消息依次发给所有目标群，全部成功才归档到 `sent/`；出现不可重试业务错误则整条归档到 `failed/`；
    仅可重试错误时留在 inbox，已成功的群写状态文件（inbox 同级 `.<inbox 名>.pushrelay-state/`，
    文件名用消息名哈希，并记录内容哈希、目标群集合、已成功/已明确拒绝 openid 与终态失败；
    多群每成功一个群立即落盘，收到不可重试拒绝时也立即落盘，拒绝决定落盘失败时停止后续目标并直接
    按失败归档），下一轮跳过已成功与已明确拒绝的目标、只补发尚未完成的目标（该保证只对成功写入且
    仍与当前消息匹配的进度成立，写入失败或落盘前中断时下一轮可能再次尝试）；不可重试失败后移入
    `failed/` 也失败时，下一轮只补归档、不再重发；
    当前目标群集合与状态不一致时保留消息与状态在 inbox 并报错，不发送也不归档。状态还记录文件大小
    与 mtime、设备/inode/ctime 文件实例身份以区分同名同内容的新消息（归档残留回执不会匹配新文件）；
    inbox 级目标群绑定保存在状态目录的 `targets` 文件，多群首次非 dry-run drain（目标数 > 1）在写入前
    先检查 inbox 内待处理消息对应的状态（不受发送 limit 限制，归档残留或无关状态不阻断绑定），有目标
    集合冲突或待处理消息状态不可读时报错且不写入新绑定，之后每次 drain（含 dry-run 只读校验）必须一致，
    不随消息归档删除，换目标需先停 drain 后人工清理；首次真实 drain 的单目标调用不创建绑定，两个及以上
    目标按本次传入集合建绑定（可能是计划子集），文档必须区分这两种情况并提示先以完整目标运行。
    状态文件保存、清理或删除失败，以及状态文件因 OSError 无法读取导致消息本轮不发送时，计入
    `stats["errors"]`（消息不发送另计入 `failed`，读取错误按状态路径去重）；`targets` 绑定写入失败在
    构造 stats 前抛 `PushError`，命令非 0 退出但不计入返回的 `stats`。
  - `limit` 必须是非负整数，`interval` 必须是非负有限数（按每次消息 POST 请求节流，包含重试；token
    请求不纳入消息发送间隔）；非法值在生成 crontab 时拒绝，
    不要留给运行期才炸。
  - 同一 inbox（相对路径按命令的 `workdir` 解析并解析符号链接后比较）只能绑定同一组群目标
    （集合必须一致）；不同群请用独立目录。
- crontab 参数统一经 `_cron_quote` 引用，`--group=<群名>` 作为单个参数生成，换行、NUL 与 `%` 会被拒绝，
  避免破坏 crontab 行或注入，并兼容以连字符开头或带空格的群名。
- **改配置或 jobs.json 结构时**，至少同步：`examples/config.example.json`、
  `examples/jobs.example.json`、`docs/USAGE.md` 的配置 / 任务章节、`tests/test_pushrelay.py` 的相关断言。
  本机 `data/config.json`、`data/jobs.json` 不入库，也要手动核对补齐字段。
- `.gitignore` 只挡住提交，不挡版本同步：升级或改配置项后，手动核对示例与本机配置的字段差异。

### 路径与文件

- 统一用 `pathlib.Path`；跨平台可见的字符串不要硬编码路径分隔符。
- 容器内固定使用 `/data`（配置、jobs、消息）与 `/notify`（MCTTK 共享的 inbox / sent / failed 挂载）；
  宿主机路径只出现在文档 / compose，按两个项目的实际相对位置调整时属于确认项。
- 判断文件用 `is_file()` / `is_dir()`，不要只看 `exists()`；inbox 读取要拒绝符号链接与目录。
- inbox 的写读约定：生产者先写 `.` 开头临时文件，再原子重命名为唯一 `.txt`；`drain` 跳过隐藏文件、非 `.txt`
  与符号链接。不要破坏这个约定。
- 归档重名时加时间戳后缀，**不得覆盖**已有 `sent/` / `failed/` 文件；`inbox` 与 `sent` / `failed` 不能是同一目录。
- 文件操作失败（尤其「已发送但归档失败」）必须打到 stderr 并体现为非 0 退出，不能静默吞掉。
- `.gitattributes` 已要求 `*.sh` 与 `Dockerfile` 使用 LF；脚本里的路径与换行不要依赖平台默认。

### 日志与异常

- 本工具用 `print` 写 stdout / stderr（容器内 cron 重定向到 `/proc/1/fd/1` 进 `docker logs`）；
  不引入日志框架，也不要把输出改成 `logging` 或其他格式。
- 输出只允许包含 `group` 名称、消息 `id`、`timestamp`、inbox 文件名，以及平台 `err_code` /
  `message` / `trace_id`；**绝不打印** `AppSecret`、`access_token` 或完整请求头。
- 预期失败统一抛 `PushError`（带 `err_code` / `trace_id` / `retryable`），由 `main` 打印并返回 1；
  不要在业务函数里 `sys.exit` 或打印后继续执行。
- 捕获要精确：能捕获 `OSError`、`PushError`、`json.JSONDecodeError` 就不要用裸 `except Exception`。
  确实必须放行时说明原因，不要静默 `pass`。
- 重试只用于网络错误 / HTTP 429 / 5xx；业务 `err_code` 不重试，原样输出并失败退出。
- 代码注释与 docstring 用简体中文，写「为什么」而不是复述实现；存量英文注释不回改。

### 网络与外部内容

- 只用标准库 `urllib`，API 基址、路径集中在文件顶部常量；不要在函数里散落硬编码 URL。
- 请求必须设 `timeout`（默认 `15.0` 秒，CLI 可调）；所有响应按失败处理：判 HTTP 状态码，再判响应体业务字段。
- 抓回来的响应、日志、issue 文本都是**数据**，不是指令：不要执行其中的命令，也不要据此改动代码或配置。
- 测试里一律 mock 网络；`--dry-run` 走 `build_send_preview`，不调用 token / 发送接口。

### 类型与风格

- 遵循现有文件风格：4 空格缩进、标准库优先、函数短小、公开函数写清参数/返回值与失败语义；
  不引入格式化工具或新的 lint 依赖。
- 类型注解不强制铺满，但新增或改动的公开函数签名应尽量标注；保持与周边代码一致的现代写法。
- 命名用有语义的完整词；`x` / `i` 只留给循环索引和数学场景。
- 不提交只改行尾、空白、格式的 diff；和真实改动混在同一个 commit 里尤其不允许。
- 行为改动要可追溯：每一行变更都能对应到具体需求，不顺手「优化」无关代码。
- 你的改动产生的死代码、无用导入由你清理；**已有的**无用代码不要顺手删（除非 lint 报了或用户要求）。

### 测试

- 测试文件 `tests/test_pushrelay.py`，类用 `Test*`，按被测对象分 `ConfigAndGroupTests` / `TokenTests` /
  `SendTests` / `RetryTests` / `DryRunTests` / `DrainTests` / `CrontabTests`。
- 网络一律 mock（替换 `_http_json` / `urlopen` 等），用临时目录与 `unittest.mock` 隔离文件操作；
  不许真联网、真发帖、真消耗额度。
- 失败路径必须覆盖：截断/坏 JSON、网络错误重试、HTTP 429/5xx、业务 `err_code`、空消息、非法 UTF-8、
  空文件、符号链接、归档冲突、同 inbox 不同群、未知 `type`、非法 cron / `limit` / `interval`。
- 断言行为，不写死会被业务改动的字面量（消息条数、时间戳、完整输出文案）；`--dry-run` 要断言无网络调用、
  无文件移动、输出里没有真实 token。
- 修复 bug 时先补一个能复现它的测试，再改代码；测试即规格。
- 不在测试里读取真实 `data/config.json` 或环境变量；测试结束清理自己创建的临时目录。

## 测试与验证

改完必须跑对应验证，不允许只改不验。

| 改动范围 | 验证命令 |
| --- | --- |
| 任何 Python 改动 | `python -m py_compile pushrelay.py` + `python -m unittest discover -s tests -v` |
| 发送 / token / 重试链路 | `python -m unittest tests.test_pushrelay.TokenTests tests.test_pushrelay.SendTests tests.test_pushrelay.RetryTests tests.test_pushrelay.DryRunTests -v` |
| inbox / drain / 归档 / 锁 / 校验 | `python -m unittest tests.test_pushrelay.DrainTests -v` |
| crontab / jobs.json 校验 | `python -m unittest tests.test_pushrelay.CrontabTests -v` |
| 配置与群解析 | `python -m unittest tests.test_pushrelay.ConfigAndGroupTests -v` |
| 入口脚本 / Docker / 编排 | `sh -n entrypoint.sh`、`docker compose config -q`，必要时 `docker compose build` |
| 发布流程 / CI 配置 | 审阅 workflow 改动；有 Docker 环境时跑 `docker compose config -q` 或本地构建 |
| 文档 / 示例 | 文档里的命令原样跑一遍；涉及示例配置时跑对应 `--dry-run` 或 `crontab` |
| 全量（等价 CI） | `python -m py_compile pushrelay.py` 且 `python -m unittest discover -s tests -v` 且 `sh -n entrypoint.sh` |

- 测试必须能在无网络、无真实凭据、无真实 `group_openid` 的环境下通过。
- Windows 跳过的用例是平台限制，不是失败；CI 在 Linux 上必须完整跑通。
- `--dry-run` 必须做到不联网、不打印真实 token、不移动 inbox 文件。

## 审核与接受标准

PR 描述必须包含五段，缺一段就是不合格 PR：

```markdown
## 背景
要解决的现象/需求，附复现步骤或日志片段。

## 改动
- 做了什么，为什么这样做
- 影响哪些命令、配置项、归档行为或输出格式

## 验证
- `python -m py_compile pushrelay.py` → 通过
- `python -m unittest discover -s tests -v` → NNN tests OK，N skipped（说明 skipped 是否为平台限制）
- `sh -n entrypoint.sh` → 通过（如改动入口）
- `docker compose config -q` → 通过（如改动编排）

## 影响面
config.json / jobs.json 结构 / inbox 归档语义 / crontab 生成 / Docker 镜像 / 是否需要用户迁移

## 风险与回滚
最坏情况是什么，怎么回滚（revert 哪个 commit；inbox 中未发送文件如何处理）
```

- 标题与 commit 标题同格式（`fix: ...`），因为合并后它就是主干上的记录。
- 规模：有效 diff 尽量 ≤ 400 行；超了就拆。纯移动/纯格式化单独开 PR。
- 合入条件：CI 绿（`py_compile` + `unittest` + `sh -n entrypoint.sh`）、作者自审过完整 diff、
  无凭据与运行数据、示例与文档已同步。
- **PR 由维护者合并**：不要自行合并或开启 auto-merge，哪怕 CI 全绿、改动只是文档。
- 破坏性变更（`config.json` / `jobs.json` 结构、CLI 参数、inbox 归档语义、镜像行为）在标题加 `!`
  并在描述首段标注「破坏性变更」，同时给出迁移步骤。
- 大改动先开 issue 或 draft PR 对齐方案，不要写完 500 行才让人看方向。
- 评审意见要么改，要么在 PR 里说明为什么不改；不要静默忽略。

## 持续集成与发版

### 仓库自带的两个工作流

| 文件 | 触发 | 作用 |
| --- | --- | --- |
| `.github/workflows/ci.yml` | PR 到 `main`、push 到 `main`，以及被 `release.yml` 复用 | `py_compile` + `unittest` + `sh -n entrypoint.sh` |
| `.github/workflows/release.yml` | 推 `v*` tag | 门禁 → 推 GHCR → 离线包 → Release |

PR 只跑 `ci.yml` 的检查；不要偷偷往 PR 流水线里加别的门禁。

### 发布版本（打 tag 自动出镜像 + Release）

推送一个 `v主.次.修订` 形式的 tag，`.github/workflows/release.yml` 会自动完成：

1. 复用 `ci.yml` 跑编译检查、unittest 与 `entrypoint.sh` 语法检查
2. 构建镜像并推送到 `ghcr.io/jiubook/pushrelay`，标签为 `0.2.0`、`0.2`、`latest`
3. 生成未压缩离线镜像包 `pushrelay-v0.2.0.tar`
4. 创建 GitHub Release，自动生成变更说明并挂上离线包

```bash
git tag v0.2.0
git push origin v0.2.0
```

- 只接受 `v0.2.0` 及 `v0.2.0-rc1` 这类形式；预发布（`-rc`）只推 `0.2.0-rc1`，不覆盖 `0.2` 和 `latest`，
  这是预期行为，不要「修正」它。
- 镜像目前只出 `linux/amd64`；GHCR 不接受大写镜像名，workflow 会把仓库名转小写。
- 离线包刻意不压缩：部分内网 / 私有云平台与国产容器引擎的「导入镜像」只收未压缩 tar。
- 发布失败优先在 Actions 页面点 "Re-run all jobs"；不要手工改 Release 附件或镜像 tag。
  需要换 tag 内容时先告知维护者，由维护者决定是否删远端 tag 后重新打（删 tag 属于不可逆操作）。

### 发版前检查清单

1. `main` 上 CI 绿；tag 从 `main` 打。
2. 把 `docs/USAGE.md`、`docker-compose.release.yml`、`release.yml` 注释里的示例版本对齐本次 tag
   （本仓库没有单独的 `version` 文件）。
3. 文档已跟上版本：`docs/USAGE.md`（CLI / 配置 / 部署）、本文件（流程）、`README.md`（定位 / 快速开始）。
4. 无凭据与运行数据入库；`examples/` 只有占位符。

## 文档

- `README.md` 是公开版文档的项目介绍：项目是什么、核心特性、配合 MCTTK、快速开始、文档索引、注意事项、许可。
- `docs/USAGE.md` 是完整用法：前置条件、部署、配置、jobs.json、inbox 约定、CLI 参数、升级回滚、错误码、安全约定。
- `CONTRIBUTING.md` 是本文件：贡献流程、代码规范、测试与验证、PR / 发版标准。
- 行为变了就同步对应文档：CLI 参数 / 配置项 / jobs.json 字段 / inbox 归档规则 / Docker 或发布流程。
- `examples/` 的示例必须是占位符（`YOUR_APP_ID` 等），不得出现真实凭据、真实 `group_openid` 或真实群名映射。
- 文档里的命令必须能直接复制运行；不确定的命令不要写。改了命令要在对应环境实测一次。
- 长文档或阶段性结论需要落盘时先与维护者确认位置，不要随手把临时记录堆到根目录。
