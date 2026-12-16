"""kill-guard：挡住「按名字或命令行文字找进程再停」的 Bash 命令（PreToolUse 钩子）。

pkill -f 拿整条命令行做子串匹配。Mac 上几乎所有程序都在 /Applications 或 Application Support 下，
一条 pkill -f "cat" 曾把 Claude 桌面端、所有并行会话、Chrome、微信一起杀掉（2026-10-18）。
挡住时退出码 2：命令不执行，stderr 交给 Claude，让它改成按进程号停。只看本机命令的写法，
ssh 到别的机器上执行的（引号里的远程命令）不管。

分两步：Parser 照 shell 的语法把命令文字拆成一条条真正会执行的命令（引号里的文字、注释、heredoc 正文
不算命令，$(…) 算）；Guard 按执行顺序逐条看，并记住哪些变量装着按名字找来的进程号。
"""
import json, re, sys

BY_NAME = "pkill / killall 按名字匹配进程"
BY_XARGS = "把找出来的进程号交给 xargs kill"
BY_LOOKUP = "把按名字找来的进程号交给 kill（$(pgrep …)、装着它的变量、逐个停的循环都算）"

ADVICE = """按名字或命令行文字找进程，会误杀名字、路径里碰巧带这几个字的程序（pkill -f 曾把 Claude 桌面端、并行会话、Chrome、微信一起杀掉）。改用：
- 自己起的进程：kill 启动时记下的进程号（$!），或用启动它的工具自带的停法（后台任务的停止、预览的停止、launchctl、systemctl）；
- 要找进程：pgrep -fl 或 ps 只列出来，逐个确认是自己起的，再 kill <进程号>；
- 按端口找：kill $(lsof -ti tcp:<端口> -sTCP:LISTEN)，只停监听这个端口的那一个（不加 -sTCP:LISTEN 会连连着这个端口的浏览器一起列出来）。"""

ASSIGN = re.compile(r"([A-Za-z_]\w*)(?:\[[^\]]*\])?\+?=")
VAR = re.compile(r"\$([A-Za-z_]\w*|[0-9@*!?$#-])")
BRACE_VAR = re.compile(r"[=~^#!]*(?:\([^)]*\))?[=~^#]*([A-Za-z_]\w*|[0-9]+|[@*!])")
HEREDOC_DELIM = re.compile(r"[ \t]*((?:'[^'\n]*'|\"[^\"\n]*\"|\\.|[^\s;&|<>()'\"\\])+)")
GROUP_END = {"{": "}", "if": "fi", "while": "done", "until": "done", "for": "done", "select": "done", "case": "esac"}
SKIP_WORDS = {"then", "do", "else", "elif", "!"}  # 后面直接跟着一条命令的保留字

# 放在命令前面、自己不做事的前缀，和它们带参数的选项
PREFIXES = {
    "sudo": {"-u", "-g", "-h", "-p", "-C", "-D", "-R", "-T", "-U", "--user", "--group"}, "doas": {"-u", "-C"},
    "env": {"-u", "-C", "-P", "--unset", "--chdir"}, "timeout": {"-s", "-k", "--signal", "--kill-after"},
    "gtimeout": {"-s", "-k", "--signal", "--kill-after"}, "nice": {"-n"}, "exec": {"-a"}, "time": {"-f", "-o"},
    "stdbuf": {"-i", "-o", "-e"}, "caffeinate": {"-t", "-w"}, "command": set(), "builtin": set(), "nohup": set(),
    "setsid": set(), "noglob": set(), "nocorrect": set(),
}
XARGS_OPTS = {"-E", "-I", "-J", "-L", "-n", "-P", "-R", "-S", "-s", "-a", "-d", "--max-args", "--max-procs",
              "--max-lines", "--arg-file", "--delimiter", "--replace"}
SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
READ_OPTS = {"read": {"-p", "-d", "-n", "-N", "-t", "-u", "-i"}, "mapfile": {"-d", "-n", "-O", "-s", "-u", "-C", "-c"}}
READ_OPTS["readarray"] = READ_OPTS["mapfile"]
DECLARES = {"export", "local", "declare", "typeset", "readonly"}


class Blocked(Exception):
    pass


class Word:
    """一个参数：text 去掉了引号，变量和 $(…) 保留原文；subs 是里面会执行的命令；names 是引用的变量。"""

    def __init__(self):
        self.text, self.subs, self.names, self.quoted = "", [], set(), False


