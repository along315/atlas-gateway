"""P05 任务工作树管理。只运行固定的 Git 与 OpenSSH 操作，提案、源码和审批回执都按数据处理。"""

import argparse
import ast
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import unicodedata


class Refused(ValueError):
    """表示任务或证据未达到放行条件，消息仅用于定位失败步骤。"""


LIMIT = 128 * 1024 * 1024
ROLES = ("architect", "ai-review", "ci", "reviewer")
TOKEN = r"[a-z][a-z0-9-]{0,47}"
ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1",
       "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "",
       "GIT_NO_LAZY_FETCH": "1", "GIT_ATTR_NOSYSTEM": "1", "GIT_NO_REPLACE_OBJECTS": "1",
       "GIT_LITERAL_PATHSPECS": "1", "GIT_OPTIONAL_LOCKS": "0"}


def require(ok: object, reason: str) -> None:
    """校验 ok（任意可判真值的条件），reason 为字符串原因。通过无返回，失败抛 Refused。"""
    if not ok:
        raise Refused(reason)


def encoded(value: object) -> bytes:
    """把可序列化对象 value 转为固定排序的 UTF-8 字节，非法数值抛 ValueError，类型不符抛 TypeError。"""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":")).encode() + b"\n"


def digest(value: bytes) -> str:
    """计算字节串 value 的 SHA-256 十六进制摘要并返回字符串，类型不符抛 TypeError。"""
    return hashlib.sha256(value).hexdigest()


def read(path: Path, limit: int = 65536) -> bytes:
    """读取普通文件 path（Path），上限 limit 为字节整数。返回原始字节，异常文件抛 Refused 或 OSError。"""
    # 禁止链接和管道，避免把任务目录之外的私密文件或阻塞设备当成验收输入。
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= limit, "文件类型或大小不合规")
        data = stream.read(limit + 1)
        require(len(data) == info.st_size, "读取期间文件发生变化")
        return data


def unique(pairs: list[tuple[str, object]]) -> dict:
    """从键值对列表 pairs 构造字典，遇到重复键抛 Refused，防止不同解析器对同一提案理解不一致。"""
    result = dict(pairs)
    require(len(result) == len(pairs), "JSON 存在重复字段")
    return result


def decode(data: bytes) -> object:
    """将 UTF-8 字节 data 解为严格 JSON 对象，非法编码、重复键或非有限数抛 ValueError。"""
    value = json.loads(data.decode("utf-8"), object_pairs_hook=unique)
    encoded(value)
    return value


def git(root: Path, *args: str, data: bytes = b"", extra: dict | None = None) -> bytes:
    """在 root 路径执行内部固定的 Git 参数 args，data 为输入字节，extra 为私有索引环境字典。返回输出字节，失败抛 Refused、OSError 或 TimeoutExpired。"""
    # 外部环境可能注入仓库路径、远端访问、分页器或钩子，故使用独立环境且不拼接命令行。
    command = ["/usr/bin/git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
               "-c", "core.untrackedCache=false", "-c", "core.autocrlf=false", "-c", "core.filemode=true",
               "-c", "core.attributesFile=/dev/null", "-c", "core.quotePath=false", *args]
    proc = subprocess.run(command, cwd=root, input=data, capture_output=True, timeout=90,
                          env=ENV | (extra or {}), check=False)
    require(proc.returncode == 0, f"Git {args[0]} 失败，退出码 {proc.returncode}，请保留现场核对")
    return proc.stdout


def normal(name: str) -> str:
    """校验相对文件名 name（字符串），返回大小写折叠后的冲突键。越界、通配符或不规范路径抛 Refused。"""
    require(isinstance(name, str) and 0 < len(name) <= 300 and unicodedata.normalize("NFC", name) == name,
            "文件名无效")
    parts = name.split("/")
    require(all(p not in ("", ".", "..") and p.casefold() != ".git" and not p.endswith((" ", "."))
                for p in parts) and not re.search(r'[\x00-\x1f\x7f:*?\[\]\\<>|"]', name), "路径不明确或越界")
    return name.casefold()


