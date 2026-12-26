#!/usr/bin/env python3
"""model-trio 的 MCP 服务器：把任务交给本机的 Codex 和 Antigravity 命令行。

stdio 传输，每行一条 JSON-RPC 消息。每次工具调用起一个子进程，等它结束，返回它最后的汇报。
调用可能持续几分钟到一个多小时：Claude Code 会把超过两分钟的调用转到后台，这里不用自己管。
"""
import json
import os
import queue
import re
import signal
import subprocess
import sys
import tempfile
import threading
from functools import partial

ROOT = os.path.dirname(os.path.abspath(__file__))
PROTOCOL = "2025-06-18"

CODEX_RULES = """

---
调用方追加的固定规矩：
- 不提交、不推送、不切换分支，这些由调用方做。
- 这一轮结束即停止，运行中无法与调用方对话。最后一条消息就是交给调用方的汇报：写清结论、依据（文件:行号，或命令和结果）、没做完或没验证的部分。
"""

CODEX_REVIEW_RULES = """

---
调用方追加的固定规矩：
- 每条发现写清位置（文件:行号）和具体出错场景：什么输入或操作下，出什么错。
"""

AGY_PROMPT = """项目目录：{cwd}（只读）。你当前所在的目录是空的，不是项目。

{task}

---
调用方追加的固定规矩：
- 只读：不修改任何文件，只给意见。
- 运行中无法与调用方对话，最后一条回复就是交给调用方的全部内容。
- 没有对照代码核实过的判断，标明「推测」。
"""

CODEX_COMMON = "Codex 只看得到 task 和 cwd 下的文件，看不到当前对话；它运行在沙箱里，不联网，不提交。"
CODEX_CWD = {"type": "string", "description": "工作目录的绝对路径，须在 git 工作副本里。"}
CODEX_SESSION = {"type": "string", "description": "续接之前那个 Codex 会话（追加要求、返工）。"}
CODEX_SETTINGS = {
    "model": {"type": "string", "description": "不给就用用户 Codex 设置里的模型。"},
    "effort": {"type": "string", "description": "思考强度，如 high、xhigh。不给就用用户 Codex 设置里的。"},
}
# Claude Code 只并行执行标了 readOnlyHint 的工具。标记按工具生效，所以能改文件的 codex_write 单独成一个工具，不标
READ_ONLY = {"readOnlyHint": True}

TOOLS = [
    {
        "name": "codex_read",
        "description": "请本机的 Codex 命令行做只读调研，等它做完，返回它的汇报和 session_id。可以同时发出多个。" + CODEX_COMMON,
        "annotations": READ_ONLY,
        "inputSchema": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "任务书。"},
                "cwd": CODEX_CWD,
                "session_id": CODEX_SESSION,
                **CODEX_SETTINGS,
            },
            "required": ["task", "cwd"],
        },
    },
    {
        "name": "codex_review",
        "description": "请本机的 Codex 命令行用自带的审查流程审查代码，只读，等它做完，返回它的发现。可以同时发出多个。" + CODEX_COMMON,
        "annotations": READ_ONLY,
        "inputSchema": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "审查范围（如未提交的改动，或 <基线>...HEAD）和希望重点看的地方。"},
                "cwd": CODEX_CWD,
                **CODEX_SETTINGS,
            },
            "required": ["task", "cwd"],
        },
    },
    {
        "name": "codex_write",
        "description": "把一项写代码的任务交给本机的 Codex 命令行，它可以改 cwd 下的文件，等它做完，返回它的汇报和 session_id。"
        "同时发出多个时逐个执行。" + CODEX_COMMON,
        "inputSchema": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "任务书。"},
                "cwd": CODEX_CWD,
                "session_id": CODEX_SESSION,
                **CODEX_SETTINGS,
            },
            "required": ["task", "cwd"],
        },
    },
    {
        "name": "antigravity",
        "description": "向本机的 Antigravity 命令行（Gemini）提一个问题，或请它出一份方案，等它答完，返回回复和 conversation_id。"
        "它只看得到 task，看不到当前对话；能读 cwd 下的文件、运行只读命令，不能改任何文件。可以同时发出多个。",
        "annotations": READ_ONLY,
        "inputSchema": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "问题或任务，连同它需要的背景。"},
                "cwd": {"type": "string", "description": "项目目录的绝对路径，Antigravity 只能读这个目录。"},
                "conversation_id": {"type": "string", "description": "续接之前那次对话（追问）。"},
                "model": {"type": "string", "description": "不给就用 Antigravity 的默认模型；可选的名字见 `agy models`。"},
            },
            "required": ["task", "cwd"],
        },
    },
]

active = {}  # 请求编号 -> 子进程；还没启动（例如在排队）时是 None。取消就是从这里拿掉
active_lock = threading.Lock()
writes = queue.Queue()  # 等待执行的 codex_write 请求
write_lock = threading.Lock()


class Cancelled(Exception):
    pass