class Cmd:
    def __init__(self):
        self.words, self.redirs = [], []  # redirs：[(符号, Word)]


class Group:
    """( … )、{ … }、if、while、for、case。body 是若干条管道，每条管道是命令的列表。"""

    def __init__(self, kind, header=None):
        self.kind, self.header, self.body, self.redirs = kind, header, [], []


class Parser:
    def __init__(self, text):
        self.s, self.i, self.heredocs = text, 0, []

    def peek(self, n=1):
        return self.s[self.i:self.i + n]

    def blanks(self):
        while self.i < len(self.s):
            if self.peek() in " \t\r":
                self.i += 1
            elif self.peek(2) == "\\\n":
                self.i += 2
            elif self.peek() == "#":
                while self.i < len(self.s) and self.peek() != "\n":
                    self.i += 1
            else:
                return

    def newline(self):
        self.i += 1
        pending, self.heredocs = self.heredocs, []
        for word, delim, raw, strip in pending:
            start = self.i
            while True:
                end = self.s.find("\n", self.i)
                line = self.s[self.i:end if end >= 0 else len(self.s)]
                body_end = self.i
                self.i = end + 1 if end >= 0 else len(self.s)
                if (line.lstrip("\t") if strip else line) == delim:
                    self.i = end if end >= 0 else len(self.s)  # 留着换行，交给外层当分隔
                    break
                if end < 0:
                    body_end = len(self.s)
                    break
            body = self.s[start:body_end]
            if raw:
                word.text = body
            else:
                Parser(body).double_quoted(word, None)
            if self.peek() == "\n":
                self.i += 1

    def script(self, end=None):
        """读到 end（")" 或某个结束保留字）为止，返回若干条管道。"""
        lines, pipe = [], []
        while True:
            self.blanks()
            if self.i >= len(self.s):
                break
            c = self.peek()
            if c == ")":
                if end and end != "esac":
                    break  # 留给外层的括号
                self.i += 1
                if end:
                    pipe = []  # case 的匹配模式，不是命令
                continue
            if c == "\n":
                self.newline()
                if pipe and not pipe[-1]:
                    continue  # 竖线后面换行，管道还没完
            elif c in ";&|" and self.peek(2) != "&>":
                op = next(o for o in ("||", "&&", "|&", ";;&", ";;", ";&", ";", "&", "|")
                          if self.s.startswith(o, self.i))
                self.i += len(op)
                if op in ("|", "|&"):
                    pipe.append(None)  # 占位：等下一段
                    continue
            else:
                node = self.command(end)
                if node == end and end:
                    break
                if isinstance(node, (Cmd, Group)):
                    if pipe and pipe[-1] is None:
                        pipe.pop()
                    pipe.append(node)
                continue
            lines.append(pipe)
            pipe = []
        lines.append(pipe)
        return [[n for n in p if n] for p in lines if any(p)]

    def command(self, end):
        cmd = Cmd()
        while True:
            self.blanks()
            c = self.peek()
            if not c or c in "\n;|)" or (c == "&" and self.peek(2) != "&>"):
                return cmd if cmd.words or cmd.redirs else None
            if c == "(" and not cmd.words:
                group = Group("(")
                if self.peek(2) == "((" and self.arithmetic():
                    cmd.words.append(Word())
                    continue
                self.i += 1
                group.body = self.script(")")
                self.i += 1
                return self.trailing(group)
            if self.redirect(cmd.redirs):
                continue
            start = self.i
            word = self.word()
            if self.i == start:
                self.i += 1  # 认不出的字符，跳过，保证一直往前走
                continue
            if cmd.words or word.quoted:
                cmd.words.append(word)
                continue
            t = word.text
            if t == end:
                return end
            if t in SKIP_WORDS:
                continue
            if t == "time":
                m = re.compile(r"\s+-p(?=\s)").match(self.s, self.i)
                self.i = m.end() if m else self.i
                continue
            if t == "function":
                self.blanks()
                self.word()
                self.empty_parens()
                continue
            if t == "[[":
                return self.trailing(self.condition())
            if t in GROUP_END:
                group = Group(t)
                if t in ("for", "select", "case"):
                    group.header = Cmd()
                    while True:  # for p in …、case … in，到分隔符或 in 为止
                        self.blanks()
                        if not self.peek() or self.peek() in "\n;&|()<>":
                            break
                        w = self.word()
                        group.header.words.append(w)
                        if t == "case" and w.text == "in" and len(group.header.words) > 1:
                            break
                    if t == "for" and self.peek(2) == "((":
                        self.arithmetic()
                group.body = self.script(GROUP_END[t])
                return self.trailing(group)
            if self.empty_parens():
                continue  # 函数定义：名字不是命令，后面的函数体照常看
            cmd.words.append(word)

    def trailing(self, node):
        while True:
            self.blanks()
            if not self.redirect(node.redirs):
                return node

    def empty_parens(self):
        m = re.compile(r"[ \t]*\([ \t]*\)").match(self.s, self.i)
        if m:
            self.i = m.end()
        return bool(m)

    def arithmetic(self):
        """(( … )) 里的 << 和 | 是运算符。光标在第一个括号上；不是算术就不动，返回 False。"""
        depth = 0
        for j in range(self.i, len(self.s)):
            depth += {"(": 1, ")": -1}.get(self.s[j], 0)
            if depth == 0:
                if self.s[j - 1] != ")":
                    return False
                self.i = j + 1
                return True
        return False

    def condition(self):
        """[[ … ]] 里的括号和竖线是正则或逻辑运算，不是命令的分隔。"""
        cmd = Cmd()
        while self.i < len(self.s):
            if self.peek() in " \t\r\n;&|()<>":
                self.i += 1
                continue
            word = self.word()
            if word.text == "]]" and not word.quoted:
                break
            cmd.words.append(word)
        name = Word()
        name.text = "[["
        cmd.words.insert(0, name)
        return cmd

    def redirect(self, redirs):
        m = re.compile(r"\d*(&>>|&>|<<<|<<-|<<|<>|<&|>>|>&|>\||<(?!\()|>(?!\())").match(self.s, self.i)
        if not m:
            return False
        self.i = m.end()
        op = m.group(1)
        if op in ("<<", "<<-"):
            d = HEREDOC_DELIM.match(self.s, self.i)
            if d:
                self.i = d.end()
                word = Word()
                redirs.append((op, word))
                delim = re.sub(r"['\"\\]", "", d.group(1))
                self.heredocs.append((word, delim, delim != d.group(1), op == "<<-"))
            return True
        self.blanks()
        redirs.append((op, self.word()))
        return True

    def word(self):
        w = Word()
        while self.i < len(self.s):
            c = self.peek()
            if c in " \t\r\n;&|)":
                break
            if c in "<>":
                if w.text or self.peek(2) not in ("<(", ">("):
                    break
                self.nested(w, 2)
            elif c == "(":
                if not w.text:
                    break
                if re.match(r"[ \t]*\([ \t]*\)", self.s[self.i:self.i + 8]) and not ASSIGN.fullmatch(w.text):
                    break  # 函数定义
                # 数组 P=( … ) 或 zsh 的通配限定：里面的词不是命令，只有 $(…) 会执行
                start = self.i
                self.i += 1
                for line in self.script(")"):
                    for node in line:
                        for inner in getattr(node, "words", []):
                            w.subs += inner.subs
                            w.names |= inner.names
                self.i += 1
                w.text += self.s[start:self.i]
            elif c == "\\":
                if self.peek(2) != "\\\n":
                    w.text += self.s[self.i + 1:self.i + 2]
                    w.quoted = True
                self.i += 2
            elif c == "'":
                end = self.s.find("'", self.i + 1)
                end = len(self.s) if end < 0 else end
                w.text += self.s[self.i + 1:end]
                w.quoted = True
                self.i = end + 1
            elif c == '"' or self.peek(2) == '$"':
                self.i += 1 if c == '"' else 2
                w.quoted = True
                self.double_quoted(w, '"')
            elif self.peek(2) == "$'":
                m = re.compile(r"\$'((?:\\.|[^'\\])*)'?", re.S).match(self.s, self.i)
                w.text += m.group(1).replace("\\n", "\n").replace("\\'", "'")
                w.quoted = True
                self.i = m.end()
            elif c in "$`":
                self.expansion(w)
            else:
                w.text += c
                self.i += 1
        return w

    def double_quoted(self, w, end):
        while self.i < len(self.s):
            c = self.peek()
            if c == end:
                self.i += 1
                return
            if c == "\\":
                nxt = self.s[self.i + 1:self.i + 2]
                w.text += {"\n": ""}.get(nxt, nxt) if nxt in '$`"\\\n' else c + nxt
                self.i += 2
            elif c in "$`":
                self.expansion(w)
            else:
                w.text += c
                self.i += 1

    def nested(self, w, skip):
        start = self.i
        self.i += skip
        w.subs.append(self.script(")"))
        self.i += 1
        w.text += self.s[start:self.i]

    def expansion(self, w):
        start = self.i
        if self.peek() == "`":
            m = re.compile(r"`((?:\\.|[^`\\])*)`?", re.S).match(self.s, self.i)
            w.subs.append(Parser(re.sub(r"\\([`$\\])", r"\1", m.group(1))).script())
            self.i = m.end()
        elif self.peek(2) == "$(":
            self.i += 1
            if not (self.peek(2) == "((" and self.arithmetic()):
                self.i = start
                self.nested(w, 2)
                return
        elif self.peek(2) == "${":
            self.i += 2
            m = BRACE_VAR.match(self.s, self.i)
            if m:
                w.names.add(m.group(1))
                self.i = m.end()
            while self.i < len(self.s) and self.peek() != "}":
                c, inner = self.peek(), Word()
                if c in "$`":
                    self.expansion(inner)
                elif c == '"':
                    self.i += 1
                    self.double_quoted(inner, '"')
                else:
                    self.i += 2 if c == "\\" else 1
                w.subs += inner.subs
                w.names |= inner.names
            self.i += 1
        else:
            m = VAR.match(self.s, self.i)
            if m:
                w.names.add(m.group(1))
            self.i = m.end() if m else self.i + 1
        w.text += self.s[start:self.i]