def overlaps(left: list[str], right: list[str]) -> bool:
    """判断两个相对路径字符串列表 left、right 是否相同或互为父子，返回布尔值，非法路径抛 Refused。"""
    return any(a == b or a.startswith(b + "/") or b.startswith(a + "/")
               for a in map(normal, left) for b in map(normal, right))


def proposal(spec: dict) -> None:
    """核查提案字典 spec 的严格字段、路径与行数边界。无返回，非法提案抛 Refused。"""
    required = {"task", "owner", "base", "goal", "architecture", "acceptance", "rollback",
                "files", "interfaces", "max_lines", "checks"}
    require(isinstance(spec, dict) and set(spec) == required, "提案字段不完整或包含未允许字段")
    for key in ("task", "owner"):
        require(isinstance(spec[key], str) and re.fullmatch(TOKEN, spec[key]), "任务或负责人标识无效")
    for key in ("goal", "architecture", "acceptance", "rollback"):
        require(isinstance(spec[key], str) and 1 <= len(spec[key].strip()) <= 1200, "缺少提案说明")
    require(isinstance(spec["base"], str) and re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", spec["base"]),
            "请固定完整基线提交")
    require(type(spec["max_lines"]) is int and 1 <= spec["max_lines"] <= 1500, "变更行数预算无效")
    for key in ("files", "interfaces"):
        paths = spec[key]
        require(isinstance(paths, list) and 1 <= len(paths) <= 32, "必须列出 1 至 32 个确切文件和接口")
        for index, path in enumerate(paths):
            normal(path)
            require(not overlaps([path], paths[:index]), "清单内路径冲突")
    require(not overlaps(spec["files"], spec["interfaces"]), "禁止修改冻结接口")
    require(isinstance(spec["checks"], list) and len(spec["checks"]) <= 64, "验收断言数量无效")
    for case in spec["checks"]:
        require(isinstance(case, dict) and set(case) == {"file", "keys", "expected"}
                and case["file"] in spec["files"] and case["file"].endswith(".json")
                and isinstance(case["keys"], list) and 1 <= len(case["keys"]) <= 12
                and all(isinstance(key, str) and key for key in case["keys"]), "只支持有界 JSON 值断言")


def baseline(root: Path, base: str) -> dict:
    """检查 root（Path）当前提交与 base（完整提交字符串），返回路径到模式与对象号的字典。基线漂移或特殊文件抛 Refused，Git 错误向上传递。"""
    require(git(root, "rev-parse", "--verify", "HEAD").decode().strip() == base, "基线提交已变化")
    listing = git(root, "ls-tree", "-rz", "--long", "--full-tree", base)
    files = {}
    seen = set()
    total = 0
    for row in listing.rstrip(b"\0").split(b"\0"):
        meta, raw = row.split(b"\t", 1)
        mode, kind, oid, size = meta.decode().split()
        path = raw.decode()
        key = normal(path)
        require(mode in ("100644", "100755") and kind == "blob" and key not in seen, "基线含链接、子模块或大小写别名")
        # 建树后再限额已无法避免一次超大检出占满磁盘，先按全部对象的实际展开大小核算。
        total += int(size)
        require(total <= LIMIT, "基线容量超限")
        seen.add(key)
        files[path] = (mode, oid)
    require(0 < len(files) <= 20000, "基线文件数越界")
    return files


def independent(item: dict, tasks: dict, base_files: dict) -> None:
    """按任务记录 item、总账 tasks 和基线清单 base_files 三个字典执行并行前检查。无返回，冲突抛 Refused。"""
    spec = item["spec"]
    require(all(path in base_files for path in spec["interfaces"]), "冻结接口必须存在于基线")
    # 新文件也要检查父子路径，避免用目录替换其他任务已锁定的文件。
    for path in spec["files"]:
        if path not in base_files:
            require(not overlaps([path], list(base_files)), "新增路径与基线文件冲突")
    for other in tasks.values():
        peer = other["spec"]
        if peer["task"] == spec["task"] or other["phase"] == "closed":
            continue
        require(peer["base"] == spec["base"], "活跃任务基线不同")
        require(not overlaps(spec["files"], peer["files"]), "并行任务写入范围冲突")
        require(not overlaps(spec["files"], peer["interfaces"]) and
                not overlaps(spec["interfaces"], peer["files"]), "并行任务与冻结接口冲突")


