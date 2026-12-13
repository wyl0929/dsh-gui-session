#!/usr/bin/env python3
"""在正在运行的 `dsh web` 里创建分组正确的可见 Session，或向已有 Session 投递消息。

两种模式共用一个脚本：
  * 新建模式（默认）：`session/create {workspaceId}` —— 服务端会 workspace.attachSession()，
    所以会话落进目标工作区分组，而不是界面上的「未分组」。
    （`dsh headless` 只带 cwd 不带 workspaceId，永远分不了组，因此不用它。）
  * 复用/唤醒模式（`--session <id>`）：`session/prompt` 往已有会话投递一条 user 消息。
    这是 DSH 里唯一能"叫醒另一个 GUI 会话"的路径——没有原生会话间通道，本质是
    以本机客户端身份调用 Web 服务的 RPC。

投递语义（--mode）：
  queue（默认）：进收件箱 next-turn，当前回合结束后开新回合处理。
  steer        ：进 next-step，在当前回合的下一个 step 边界插入；不 abort 模型请求、
                 也不打断正在执行的工具调用。

用法：
    # 在当前 cwd 对应的工作区建会话并下发启动命令
    python3 dsh_session.py --command "跑一下 tests" --title "夜间测试"

    # 指定工作区（路径 / id / 标题都可以）
    python3 dsh_session.py --workspace /path/to/project --command "读 docs/STATUS.md"

    # 唤醒/续聊一个已有会话（会话间通信）
    python3 dsh_session.py --session session-xxxx --command "汇报一下进度"

    # 打断式插话：目标正在跑长任务时插到它下一个 step
    python3 dsh_session.py --session session-xxxx --mode steer --command "停止剩余步骤，回复 STEERED-OK"

    # 只看有哪些工作区 / 只要 JSON
    python3 dsh_session.py --list-workspaces
    python3 dsh_session.py --command "..." --json

依赖：python3 + PyYAML；zstd（可选，仅用于校验回执）。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

DSH_HOME = os.environ.get("DSH_HOME") or os.path.expanduser("~/.dsh")
CRED_FILE = os.path.join(DSH_HOME, ".credentials.yaml")
WORKSPACE_FILE = os.path.join(DSH_HOME, "storages", "workspace.json")
SESSIONS_ROOT = os.path.join(DSH_HOME, "sessions")
AUTH_RECORD = "client-connection/browser-session"
DEFAULT_PORT = 3080


# ---------------------------------------------------------------- 基础工具
def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def fail(message: str, code: int = 2) -> "NoReturn":  # noqa: F821
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(code)


def load_yaml(path: str) -> dict:
    try:
        import yaml  # type: ignore
    except ImportError:
        fail("需要 PyYAML（python3 -m pip install pyyaml）")
    with open(path, encoding="utf-8") as handle:
        return yaml.safe_load(handle)


# ---------------------------------------------------------------- 发现运行时
def detect_port(explicit: int | None) -> int:
    """定位正在运行的 dsh web 端口：显式参数 > 进程 cmdline > 3080。"""
    if explicit:
        return explicit
    try:
        out = subprocess.run(["ps", "-eo", "args="], capture_output=True, text=True, timeout=10).stdout
    except Exception:  # noqa: BLE001
        return DEFAULT_PORT
    for line in out.splitlines():
        if re.search(r"\bdsh\b.*\bweb\b", line) and "grep" not in line:
            match = re.search(r"--port[= ](\d+)", line)
            if match:
                return int(match.group(1))
    return DEFAULT_PORT


def build_cookie(authority: str) -> str:
    """用持久化的 cookie 签名密钥自签本机浏览器 cookie（等价于以用户浏览器身份）。"""
    if not os.path.exists(CRED_FILE):
        fail(f"找不到 {CRED_FILE}；先打开一次 GUI 让它生成 browser-session 记录")
    records = (load_yaml(CRED_FILE) or {}).get("records") or {}
    record = records.get(AUTH_RECORD)
    if not record:
        fail(f"{CRED_FILE} 里没有 {AUTH_RECORD}；先在浏览器打开一次 dsh web")
    raw = (record.get("payload") or {}).get("secret")
    if not isinstance(raw, str):
        fail("browser-session 记录格式不认识")
    secret = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
    now = int(time.time() * 1000)
    payload = {
        "version": 1,
        "authority": authority,
        "issuedAt": now,
        "expiresAt": now + 30 * 24 * 3600 * 1000,
    }
    body = b64url(json.dumps(payload, separators=(",", ":")).encode())
    signature = b64url(hmac.new(secret, body.encode(), hashlib.sha256).digest())
    return f"dsh-auth-{b64url(hashlib.sha256(authority.encode()).digest())}=v1.{body}.{signature}"


class Host:
    def __init__(self, port: int):
        self.authority = f"127.0.0.1:{port}"
        self.cookie = build_cookie(self.authority)

    def call(self, endpoint: str, args: dict) -> dict:
        body = {
            "type": "client-request",
            "rpcId": str(uuid.uuid4()),
            "method": endpoint,
            "payload": {"args": args},
        }
        request = urllib.request.Request(
            f"http://{self.authority}/api/{endpoint}",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "Cookie": self.cookie},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                payload = json.loads(response.read().decode())
        except urllib.error.HTTPError as error:
            if error.code == 401:
                fail(
                    "401 unauthorized：服务端签名密钥与 ~/.dsh/.credentials.yaml 不一致"
                    "（换过 DSH_HOME 或服务重启后密钥被替换）。重开一次 GUI URL 再试。"
                )
            fail(f"HTTP {error.code}: {error.read().decode()[:300]}")
        except urllib.error.URLError as error:
            fail(f"连不上 {self.authority}（dsh web 没在跑？）：{error.reason}")
        result = payload.get("result") or {}
        if not result.get("ok"):
            fail(f"{endpoint} 失败：{json.dumps(result.get('error'), ensure_ascii=False)}")
        return result.get("value")


# ---------------------------------------------------------------- 工作区
def load_workspaces() -> dict:
    if not os.path.exists(WORKSPACE_FILE):
        fail(f"找不到 {WORKSPACE_FILE}")
    tables = (json.load(open(WORKSPACE_FILE, encoding="utf-8")) or {}).get("tables") or {}
    return tables.get("workspaces") or {}


def resolve_workspace(target: str) -> tuple[str, dict]:
    workspaces = load_workspaces()
    for workspace_id, row in workspaces.items():
        if workspace_id == target:
            return workspace_id, row
    real = os.path.realpath(os.path.expanduser(target))
    for workspace_id, row in workspaces.items():
        if os.path.realpath(row.get("path", "")) == real:
            return workspace_id, row
    for workspace_id, row in workspaces.items():
        if row.get("title") == target:
            return workspace_id, row
    return "", {}


def describe_workspaces() -> str:
    rows = load_workspaces()
    lines = ["workspaceId                             sessions  path"]
    for workspace_id, row in sorted(rows.items(), key=lambda item: item[1].get("path", "")):
        lines.append(
            f"{workspace_id:39s} {len(row.get('sessionIds') or []):8d}  {row.get('path', '')}"
        )
    return "\n".join(lines)


def locate_session_workspace(session_id: str) -> tuple[str, dict]:
    """反查一个会话属于哪个工作区（按账本 sessionIds）。"""
    for workspace_id, row in load_workspaces().items():
        if session_id in (row.get("sessionIds") or []):
            return workspace_id, row
    return "", {}


# ---------------------------------------------------------------- 校验
def session_dir(workspace_path: str, session_id: str) -> str:
    slug = "--" + workspace_path.strip("/").replace("/", "-") + "--"
    return os.path.join(SESSIONS_ROOT, slug, session_id)


def transcript_size(workspace_path: str, session_id: str) -> int:
    path = os.path.join(session_dir(workspace_path, session_id), "session.v4.jsonl.zstd")
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def transcript_has(workspace_path: str, session_id: str, needle: str) -> bool:
    binary = shutil.which("zstd")
    path = os.path.join(session_dir(workspace_path, session_id), "session.v4.jsonl.zstd")
    if not binary or not os.path.exists(path):
        return False
    try:
        out = subprocess.run([binary, "-dc", path], capture_output=True, text=True, timeout=30).stdout
    except Exception:  # noqa: BLE001
        return False
    return needle in out if needle else bool(out.strip())


def attached(workspace_id: str, session_id: str) -> bool:
    try:
        return session_id in (load_workspaces().get(workspace_id, {}).get("sessionIds") or [])
    except Exception:  # noqa: BLE001
        return False


def describe_models(host: "Host") -> str:
    """把服务端的 modelCatalog 打成可读清单。"""
    catalog = host.call("session/modelCatalog", {}) or {}
    default = catalog.get("default") or {}
    lines = [f"默认: {default.get('provider')}/{default.get('model')}"]
    for group in catalog.get("groups") or []:
        lines.append("")
        lines.append(f"[{group.get('id')}] {group.get('name', '')}")
        for model in group.get("models") or []:
            efforts = (model.get("reasoning") or {}).get("efforts") or []
            effort_ids = ", ".join(e.get("id", "") for e in efforts) or "-"
            default_effort = (model.get("reasoning") or {}).get("defaultEffort")
            lines.append(
                f"  {model.get('id'):24s} {model.get('name', ''):20s}"
                f" efforts: {effort_ids}"
                + (f" (默认 {default_effort})" if default_effort else "")
            )
    return "\n".join(lines)


# ---------------------------------------------------------------- 主流程
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="在 dsh web GUI 的指定工作区分组内新建会话，并可下发启动命令"
    )
    parser.add_argument("--command", "-c", default="", help="启动命令（作为第一条 user message 下发）；留空只建空会话")
    parser.add_argument(
        "--session",
        default="",
        help="不新建，改为对已存在的会话下发命令/改标题（会话间互相唤起用）",
    )
    parser.add_argument("--title", "-t", default="", help="会话标题；留空用界面默认")
    parser.add_argument(
        "--mode",
        choices=["queue", "steer"],
        default="queue",
        help="投递语义：queue=排到下一轮（默认）；steer=插到当前轮的下一个 step 边界",
    )
    parser.add_argument("--workspace", "-w", default="", help="工作区路径/ID/标题；默认用当前 cwd 对应的工作区")
    parser.add_argument("--preset", default="", help="agent preset，默认交给服务端")
    parser.add_argument("--port", type=int, default=0, help="dsh web 端口；默认从进程 cmdline 探测")
    parser.add_argument("--wait", type=float, default=0.0, help="下发命令后最多等多少秒观察回执")
    parser.add_argument(
        "--expect",
        default="",
        help="期望在回执里出现的文本；给定时阻塞等它出现（默认最多 90s），超时退出码 5",
    )
    parser.add_argument("--register", action="store_true", help="cwd 未注册为工作区时，用 workspace/create 注册它")
    parser.add_argument("--provider", default="", help="模型 provider（须与 --model 同给），如 openai-codex")
    parser.add_argument("--model", default="", help="模型 id（须与 --provider 同给），如 gpt-6.3-astra")
    parser.add_argument("--effort", default="", help="reasoning effort，如 off/low/high/max（不写用服务端默认）")
    parser.add_argument("--list-models", action="store_true", help="打印可用 provider/model/effort 后退出")
    parser.add_argument("--list-workspaces", action="store_true", help="只打印工作区列表后退出")
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    args = parser.parse_args(argv)

    if args.list_workspaces:
        print(describe_workspaces())
        return 0

    host = Host(detect_port(args.port))

    if args.list_models:
        print(describe_models(host))
        return 0

    if args.session:
        workspace_id, row = locate_session_workspace(args.session)
        if not workspace_id:
            fail(
                f"会话 '{args.session}' 不在任何已注册工作区里；--list-workspaces 可查账本",
                code=3,
            )
        session_id = args.session
        created_new = False
    else:
        target = args.workspace or os.getcwd()
        workspace_id, row = resolve_workspace(target)

        if not workspace_id:
            if not args.register:
                fail(
                    f"'{target}' 不是已注册的工作区。\n可选：\n{describe_workspaces()}\n"
                    f"或加 --register 把它注册成工作区。",
                    code=3,
                )
            created = host.call("workspace/create", {"request": {"path": os.path.realpath(target)}})
            row = created["workspace"]
            workspace_id = row["workspaceId"]

        request: dict = {"workspaceId": workspace_id}
        if args.preset:
            request["agentPreset"] = args.preset
        session_id = host.call("session/create", {"request": request})["sessionId"]
        created_new = True

    if bool(args.provider) != bool(args.model):
        fail("--provider 与 --model 必须同时给（可用 --list-models 查）", code=2)
    selected = None
    if args.provider and args.model:
        model_request: dict = {
            "sessionId": session_id,
            "provider": args.provider,
            "model": args.model,
        }
        if args.effort:
            model_request["reasoningEffort"] = args.effort
        selected = host.call("session/selectModel", {"request": model_request}).get("selected")

    title = args.title
    if title:
        host.call("session/rename", {"request": {"sessionId": session_id, "title": title}})

    accepted = False
    if args.command:
        host.call(
            "session/prompt",
            {
                "request": {
                    "requestId": f"skill-{uuid.uuid4()}",
                    "sessionId": session_id,
                    "mode": args.mode,
                    "content": [{"type": "text", "text": args.command}],
                }
            },
        )
        accepted = True

    workspace_path = row.get("path", "")
    size_before = transcript_size(workspace_path, session_id)
    reply_seen = False
    if accepted and (args.wait > 0 or args.expect):
        deadline = time.time() + (args.wait or 90.0)
        while time.time() < deadline:
            if args.expect:
                if transcript_has(workspace_path, session_id, args.expect):
                    reply_seen = True
                    break
            elif transcript_size(workspace_path, session_id) > size_before + 400:
                reply_seen = True
                break
            time.sleep(1.0)

    summary = {
        "sessionId": session_id,
        "created": created_new,
        "workspaceId": workspace_id,
        "workspacePath": workspace_path,
        "title": title,
        "prompt": args.command,
        "mode": args.mode,
        "model": selected,
        "accepted": accepted,
        "replySeen": reply_seen,
        "attached": attached(workspace_id, session_id),
        "transcriptBytes": transcript_size(workspace_path, session_id),
        "transcriptPath": os.path.join(session_dir(workspace_path, session_id), "session.v4.jsonl.zstd"),
        "authority": host.authority,
    }

    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=1))
    else:
        print(f"session  : {summary['sessionId']}  ({'新建' if created_new else '复用'})")
        print(f"workspace: {workspace_id}  {workspace_path}")
        print(f"title    : {title or '(默认)'}")
        if selected:
            effort = selected.get("reasoningEffort")
            print(
                f"模型     : {selected.get('provider')}/{selected.get('model')}"
                + (f"  effort={effort}" if effort else "")
            )
        print(f"命令     : {'已下发（mode=' + args.mode + '）' if accepted else '(空会话)'}")
        print(f"分组校验 : {'已挂到工作区 ✓' if summary['attached'] else '未挂上 ✗'}")
        print(f"落盘      : {summary['transcriptPath']}")
        if accepted:
            print(f"回执      : {'已见到' + ('「' + args.expect + '」' if args.expect else '') if reply_seen else '未校验（加 --expect 可等回复）'}")

    if not summary["attached"]:
        fail("会话已创建但没挂进工作区分组；检查 workspaceId 与注册表", code=4)
    if args.expect and not reply_seen:
        fail(f"等待回执超时：transcript 里没出现 '{args.expect}'", code=5)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
