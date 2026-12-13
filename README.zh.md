# dsh-gui-session

[English](README.md) · MIT

一个 **DSH 技能**：从命令行创建并驱动**界面上看得见的 GUI 会话**。

一个脚本，两件事：

1. **在工作区里建会话** —— 会话会落进 `dsh web` 侧栏里该工作区的分组，而不是「未分组」，可以带启动命令。
2. **对已有会话说话** —— 唤醒它、续聊它、或者中途 steer 改方向，让会话之间可以接力。

```bash
# 在当前工作区建会话并直接跑任务
python3 scripts/dsh_session.py --title "夜间回归" \
  --command "跑一遍 tests/，把前 20 条失败贴出来" --expect "OK"

# 唤醒已有会话
python3 scripts/dsh_session.py --session session-xxxx --command "汇报一下进度"

# 对正在跑长任务的会话插话改方向
python3 scripts/dsh_session.py --session session-xxxx --mode steer \
  --command "停止剩余步骤，只回复 STEERED-OK"

# 指定模型与思考深度
python3 scripts/dsh_session.py --title "astra" \
  --provider openai-codex --model gpt-6.3-astra --effort medium --command "hi"

python3 scripts/dsh_session.py --list-models      # 有哪些模型
python3 scripts/dsh_session.py --list-workspaces  # 有哪些工作区
```

## 为什么需要它

`dsh headless "<task>"` 能跑一次性的 agent，但它创建的会话只带 `cwd`、不带 `workspaceId`，
工作区注册表不会记录它，界面上必然落到**未分组**。唯一能产出「分组正确、界面可见」会话的，
是 `dsh web` 自己的 `session/create`（带 `workspaceId`）——而那是浏览器在调的接口。

本技能把这个调用搬到命令行，并额外暴露 `session/prompt`——DSH 没有原生的会话间通道，
这是唯一能让**另一个** GUI 会话动起来的办法。

机制、wire 格式、失败模式见 [`references/protocol.md`](references/protocol.md)；
会话间语义（以及 `queue` vs `steer` 的 A/B 实测）见 [`references/inter-session.md`](references/inter-session.md)。

## ⚠️ 安全模型（先读这个）

`dsh web` 用「进程级 launch token → 签名 cookie」保护 `/api/*`。本技能**自己签发那个 cookie**：
读取 `~/.dsh/.credentials.yaml` 里持久化的签名密钥（`client-connection/browser-session`），
效果等同于**以你的浏览器身份**访问本机的 `dsh web`。

这意味着：

- 它绕过的是**应用层鉴权**，不是操作系统沙箱。
- 只适用于：**本机、你自己的账号、你自己的 workspace**。
- 任何能读 `~/.dsh/.credentials.yaml` 的进程本来就能做到；本技能只是把它变得方便。
- 注入到别的会话的消息，来源是 `source.kind: "user"`，**与人手打无法区分**。
  注入内容必须自带来源前缀（如 `[来自会话 foo]`），不要用它冒充人类。

需要「受支持、可审计」的集成路径时，用 `dsh-webhook`（事件 → 工作区会话）。
本技能是它的本地即时替代方案。

## 依赖

| 依赖 | 说明 |
|---|---|
| 正在运行的 `dsh web` | 脚本从进程命令行发现端口，也可用 `--port` 指定 |
| Python 3.10+ | 用了 `X \| None` 注解 |
| `PyYAML` | `pip install pyyaml` |
| `zstd` CLI（可选） | 仅 `--expect` / transcript 校验需要 |

## 安装

技能从「包含 `<name>/SKILL.md` 的目录」发现。把仓库放进你的技能根目录（或做软链），并保持脚本可执行：

```bash
git clone https://github.com/wyl0929/dsh-gui-session.git ~/dsh-gui-session
ln -s ~/dsh-gui-session ~/.agents/skills/gui-session   # 按你的技能根目录调整
chmod +x ~/dsh-gui-session/scripts/dsh_session.py
```

之后对 agent 说「起一个 GUI 会话」，或直接跑上面的命令。

## 参数

| 参数 | 含义 |
|---|---|
| `--command / -c` | 要投递的消息；省略 = 只建空会话 |
| `--session <id>` | 复用已有会话，不新建 |
| `--mode queue\|steer` | 投递语义，见下。默认 `queue` |
| `--title / -t` | 会话标题（新建或改名） |
| `--workspace / -w` | 工作区路径/ID/标题；默认当前 `cwd` |
| `--provider` / `--model` / `--effort` | 模型路由与思考深度；provider 与 model 须同给 |
| `--expect <text>` | 阻塞等到 transcript 出现 `<text>`；超时退出码 5 |
| `--wait <秒>` | 按 transcript 增长等待，而不是指定文本 |
| `--preset` | agent preset |
| `--register` | 把未注册的 `cwd` 注册成工作区（会新建） |
| `--list-models` / `--list-workspaces` / `--json` | 查询 / 机器可读输出 |

### `queue` 与 `steer`

DSH 每个 agent 有两个待处理队列，`session/prompt` 可指定进哪个：

| 模式 | 落到 | 被处理的时机 | 打断在跑的工具？ |
|---|---|---|---|
| `queue`（默认） | `next-turn` | 当前回合结束后 → 新回合 | 否 |
| `steer` | `next-step` | **当前回合**的下一个 step 边界 | **否** |

实测：`sleep 20` 工具调用在跑时，`02:04:33` 发的 `steer` 到 `02:04:46` 才被消费——正好在那条调用返回之后，随后 agent 丢掉了剩余步骤。
`steer` 改的是**方向**，省不了**时间**；要真正中止，得 abort。

### 退出码

| 码 | 含义 |
|---|---|
| 0 | 成功 |
| 2 | 参数错误（如只给 `--provider` 不给 `--model`） |
| 3 | 目标工作区/会话未注册 |
| 4 | 会话建成但没挂进分组 |
| 5 | `--expect` 文本始终没出现 |

## 目录

```
SKILL.md                    # 给 agent 读的动作清单（技能本体）
references/protocol.md      # RPC wire 格式、descriptor、鉴权、坑
references/inter-session.md # 会话间语义 + 实验数据
scripts/dsh_session.py      # CLI（单文件，stdlib + PyYAML）
```

## 兼容性

脚本对接的是 `dsh web` 的**内部** HTTP API（`POST /api/<endpoint>`），基于 2026-12 的 DSH 验证。
endpoint 名、参数形状、cookie 格式都是内部实现，可能随时变化。
若某版本失效，`references/protocol.md` 记录了如何从安装好的包里重新推导这些调用。

## 许可证

MIT — 见 [LICENSE](LICENSE)。