def inspect_python(data: bytes) -> None:
    """以 AST 静态初审 Python 源码字节 data。无返回，语法错误抛 SyntaxError，初审失败抛 Refused。"""
    for node in ast.walk(ast.parse(data.decode("utf-8"))):
        if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef, ast.ClassDef)):
            require(re.search("[一-龥]", ast.get_docstring(node) or ""), "缺少中文文档注释")
        if isinstance(node, ast.ImportFrom):
            require(node.level < 2 and not (node.module or "").startswith("projects"), "禁止跨仓导入")
        if isinstance(node, ast.Import):
            require(not any(alias.name.split(".")[0] == "projects" for alias in node.names), "禁止跨仓导入")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            require(node.func.id not in {"print", "exec", "eval", "breakpoint"}, "含调试或动态执行调用")


def review(spec: dict, changed: dict) -> None:
    """依据 spec 提案字典初审 changed 文件字节映射并求值声明式断言。无返回，违规抛 Refused 或解析异常。"""
    require(set(changed) == set(spec["files"]), "实际变更与逐文件提案不一致")
    values = {}
    for name, data in changed.items():
        text = data.decode("utf-8")
        require("\0" not in text and len(data) <= 1024 * 1024, "拒绝二进制或超出上限的文件")
        if name.endswith(".py"):
            inspect_python(data)
        if name.endswith(".json"):
            values[name] = decode(data)
    for case in spec["checks"]:
        value = values[case["file"]]
        for key in case["keys"]:
            require(isinstance(value, dict) and key in value, "JSON 验收路径缺失")
            value = value[key]
        # JSON 的 false 与数字 0 在 Python 中相等，必须连同类型一起规范化比对。
        require(encoded(value) == encoded(case["expected"]), "JSON 业务断言不符")


def matches(data: bytes, oid: str) -> bool:
    """按 Git 对象格式核对 data 文件字节和 oid 对象号字符串，返回布尔值，算法不可用抛 ValueError。"""
    # Git 原始对象号包含类型及字节长度，不能直接用普通文件摘要比较。
    algorithm = "sha1" if len(oid) == 40 else "sha256"
    return hashlib.new(algorithm, f"blob {len(data)}\0".encode() + data).hexdigest() == oid


def stable(root: Path, spec: dict, files: dict, tasks: dict, parallel: bool) -> None:
    """检查主仓 root 及并行任务，spec、files 和 tasks 为提案、基线及总账字典，parallel 布尔值控制是否扫描其他工作树。无返回，漂移抛 Refused 或 OSError。"""
    # 只看提交号会漏掉主检出尚未提交的接口修改，暂存区与磁盘都必须符合签约版本。
    git(root, "diff", "--cached", "--quiet", "--no-ext-diff", "--no-textconv", spec["base"], "--", *spec["interfaces"])
    for name in spec["interfaces"]:
        path = root / name
        mode, oid = files[name]
        require(path.resolve() == path and matches(read(path, LIMIT), oid)
                and bool(path.stat().st_mode & stat.S_IXUSR) == (mode == "100755"), "主检出冻结接口变化")
    if parallel:
        for peer in tasks.values():
            if peer["phase"] in ("applied", "verified", "archived") and peer["spec"]["task"] != spec["task"]:
                # 同伴的实现可以尚未完成，但未声明的越界改动或接口修改必须阻止新增并行任务。
                tree = bound_tree(root, peer)
                snapshot(tree, files, peer["spec"])


def snapshot(tree: Path, files: dict, spec: dict) -> dict:
    """扫描 tree 工作树目录，按基线 files 和提案 spec 字典返回真实改动字节映射。删除、越界或特殊文件抛 Refused 或 OSError。"""
    pending = [tree]
    seen = set()
    changed = {}
    size = 0
    entries = 0
    # 文件系统与 Git 对象逐一比较，防止忽略规则、假定未变标志或未跟踪文件掩盖改动。
    while pending:
        folder = pending.pop()
        for path in folder.iterdir():
            entries += 1
            require(entries <= 40000, "工作树目录项目数超限")
            if path == tree / ".git":
                continue
            name = path.relative_to(tree).as_posix()
            normal(name)
            mode = path.lstat().st_mode
            if stat.S_ISDIR(mode):
                pending.append(path)
                continue
            require(stat.S_ISREG(mode), "工作树含链接或特殊文件")
            seen.add(name)
            data = read(path, LIMIT - size)
            size += len(data)
            if name in files:
                expected_mode, oid = files[name]
                require(expected_mode == ("100755" if mode & stat.S_IXUSR else "100644"), "禁止更改执行位")
                if matches(data, oid):
                    continue
            else:
                require(not mode & stat.S_IXUSR, "不允许新增可执行文件")
            require(name not in spec["interfaces"], "冻结接口发生变化")
            require(name in spec["files"], "发现提案外文件变更")
            changed[name] = data
    require(set(files).issubset(seen), "禁止删除基线文件")
    return changed