def parse(text):
    return Parser(text).script()


def base(word):
    return word.text.rsplit("/", 1)[-1]


def skip_options(words, with_arg):
    """跳过开头的选项，返回剩下的参数。"""
    i = 0
    while i < len(words) and words[i].text.startswith("-") and len(words[i].text) > 1:
        i += 1
        if words[i - 1].text == "--":
            break
        if words[i - 1].text in with_arg:
            i += 1
    return words[i:]


def unwrap(words):
    """去掉赋值和 sudo、env、timeout 这类前缀，返回真正执行的命令和参数。"""
    while words:
        if ASSIGN.match(words[0].text):
            words = words[1:]
            continue
        name = base(words[0])
        if name not in PREFIXES:
            break
        if name == "command" and len(words) > 1 and re.fullmatch(r"-[pvV]*[vV][pvV]*", words[1].text):
            return []  # command -v 只是查有没有这个命令
        words = skip_options(words[1:], PREFIXES[name])
        if name in ("timeout", "gtimeout"):
            words = words[1:]
    return words


def finds_by_name(words):
    """这条命令是不是在按名字找进程。只按进程号查（ps -p、pgrep -P）的不算。"""
    words = unwrap(words)
    if not words:
        return False
    name, args = base(words[0]), [w.text for w in words[1:]]
    if name == "ps":
        return not any(re.match(r"-p|--pid|--ppid", a) for a in args)
    if name == "pgrep":
        by_id, i = False, 0
        while i < len(args):
            m = re.fullmatch(r"-[A-Za-z]*?([PgsFGUutdMNJ])(.*)", args[i])
            if m:
                by_id = by_id or m.group(1) in "PgsF"
                i += 0 if m.group(2) else 1
            elif not args[i].startswith("-"):
                return True
            i += 1
        return not by_id
    return name == "pidof"