def send(message):
    with write_lock:
        sys.stdout.write(json.dumps(message, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def run(request_id, argv, cwd, stdin_text=None, env=None):
    """运行子进程到结束，返回（退出码，标准输出，标准错误）。子进程自成一个进程组，取消时整组停掉。"""
    with active_lock:
        if request_id not in active:
            raise Cancelled()
        proc = active[request_id] = subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL if stdin_text is None else subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
    out, err = proc.communicate(stdin_text)
    with active_lock:
        if active.pop(request_id, None) is None:
            raise Cancelled()
    return proc.returncode, out, err


def cancel(request_id):
    with active_lock:
        proc = active.pop(request_id, None)
    if proc:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass  # 子进程刚好自己结束了（macOS 上进程组只剩僵尸进程时报 PermissionError）；不能让主循环退出，连累其他调用


def failure(what, code, out, err):
    return "%s（退出码 %s）。\n--- 标准输出末尾 ---\n%s\n--- 标准错误末尾 ---\n%s" % (what, code, out[-2000:], err[-2000:]), True


def codex(mode, request_id, args):
    session = args.get("session_id")
    config = ['approval_policy="never"', 'sandbox_mode="%s"' % ("workspace-write" if mode == "write" else "read-only")]
    if args.get("model"):
        # 审查流程优先用 review_model，所以两个都设
        config += ['model="%s"' % args["model"], 'review_model="%s"' % args["model"]]
    if args.get("effort"):
        config.append('model_reasoning_effort="%s"' % args["effort"])

    argv = ["codex", "exec"]
    if mode == "review":
        argv.append("review")
    elif session:
        argv.append("resume")
    with tempfile.TemporaryDirectory() as tmp:
        report_file = os.path.join(tmp, "report.md")
        argv += ["--json", "-o", report_file]
        for item in config:
            argv += ["-c", item]
        if session:
            argv.append(session)
        argv.append("-")  # 任务书从标准输入读
        rules = CODEX_REVIEW_RULES if mode == "review" else CODEX_RULES
        code, out, err = run(request_id, argv, args["cwd"], stdin_text=args["task"] + rules)
        report = open(report_file, encoding="utf-8").read() if os.path.exists(report_file) else ""

    if code != 0 or not report.strip():
        return failure("Codex 出错或没有交回汇报", code, out, err)
    if mode == "review":
        return report, False
    if not session:
        session = re.search(r'"thread_id":"([^"]+)"', out).group(1)
    return "session_id: %s\n\n%s" % (session, report), False


def antigravity(request_id, args):
    project = os.path.abspath(args["cwd"])
    # 让它在一个空目录里运行、只把项目目录授权成只读：它的命令沙箱只允许写自己的工作目录，
    # 这样命令和文件工具都改不了项目。直接在项目里运行时，命令仍然能写文件。
    # 每次调用各用一个目录，同时运行的几个才不会互相覆盖临时文件。
    # 不删：续接对话时，它的命令仍在这个对话最初的目录里运行，目录没了命令就启动不了。
    parent = os.path.join(os.environ["CLAUDE_PLUGIN_DATA"], "agy-cwd")
    os.makedirs(parent, exist_ok=True)
    workdir = tempfile.mkdtemp(dir=parent)
    settings = {"permissions": {"allow": ["read_file(%s)" % project], "deny": ["write_file(*)"]}}
    argv = [
        "agy",
        "--print", AGY_PROMPT.format(cwd=project, task=args["task"]),
        "--output-format", "json",
        "--settings", json.dumps(settings),
    ]
    if args.get("model"):
        argv += ["--model", args["model"]]
    if args.get("conversation_id"):
        argv += ["--conversation", args["conversation_id"]]
    # 它的命令沙箱读不到用户主目录下的 git 配置，git 会直接报错退出；让 git 不读全局配置
    code, out, err = run(request_id, argv, workdir, env=dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull))

    try:
        data = json.loads(out)
    except ValueError:
        data = {}
    if code != 0 or data.get("status") != "SUCCESS" or not data.get("response", "").strip():
        return failure("Antigravity 出错或没有给出回复", code, out, err)
    return "conversation_id: %s\n\n%s" % (data["conversation_id"], data["response"]), False


HANDLERS = {
    "codex_read": partial(codex, "read"),
    "codex_review": partial(codex, "review"),
    "codex_write": partial(codex, "write"),
    "antigravity": antigravity,
}


def call(request):
    params = request["params"]
    try:
        text, is_error = HANDLERS[params["name"]](request["id"], params.get("arguments") or {})
    except Cancelled:
        return
    except Exception as error:  # 意外原样报给调用方，服务器继续运行
        text, is_error = "%s: %s" % (type(error).__name__, error), True
        with active_lock:
            active.pop(request["id"], None)
    send({"jsonrpc": "2.0", "id": request["id"], "result": {"content": [{"type": "text", "text": text}], "isError": is_error}})


def write_worker():
    """逐个执行 codex_write。Claude Code 把超过两分钟的调用转到后台后就会发出下一个，所以要在这里排队。"""
    while True:
        call(writes.get())


def main():
    threading.Thread(target=write_worker, daemon=True).start()
    with open(os.path.join(ROOT, ".claude-plugin", "plugin.json"), encoding="utf-8") as f:
        version = json.load(f)["version"]
    for line in sys.stdin:
        request = json.loads(line)
        method = request.get("method")
        if method == "initialize":
            result = {"protocolVersion": PROTOCOL, "capabilities": {"tools": {}}, "serverInfo": {"name": "model-trio", "version": version}}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "ping":
            result = {}
        elif method == "tools/call":
            with active_lock:
                active[request["id"]] = None
            if request["params"]["name"] == "codex_write":
                writes.put(request)
            else:
                threading.Thread(target=call, args=(request,), daemon=True).start()
            continue
        elif method == "notifications/cancelled":
            cancel(request["params"]["requestId"])
            continue
        elif "id" in request and method:
            send({"jsonrpc": "2.0", "id": request["id"], "error": {"code": -32601, "message": "Method not found: %s" % method}})
            continue
        else:
            continue  # 其他通知，以及对方发来的响应
        send({"jsonrpc": "2.0", "id": request["id"], "result": result})
    # 标准输入关闭说明 Claude Code 退出了：停掉还在运行的子进程，排队的不再启动
    for request_id in list(active):
        cancel(request_id)


if __name__ == "__main__":
    main()