def compare(root: Path, spec: dict, files: dict, changed: dict) -> tuple[dict, bytes]:
    """从 root 基线、spec 提案、files 清单与 changed 文件字节映射生成差异。返回证据字典和补丁字节，越限或 Git 失败抛 Refused，临时目录错误抛 OSError。"""
    # 独立索引和临时对象库能把新增文件纳入真实 Git diff，同时不碰任何成员的暂存区。
    with tempfile.TemporaryDirectory(prefix="atlas-diff-") as temp:
        objects = Path(temp) / "objects"
        objects.mkdir()
        env = {"GIT_INDEX_FILE": str(Path(temp) / "index"), "GIT_OBJECT_DIRECTORY": str(objects),
               "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(root / ".git/objects")}
        git(root, "read-tree", spec["base"], extra=env)
        for name, data in sorted(changed.items()):
            mode = files[name][0] if name in files else "100644"
            oid = git(root, "hash-object", "-w", "--stdin", data=data, extra=env).decode().strip()
            git(root, "update-index", "--add", "--cacheinfo", mode, oid, name, extra=env)
        flags = ["diff", "--cached", "--no-ext-diff", "--no-textconv", "--no-renames", "--no-color", "--text"]
        git(root, *flags, "--check", spec["base"], "--", extra=env)
        raw = git(root, *flags, "--numstat", "-z", spec["base"], "--", extra=env)
        stats = {}
        for line in raw.rstrip(b"\0").split(b"\0"):
            added, removed, name = line.decode().split("\t", 2)
            stats[name] = {"added": int(added), "removed": int(removed), "sha256": digest(changed[name])}
        count = sum(s["added"] + s["removed"] for s in stats.values())
        require(set(stats) == set(changed) and 0 < count <= spec["max_lines"], "Git 文件集或变更行数超限")
        patch = git(root, *flags, "--full-index", spec["base"], "--", extra=env)
        return {"files": stats, "lines": count, "diff_sha256": digest(patch),
                "assertions": len(spec["checks"]), "spec_sha256": digest(encoded(spec))}, patch


def packet(item: dict, role: str) -> bytes:
    """从任务字典 item 和角色字符串 role 生成签名原文，返回 UTF-8 字节。阶段错误抛 Refused。"""
    require(role in ROLES, "审批角色无效")
    content = {"schema": 1, "role": role, "spec": item["spec"], "interfaces": item["interfaces"],
               "repo": item["repo"], "rehearsal": item["rehearsal"]}
    if role != "architect":
        require(item["phase"] == "archived", "先完成机器归档")
        content["verification"] = item["verification"]
    if role == "reviewer":
        require(set(item.get("review_inputs", {})) == {"ai-review", "ci"}, "终审前缺少自动回执")
        content["review_inputs"] = item["review_inputs"]
    return encoded(content)


def approve(store: Path, item: dict, role: str, signature: bytes) -> str:
    """用受控目录 store、任务字典 item、角色字符串 role 及签名字节 signature 核验回执，返回身份字符串。无信任配置、签名错误或系统异常抛 Refused、OSError 或 TimeoutExpired。"""
    require(not item["rehearsal"], "演练任务禁止获得正式签收")
    trust = decode(read(store / "trust.json"))
    require(isinstance(trust, dict) and set(trust) == set(ROLES), "审批信任表不完整")
    names = {item["spec"]["owner"]}
    keys = set()
    for record in trust.values():
        require(isinstance(record, dict) and set(record) == {"identity", "key"}, "审批身份格式错误")
        name, key = record["identity"], record["key"]
        require(isinstance(name, str) and re.fullmatch(TOKEN, name) and name not in names, "审批身份重复或作者自审")
        require(isinstance(key, str) and re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]{68}", key)
                and key not in keys, "公钥重复或无效")
        names.add(name)
        keys.add(key)
    account = trust[role]["identity"]
    with tempfile.TemporaryDirectory(prefix="atlas-receipt-") as directory:
        signers, receipt = Path(directory) / "allowed", Path(directory) / "receipt"
        signers.write_text(f"{account} {trust[role]['key']}\n", encoding="ascii")
        receipt.write_bytes(signature)
        result = subprocess.run(["/usr/bin/ssh-keygen", "-Y", "verify", "-f", str(signers), "-I", account,
                                 "-n", "atlas-worktrees-v1", "-s", str(receipt)],
                                input=packet(item, role), capture_output=True, timeout=10, env=ENV, check=False)
        require(result.returncode == 0, f"{role} 回执无法验证")
    return account