class Guard:
    """按执行顺序看每条命令。stdin：0 没接管道，1 接了管道，2 管道里是按名字找来的进程号。"""

    def __init__(self):
        self.found = set()  # 装着按名字找来的进程号的变量
        self.files = {}  # 这条命令用 heredoc 写出来的文件：文件名 → 正文，后面执行到它时再看正文

    def tainted(self, word):
        return bool(word.names & self.found) or any(self.yields(sub) for sub in word.subs)

    def yields(self, lines):
        """这段命令的输出里会不会有按名字找来的进程号。"""
        return any(self.node_yields(node) for line in lines for node in line)

    def node_yields(self, node):
        if any(self.tainted(w) for _, w in node.redirs):
            return True
        if isinstance(node, Group):
            return self.yields(node.body) or bool(node.header and any(map(self.tainted, node.header.words)))
        return finds_by_name(node.words) or any(map(self.tainted, node.words))

    def mark(self, name, tainted):
        (self.found.add if tainted else self.found.discard)(name)

    def assign(self, word):
        m = ASSIGN.match(word.text)
        if m and not (m.group(0).endswith("+=") and m.group(1) in self.found):
            self.mark(m.group(1), self.tainted(word))
        return m

    def run(self, lines, stdin=0, xargs=False):
        for line in lines:
            feed = stdin
            for node in line:
                self.node(node, feed, xargs)
                feed = 2 if feed == 2 or self.node_yields(node) else 1

    def node(self, node, stdin, xargs):
        for op, w in node.redirs:
            self.subs(w)
            if op.startswith("<"):
                stdin = 2 if self.tainted(w) else 0
        if isinstance(node, Cmd):
            self.remember_file(node)
            self.command(node, stdin, xargs)
            return
        if node.header:
            words = node.header.words
            for w in words:
                self.subs(w)
            if node.kind != "case" and words:
                self.mark(words[0].text, any(map(self.tainted, words[1:])))
        self.run(node.body, stdin, xargs)

    def remember_file(self, cmd):
        body = [w.text for op, w in cmd.redirs if op in ("<<", "<<-")]
        targets = [w for op, w in cmd.redirs if op in (">", ">>", ">|")]
        if cmd.words and base(cmd.words[0]) == "tee":
            targets += skip_options(cmd.words[1:], set())
        for w in targets if body else []:
            self.files[base(w)] = body[-1]

    def run_file(self, word):
        body = self.files.pop(base(word), None)  # 先取出来，脚本调用自己时不会无限循环
        if body is None:
            return
        shebang = re.match(r"#!.*", body)
        if not shebang or re.search(r"\b(?:sh|bash|zsh|dash|ksh)\b", shebang.group()):
            self.run(parse(body))
        self.files[base(word)] = body

    def subs(self, word):
        for sub in word.subs:
            self.run(sub)

    def command(self, cmd, stdin, xargs):
        for w in cmd.words:
            self.subs(w)
        words = unwrap(cmd.words)
        if not words:
            for w in cmd.words:
                if not self.assign(w):
                    break
            return
        self.execute(words, cmd, stdin, xargs)

    def execute(self, words, cmd, stdin, xargs):
        name, args = base(words[0]), words[1:]
        if name in ("pkill", "killall"):
            raise Blocked(BY_NAME)
        if name == "kill":
            if args and (args[0].text in ("-0", "-l", "-L") or [a.text for a in args[:2]] == ["-s", "0"]):
                return  # 只看进程在不在、列信号名
            if xargs:
                raise Blocked(BY_XARGS)
            if any(map(self.tainted, args)):
                raise Blocked(BY_LOOKUP)
        elif name == "xargs":
            rest = unwrap(skip_options(args, XARGS_OPTS))
            if rest:
                self.execute(rest, cmd, 0, xargs or stdin > 0)
        elif name in SHELLS:
            self.shell(args, cmd, stdin, xargs)
        elif name in ("source", "."):
            if args:
                self.run_file(args[0])
        elif name == "eval":
            self.run(parse(" ".join(a.text for a in args)), stdin, xargs)
        elif name == "trap":
            if args:
                self.run(parse(args[0].text))
        elif name in READ_OPTS:
            names = [a.text for a in skip_options(args, READ_OPTS[name])] or ["REPLY", "MAPFILE"]
            for n in names:
                self.mark(n.split("?")[0], stdin == 2)
        elif name in DECLARES:
            for a in args:
                self.assign(a)
        else:
            self.run_file(words[0])

    def shell(self, args, cmd, stdin, xargs):
        for i, a in enumerate(args):
            if not a.text.startswith("-") and (i == 0 or args[i - 1].text != "-o"):
                self.run_file(a)  # 脚本文件名，后面的都是给脚本的参数
                return
            if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", a.text):
                rest = skip_options(args[i + 1:], {"-o"})
                if rest:
                    outer = set(self.found)
                    if any(map(self.tainted, rest[1:])):
                        self.found |= set("123456789@*")
                    self.run(parse(rest[0].text), stdin, xargs)
                    self.found = outer
                return
        if not skip_options(args, {"-o"}) or any(a.text == "-s" for a in args):
            for op, w in cmd.redirs:
                if op in ("<<", "<<-", "<<<"):
                    self.run(parse(w.text))


def main():
    command = json.load(sys.stdin)["tool_input"]["command"]
    try:
        Guard().run(parse(command))
    except Blocked as reason:
        print("kill-guard 挡住了这条命令：%s。\n%s" % (reason, ADVICE), file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