def review_inputs(store: Path, item: dict, directory: Path | None) -> tuple[dict, dict]:
    """按信任库 store、任务字典 item 和回执目录 directory 复验架构与机器签名。返回身份及回执字典，并将摘要绑定终审原文。缺证抛 Refused，文件异常抛 OSError。"""
    require(directory is not None, "终审前请提供 AI 初审与 CI 的自动回执")
    require(not item["rehearsal"], "演练不得放行")
    signers = {"architect": approve(store, item, "architect", item["spec_signature"].encode())}
    receipts = {}
    for role in ("ai-review", "ci"):
        signature = read(directory / f"{role}.sig", 4096)
        signers[role] = approve(store, item, role, signature)
        receipts[role] = signature.decode("ascii")
    # 终审必须针对本次自动初审和回归凭据，替换同一补丁的任一签名都要求重新签收。
    item["review_inputs"] = {role: digest(raw.encode()) for role, raw in receipts.items()}
    return signers, receipts


def protect(root: Path) -> Path:
    """确认 root 为可信主检出路径并准备私有总账，返回总账 Path，布局异常或不安全配置抛 Refused 或 OSError。"""
    metadata = root / ".git"
    require(root.is_dir() and metadata.is_dir() and not metadata.is_symlink()
            and ":" not in str(root) and "\n" not in str(root), "须指定独立主仓根目录")
    # 仓级过滤器会在检出阶段执行程序，不能只禁用钩子或只检查传入的命令参数。
    keys = git(root, "config", "--name-only", "--list", "--includes", "-z").decode().lower().split("\0")
    blocked = ("filter.", "include.", "includeif.", "core.worktree", "core.sparsecheckout",
               "extensions.worktreeconfig", "extensions.partialclone", "core.alternaterefscommand")
    require(not any(key.startswith(blocked) or key.endswith(".promisor") for key in keys),
            "不支持外部过滤器、配置包含、稀疏检出或按需拉取")
    require(Path(git(root, "rev-parse", "--show-toplevel").decode().strip()) == root, "仓库根目录不一致")
    store = metadata / "atlas-worktrees"
    store.mkdir(exist_ok=True, mode=0o700)
    info = store.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and info.st_mode & 0o077 == 0,
            "总账目录须由当前用户独占")
    return store


def destination(root: Path, task: str) -> Path:
    """由主仓路径 root 和任务标识 task 字符串确定同级工作树，返回 Path，标识异常抛 Refused。"""
    require(re.fullmatch(TOKEN, task), "任务编号无效")
    return root.parent / f"{root.name}--{task}"


def bound_tree(root: Path, item: dict) -> Path:
    """核对主仓 root 与任务字典 item 的双向登记，返回分离工作树路径，基线漂移或目录异常抛 Refused 或 OSError。"""
    spec = item["spec"]
    tree = destination(root, spec["task"])
    require(tree.is_dir() and not tree.is_symlink(), "工作树已移动或被替换")
    admin = root / ".git/worktrees" / item["admin"]
    require(admin.parent == root / ".git/worktrees" and admin.resolve() == admin and admin.is_dir(),
            "工作树管理目录无效")
    require(read(tree / ".git") == f"gitdir: {admin}\n".encode() and
            read(admin / "gitdir").decode().strip() == str(tree / ".git")
            and read(admin / "commondir").strip() == b"../..", "工作树不属于当前任务")
    require(read(admin / "HEAD").decode().strip() == spec["base"], "工作树必须保持分离且基线不变")
    git(tree, "diff", "--cached", "--quiet", "--no-ext-diff", "--no-textconv", spec["base"], "--")
    return tree


def verify_tree(root: Path, item: dict, files: dict) -> tuple[dict, bytes]:
    """核对 root 主仓、item 任务记录和 files 基线清单，返回证据字典及差异字节，目录替换或检查失败抛 Refused 或 OSError。"""
    spec = item["spec"]
    tree = bound_tree(root, item)
    changed = snapshot(tree, files, spec)
    review(spec, changed)
    evidence, patch = compare(root, spec, files, changed)
    # 评审期间编辑会使证据失效，归档与放行也从磁盘重新计算同一差异。
    require(snapshot(tree, files, spec) == changed, "核对期间工作树被修改")
    bound_tree(root, item)
    stable(root, spec, files, {}, False)
    require(git(root, "rev-parse", "HEAD").decode().strip() == spec["base"], "核对期间基线已变化")
    return evidence, patch


def persist(store: Path, tasks: dict) -> None:
    """在私有目录 store 原子保存任务字典 tasks。无返回，超过容量抛 Refused，磁盘故障抛 OSError。"""
    raw = encoded(tasks)
    require(len(raw) <= 16 * 1024 * 1024, "总账已达上限，请由管理员归档")
    with tempfile.NamedTemporaryFile(dir=store, delete=False) as draft:
        draft.write(raw)
        draft.flush()
        os.fsync(draft.fileno())
    os.replace(draft.name, store / "tasks.json")
    fd = os.open(store, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def execute(root: Path, store: Path, args: argparse.Namespace) -> bytes:
    """在已锁定的主仓 root 与总账目录 store 处理命令参数 args，返回 JSON 或补丁字节。阶段、签名及范围异常抛 Refused，系统和解析异常向上传递。"""
    ledger = store / "tasks.json"
    tasks = decode(read(ledger, 16 * 1024 * 1024)) if os.path.lexists(ledger) else {}
    require(isinstance(tasks, dict), "总账格式错误")
    for name, record in tasks.items():
        proposal(record["spec"])
        require(name == record["spec"]["task"] and record["repo"] == str(root), "任务记录与主仓不匹配")
    op = args.action
    if op == "propose":
        spec = decode(read(args.plan))
        proposal(spec)
        name = spec["task"]
        require(name not in tasks, "任务编号已使用")
        files = baseline(root, spec["base"])
        item = {"spec": spec, "repo": str(root), "phase": "proposed", "rehearsal": args.rehearsal, "events": []}
        independent(item, tasks, files)
        stable(root, spec, files, tasks, False)
        item["interfaces"] = {path: files[path][1] for path in spec["interfaces"]}
        tasks[name] = item
    else:
        name = args.task
        require(name in tasks, "未找到任务")
        item = tasks[name]
        spec = item["spec"]
        if op == "status":
            return encoded(item)
        require(item["phase"] != "closed", "任务已关闭")
        tree = destination(root, name)
        if op == "close":
            # 工具永远不删除工作树。只有用户移除并解除 Git 登记之后才可释放所有权。
            rows = git(root, "worktree", "list", "--porcelain", "-z").split(b"\0")
            require(b"worktree " + os.fsencode(tree) not in rows, "不能释放现存或仍登记的工作树")
            if "admin" in item:
                require(not os.path.lexists(tree), "不能释放现存的工作树")
                require(not os.path.lexists(root / ".git/worktrees" / item["admin"]), "原工作树仍有登记")
            item["phase"] = "closed"
        else:
            files = baseline(root, spec["base"])
            independent(item, tasks, files)
            stable(root, spec, files, tasks, op == "apply")
            require(item["interfaces"] == {path: files[path][1] for path in spec["interfaces"]}, "冻结接口基线变化")
            if op == "packet":
                if args.role != "architect":
                    require(item["phase"] == "archived", "先完成机器归档")
                    evidence, _ = verify_tree(root, item, files)
                    require(evidence == item["verification"], "归档差异已变化，请重新核验")
                    if args.role == "reviewer":
                        review_inputs(store, item, args.receipts)
                return packet(item, args.role)
            if op == "apply":
                require(item["phase"] == "proposed", "仅可实施新提案")
                if not item["rehearsal"]:
                    require(args.signature is not None, "正式实施前须有人审规格与架构的签名")
                    signature = read(args.signature, 4096)
                    item["architect"] = approve(store, item, "architect", signature)
                    item["spec_signature"] = signature.decode("ascii")
                require(not os.path.lexists(tree), "拒绝使用已存在的路径")
                # 主动独占空目录，Git 失败时保留现场，绝不递归清理或强制覆盖。
                tree.mkdir(mode=0o700)
                git(root, "worktree", "add", "--detach", "--", str(tree), spec["base"])
                admin = Path(git(tree, "rev-parse", "--absolute-git-dir").decode().strip())
                require(admin.parent == root / ".git/worktrees", "管理目录不属于主仓")
                item.update(phase="applied", admin=admin.name, tree=str(tree))
            else:
                require(item["phase"] in ("applied", "verified", "archived"), "请先创建任务工作树")
                evidence, patch = verify_tree(root, item, files)
                if op == "diff":
                    return patch
                if op == "verify":
                    require(item["phase"] != "archived", "归档证据不可覆盖")
                    item.update(phase="verified", verification=evidence)
                else:
                    require(evidence == item.get("verification"), "请先验证当前差异，变更后必须重新核验")
                    if op == "archive":
                        require(item["phase"] == "verified", "只有已验证任务可归档")
                        item.update(phase="archived", human_gate="pending")
                    elif op == "gate":
                        require(item["phase"] == "archived" and not item["rehearsal"], "机器归档不等于人工签收，演练不得放行")
                        signers, receipts = review_inputs(store, item, args.receipts)
                        signature = read(args.receipts / "reviewer.sig", 4096)
                        signers["reviewer"] = approve(store, item, "reviewer", signature)
                        receipts["reviewer"] = signature.decode("ascii")
                        require(verify_tree(root, item, files)[0] == evidence, "签收过程中差异变化")
                        item.update(human_gate="signed", signers=signers, receipts=receipts)
                    else:
                        raise Refused("不支持的操作")
    item["events"].append({"action": op, "utc": dt.datetime.now(dt.timezone.utc).isoformat(),
                           "digest": item.get("verification", {}).get("diff_sha256")})
    persist(store, tasks)
    return encoded(item)


def main() -> int:
    """无参数，从命令行读取主仓和动作，返回整数退出码 0 或 2。参数错误触发 SystemExit，业务拒绝及系统错误转为安全摘要。"""
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--repo", required=True, type=Path)
    subs = parser.add_subparsers(dest="action", required=True)
    propose = subs.add_parser("propose", allow_abbrev=False)
    propose.add_argument("plan", type=Path)
    propose.add_argument("--rehearsal", action="store_true")
    for action in ("apply", "verify", "archive", "gate", "diff", "packet", "status", "close"):
        command = subs.add_parser(action, allow_abbrev=False)
        command.add_argument("task")
        if action == "apply":
            command.add_argument("--signature", type=Path)
        if action == "gate":
            command.add_argument("--receipts", type=Path, required=True)
        if action == "packet":
            command.add_argument("--role", required=True, choices=ROLES)
            command.add_argument("--receipts", type=Path)
    args = parser.parse_args()
    try:
        root = args.repo.resolve(strict=True)
        store = protect(root)
        lock = os.open(store, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            # 锁住稳定的目录而非会被原子替换的清单文件，确保多进程检查与登记不可分割。
            fcntl.flock(lock, fcntl.LOCK_EX)
            output = execute(root, store, args)
        finally:
            os.close(lock)
        sys.stdout.buffer.write(output)
        return 0
    except Refused as exc:
        sys.stderr.write(f"拒绝：{exc}\n")
    except (OSError, ValueError, SyntaxError, RecursionError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        sys.stderr.write(f"拒绝：输入、工作树或受信工具异常（{type(exc).__name__}）\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
