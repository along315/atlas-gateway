"""完全独立的 P05 合成 Git 验收。只操作本次创建的临时目录，不读取当前项目的真实 Git 历史。"""

import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


TOOL = Path(__file__).resolve().with_name("worktrees.py")
ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1",
       "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": ""}


def local(root: Path, *args: str, data: bytes = b"") -> bytes:
    """在合成目录 root 中运行固定 Git 参数字符串 args，data 为输入字节。返回输出字节，失败抛 CalledProcessError 或 TimeoutExpired。"""
    return subprocess.run(["/usr/bin/git", "-c", "core.hooksPath=/dev/null", *args],
                          cwd=root, env=ENV, input=data, capture_output=True, timeout=15, check=True).stdout


def fixture(root: Path) -> str:
    """在空目录 root（Path）载入确定的合成仓库对象，返回分离基线的完整编号，目录或 Git 异常向上传递。"""
    root.mkdir()
    local(root, "init", "-q", "--template=")
    entries = []
    for path, data in ((".gitignore", b"ignored.txt\n"), ("contract.json", b'{"version":1}\n'),
                       ("policy.json", b'{"seed_demo":true}\n'), ("notes.md", b"baseline\n")):
        blob = local(root, "hash-object", "-w", "--stdin", data=data).strip()
        entries.append(b"100644 blob " + blob + b"\t" + path.encode() + b"\n")
    tree = local(root, "mktree", data=b"".join(entries)).strip()
    # 工作树必须指向已存在的提交对象。这里只装入一个固定测试对象，不模拟团队提交或创建任何分支。
    who = b"fixture <fixture@example.invalid> 946684800 +0000\n"
    raw = b"tree " + tree + b"\nauthor " + who + b"committer " + who + b"\nsynthetic baseline only\n"
    base = local(root, "hash-object", "-w", "-t", "commit", "--stdin", data=raw).decode().strip()
    local(root, "update-ref", "--no-deref", "HEAD", base)
    local(root, "read-tree", "-u", "--reset", "HEAD")
    return base


class Tasks(unittest.TestCase):
    """在每例独占的临时仓库中验证任务生命周期、真实差异、审批和失败保护。"""

    def setUp(self) -> None:
        """无参初始化全新隔离仓及工具输入，无返回，临时目录或合成仓加载失败抛系统或子进程异常。"""
        directory = tempfile.TemporaryDirectory(prefix="atlas-worktree-fixture-")
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name).resolve()
        self.root = self.home / "synthetic"
        self.base = fixture(self.root)
        self.tree = self.home / "synthetic--policy"
        self.plan = self.make_plan("policy")

    def make_plan(self, task: str, **override: object) -> Path:
        """按字符串 task 和字段覆盖字典 override 写合成提案，返回 Path，序列化或写入失败抛 TypeError 或 OSError。"""
        spec = {"task": task, "owner": "operator", "base": self.base, "goal": "生产禁用首访样例",
                "architecture": "仅修改读取侧默认策略，保持接口不变", "acceptance": "样例开关必须为布尔假",
                "rollback": "保留旧指针并关闭异常入口", "files": ["policy.json"], "interfaces": ["contract.json"],
                "max_lines": 8, "checks": [{"file": "policy.json", "keys": ["seed_demo"], "expected": False}]}
        spec.update(override)
        path = self.home / (task + ".json")
        path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
        return path

    def call(self, *args: object, error: str | None = None, env: dict | None = None) -> bytes:
        """在隔离进程运行参数 args，error 为预期拒绝字符串，env 为额外环境字典。返回标准输出字节，结果不符抛 AssertionError，超时抛 TimeoutExpired。"""
        proc = subprocess.run([sys.executable, "-I", "-B", str(TOOL), "--repo", str(self.root), *map(str, args)],
                              cwd=self.home, capture_output=True, env=ENV | {"TMPDIR": str(self.home)} | (env or {}),
                              timeout=20, check=False)
        self.assertEqual(proc.returncode, 2 if error else 0, proc.stderr.decode())
        if error:
            self.assertIn(error, proc.stderr.decode())
        return proc.stdout

    def start(self) -> None:
        """无参申请并创建默认演练任务，无返回，流程异常抛 AssertionError 或子进程异常。"""
        self.call("propose", self.plan, "--rehearsal")
        self.call("apply", "policy")

    def implement(self) -> None:
        """无参修改合成策略的真实文件，无返回，写入失败抛 OSError。"""
        (self.tree / "policy.json").write_bytes(b'{"seed_demo":false}\n')

    def test_lifecycle(self) -> None:
        """无参验证两任务并行、真实补丁、证据归档和人工拒绝，无返回，任何差异不符抛 AssertionError。"""
        self.start()
        notes = self.make_plan("manual", files=["notes.md"], checks=[], acceptance="补充使用说明")
        self.call("propose", notes, "--rehearsal")
        self.call("apply", "manual")
        other = self.home / "synthetic--manual"
        self.assertEqual(local(self.root, "worktree", "list", "--porcelain").count(b"detached"), 3)
        self.implement()
        (other / "notes.md").write_text("说明已更新\n", encoding="utf-8")
        self.assertEqual((self.tree / "notes.md").read_bytes(), b"baseline\n")
        self.assertEqual((other / "policy.json").read_bytes(), b'{"seed_demo":true}\n')
        self.call("verify", "manual")
        original = local(self.tree, "diff", "--full-index", "HEAD", "--")
        self.assertIn(b'+{"seed_demo":false}', original)
        self.assertEqual(original, self.call("diff", "policy"))
        proof = json.loads(self.call("verify", "policy"))["verification"]
        self.assertEqual(proof["diff_sha256"], hashlib.sha256(original).hexdigest())
        self.assertEqual((proof["lines"], proof["assertions"]), (2, 1))
        item = json.loads(self.call("archive", "policy"))
        self.assertEqual([step["action"] for step in item["events"]], ["propose", "apply", "verify", "archive"])
        self.assertEqual(item["human_gate"], "pending")
        self.call("gate", "policy", "--receipts", self.home, error="演练不得放行")
        self.assertEqual(self.call("status", "policy"), json.dumps(item, ensure_ascii=False, sort_keys=True,
                                                                  separators=(",", ":")).encode() + b"\n")
        self.assertEqual(local(self.root, "status", "--porcelain"), b"")
        self.assertEqual(local(self.tree, "diff", "--cached"), b"")
        self.assertEqual(local(self.root, "for-each-ref", "refs/heads"), b"")
        sys.stdout.write(json.dumps({"base": self.base, "detached": 3, "verification": proof,
                                     "human_gate": item["human_gate"]}, sort_keys=True) + "\n")

    def test_additions_and_index(self) -> None:
        """无参核对新增文件进入 Git 差异且原索引未变，无返回，条件不符抛 AssertionError。"""
        spec = self.make_plan("policy", files=["policy.json", "lib/read.py"])
        self.call("propose", spec, "--rehearsal")
        self.call("apply", "policy")
        self.implement()
        (self.tree / "lib").mkdir()
        py = self.tree / "lib/read.py"
        py.write_text('def read():\n    """无参读取合成开关，返回布尔值，无异常。"""\n    return False\n', encoding="utf-8")
        self.assertIn(b"new file mode 100644", self.call("diff", "policy"))
        self.assertEqual(json.loads(self.call("verify", "policy"))["verification"]["lines"], 5)
        self.assertEqual(local(self.tree, "ls-files", "--others"), b"lib/read.py\n")
        self.assertEqual(local(self.tree, "diff", "--cached"), b"")

    def test_formal_review_before_apply(self) -> None:
        """无参验证正式提案缺独立签收时不创建工作树，无返回，允许误放行时抛 AssertionError。"""
        self.call("propose", self.plan)
        self.call("apply", "policy", error="人审规格")
        packet = json.loads(self.call("packet", "policy", "--role", "architect"))
        self.assertEqual(packet["spec"]["base"], self.base)
        self.assertFalse(packet["rehearsal"])
        self.call("packet", "policy", "--role", "reviewer", error="先完成机器归档")
        self.call("apply", "policy", "--signature", self.plan, error="FileNotFoundError")
        self.assertFalse(self.tree.exists())
        self.assertEqual(json.loads(self.call("status", "policy"))["phase"], "proposed")

    def test_parallel_reservation(self) -> None:
        """无参并发争用同一文件，断言只有一个提案成功，无返回，结果错误抛 AssertionError。"""
        second = self.make_plan("parallel")
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(subprocess.run, [sys.executable, "-I", "-B", str(TOOL), "--repo", str(self.root),
                                                "propose", str(path), "--rehearsal"],
                                env=ENV, cwd=self.home, capture_output=True, timeout=20) for path in (self.plan, second)]
        results = [future.result() for future in jobs]
        self.assertEqual(sorted(result.returncode for result in results), [0, 2])
        self.assertIn("写入范围冲突", b"".join(result.stderr for result in results).decode())
        self.assertEqual(len(json.loads((self.root / ".git/atlas-worktrees/tasks.json").read_bytes())), 1)

    def test_frozen_interfaces_and_aliases(self) -> None:
        """无参覆盖接口冲突、父子路径、大小写、通配符及不明字段，无返回，意外放行抛 AssertionError。"""
        self.call("propose", self.plan, "--rehearsal")
        for fields in ({"files": ["contract.json"], "interfaces": ["notes.md"]},
                       {"files": ["notes.md"], "interfaces": ["policy.json"]},
                       {"interfaces": ["missing.schema"]}, {"files": ["policy.json/sub"]},
                       {"files": ["POLICY.JSON"]}, {"files": ["../outside"]}, {"files": ["/absolute"]},
                       {"files": ["*.json"]}, {"files": [".Git/config"]}, {"files": ["a//b"]},
                       {"files": ["a", "a/b"]}, {"files": ["a", "A"]}, {"max_lines": True},
                       {"max_lines": 1501}, {"verify": ["sh", "-c", "exit 0"]}):
            with self.subTest(fields=fields):
                options = {"files": ["other.json"], "checks": []} | fields
                self.call("propose", self.make_plan("conflict", **options), "--rehearsal", error="拒绝")
        self.call("close", "policy")
        self.call("propose", self.make_plan("new-policy"), "--rehearsal")

    def test_outside_changes_and_links(self) -> None:
        """无参对未跟踪、忽略、链接、删除、接口及执行位逐个变异并复验，无返回，异常放行抛 AssertionError。"""
        self.start()
        self.implement()
        for name in ("ignored.txt", "unexpected.txt", "contract.json", "notes.md"):
            path = self.tree / name
            old = path.read_bytes() if path.exists() else None
            path.write_bytes(b"unexpected\n")
            self.call("verify", "policy", error="拒绝")
            if old is None:
                path.unlink()
            else:
                path.write_bytes(old)
        path = self.tree / "notes.md"
        path.unlink()
        self.call("verify", "policy", error="删除")
        path.symlink_to(self.root / "notes.md")
        self.call("verify", "policy", error="链接")
        path.unlink()
        os.link(self.root / "notes.md", path)
        self.call("verify", "policy", error="文件类型")
        path.unlink()
        path.write_bytes(b"baseline\n")
        path.chmod(0o755)
        self.call("verify", "policy", error="执行位")
        path.chmod(0o644)
        self.call("verify", "policy")

    def test_drift_and_budget(self) -> None:
        """无参覆盖空差异、行数预算、业务断言、空白、校验后编辑与归档复查，无返回，误判抛 AssertionError。"""
        self.start()
        self.call("verify", "policy", error="实际变更")
        for payload, reason in ((b'{"seed_demo":0}\n', "业务断言"),
                                (b'{"seed_demo":true,"seed_demo":false}\n', "重复字段"),
                                (b'{"seed_demo":false} \n', "Git diff"),
                                (b'{\n' + b'\n' * 9 + b'"seed_demo":false}\n', "超限")):
            (self.tree / "policy.json").write_bytes(payload)
            self.call("verify", "policy", error=reason)
        self.implement()
        self.call("verify", "policy")
        (self.tree / "policy.json").write_bytes(b'{"seed_demo":false,"other":1}\n')
        self.call("archive", "policy", error="重新核验")
        self.call("verify", "policy")
        self.call("archive", "policy")
        self.implement()
        self.call("gate", "policy", "--receipts", self.home, error="重新核验")
        self.call("verify", "policy", error="不可覆盖")
        self.call("close", "policy", error="现存")

    def test_path_collision_and_git_environment(self) -> None:
        """无参验证既有目录、悬空链接、Git 环境污染和仓内钩子均不能被误用，无返回，异常抛 AssertionError。"""
        self.call("propose", self.plan, "--rehearsal")
        self.tree.mkdir()
        retained = self.tree / "keep"
        retained.write_text("保留", encoding="utf-8")
        self.call("apply", "policy", error="已存在")
        self.assertEqual(retained.read_text(encoding="utf-8"), "保留")
        self.tree.rename(self.home / "preserved")
        self.tree.symlink_to(self.home / "missing")
        self.call("apply", "policy", error="已存在")
        self.assertTrue(self.tree.is_symlink())
        self.tree.unlink()
        hook = self.root / ".git/hooks/post-checkout"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\nexit 17\n", encoding="utf-8")
        hook.chmod(0o755)
        self.call("apply", "policy", env={"GIT_DIR": str(self.home / "missing"), "GIT_CONFIG_COUNT": "bad"})
        self.assertTrue(self.tree.is_dir())
        self.assertEqual((self.home / "preserved/keep").read_text(encoding="utf-8"), "保留")

    def test_config_and_admin_binding(self) -> None:
        """无参验证过滤命令、工作树管理指针对调、越权关闭和自审风险，无返回，失败抛 AssertionError。"""
        self.call("propose", self.plan, "--rehearsal")
        local(self.root, "config", "filter.untrusted.smudge", "false")
        self.call("apply", "policy", error="外部过滤器")
        local(self.root, "config", "--remove-section", "filter.untrusted")
        self.call("apply", "policy")
        self.implement()
        point = self.tree / ".git"
        original = point.read_bytes()
        point.write_bytes(b"gitdir: ../other\n")
        self.call("verify", "policy", error="不属于")
        point.write_bytes(original)
        self.call("verify", "policy")
        self.call("close", "policy", error="现存")

    def test_peer_drift_blocks_new_task(self) -> None:
        """无参断言主检出或在途任务的冻结接口变化时不得开始新任务，无返回，错误放行抛 AssertionError。"""
        self.start()
        notes = self.make_plan("manual", files=["notes.md"], checks=[])
        self.call("propose", notes, "--rehearsal")
        for directory in (self.root, self.tree):
            path = directory / "contract.json"
            old = path.read_bytes()
            path.write_bytes(b'{"version":2}\n')
            self.call("apply", "manual", error="接口")
            self.assertFalse((self.home / "synthetic--manual").exists())
            path.write_bytes(old)
        self.call("apply", "manual")

    def test_ast_is_static_and_bounded(self) -> None:
        """无参验证 Python 变更仅作静态初审，不加载候选代码，无返回，代码误执行或断言不符抛 AssertionError。"""
        self.make_plan("policy", files=["reader.py"], checks=[])
        self.start()
        target = self.tree / "reader.py"
        for source, reason in (("def value():\n    return 1\n", "中文文档"),
                               ("from projects.other import data\n", "跨仓"),
                               ("print('debug')\n", "调试"), ("def broken(:\n", "SyntaxError")):
            target.write_text(source, encoding="utf-8")
            self.call("verify", "policy", error=reason)
        target.write_text('raise RuntimeError("不得导入待审模块")\n', encoding="utf-8")
        self.call("verify", "policy")
        self.assertFalse((self.tree / "__pycache__").exists())

    def test_staged_and_hidden_edits(self) -> None:
        """无参验证基线漂移、隐藏文件改动与独立暂存区污染，无返回，漏检抛 AssertionError。"""
        stale = self.make_plan("stale", base="f" * 40)
        self.call("propose", stale, error="基线")
        self.start()
        self.implement()
        local(self.tree, "update-index", "--assume-unchanged", "notes.md")
        (self.tree / "notes.md").write_bytes(b"hidden\n")
        self.call("verify", "policy", error="提案外")
        (self.tree / "notes.md").write_bytes(b"baseline\n")
        local(self.tree, "update-index", "--no-assume-unchanged", "notes.md")
        local(self.tree, "update-index", "policy.json")
        before = local(self.tree, "diff", "--cached")
        self.assertIn(b"seed_demo", before)
        self.call("verify", "policy", error="Git diff")
        self.assertEqual(before, local(self.tree, "diff", "--cached"))

    def test_review_packet_requires_automation(self) -> None:
        """无参复核自动回执与归档差异是生成终审材料的前提，无返回，提前发包或过期复用抛 AssertionError。"""
        self.start()
        self.implement()
        self.call("verify", "policy")
        self.call("archive", "policy")
        self.call("packet", "policy", "--role", "reviewer", error="自动回执")
        (self.tree / "policy.json").write_bytes(b'{"seed_demo":false,"changed":true}\n')
        self.call("packet", "policy", "--role", "ci", error="重新核验")

    def test_machine_signature_binding(self) -> None:
        """无参使用临时机器密钥验证 CI 回执的角色、内容及身份绑定，无返回，误放行抛 AssertionError，不生成人工签收。"""
        import importlib.util

        module_spec = importlib.util.spec_from_file_location("trusted_worktrees", TOOL)
        module = importlib.util.module_from_spec(module_spec)
        module_spec.loader.exec_module(module)
        trust = {}
        for role in module.ROLES:
            path = self.home / role
            subprocess.run(["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(path)],
                           env=ENV, check=True, timeout=10, capture_output=True)
            key = " ".join(path.with_suffix(".pub").read_text(encoding="ascii").split()[:2])
            trust[role] = {"identity": "test-" + role, "key": key}
        trust_file = self.home / "trust.json"
        trust_file.write_bytes(module.encoded(trust))
        # 仅对本例的机器角色构造验签输入，禁止给架构或终审生成有效回执，也不写入任务总账。
        item = {"repo": str(self.root), "spec": json.loads(self.plan.read_bytes()), "phase": "archived",
                "interfaces": {}, "verification": {"diff_sha256": "a" * 64}, "rehearsal": False}
        signature = subprocess.run(["/usr/bin/ssh-keygen", "-Y", "sign", "-f", str(self.home / "ci"),
                                    "-n", "atlas-worktrees-v1"], input=module.packet(item, "ci"),
                                   capture_output=True, check=True, timeout=10, env=ENV).stdout
        self.assertEqual(module.approve(self.home, item, "ci", signature), "test-ci")
        with self.assertRaisesRegex(module.Refused, "ai-review 回执无法验证"):
            module.approve(self.home, item, "ai-review", signature)
        with self.assertRaisesRegex(module.Refused, "回执"):
            module.approve(self.home, item, "reviewer", signature)
        item["review_inputs"] = {"ci": module.digest(signature), "ai-review": "c" * 64}
        with self.assertRaisesRegex(module.Refused, "reviewer 回执无法验证"):
            module.approve(self.home, item, "reviewer", signature)
        item["verification"]["diff_sha256"] = "b" * 64
        with self.assertRaisesRegex(module.Refused, "回执"):
            module.approve(self.home, item, "ci", signature)
        trust["reviewer"]["identity"] = item["spec"]["owner"]
        trust_file.write_bytes(module.encoded(trust))
        with self.assertRaisesRegex(module.Refused, "自审"):
            module.approve(self.home, item, "ci", signature)
        trust["reviewer"] = {"identity": "test-reviewer", "key": trust["ci"]["key"]}
        trust_file.write_bytes(module.encoded(trust))
        with self.assertRaisesRegex(module.Refused, "公钥重复"):
            module.approve(self.home, item, "ci", signature)

    def test_baseline_capacity_and_control_files(self) -> None:
        """无参检验基线容量上限以及目录不可被其他路径接管，无返回，条件不符抛 AssertionError。"""
        import importlib.util

        module_spec = importlib.util.spec_from_file_location("trusted_worktrees", TOOL)
        module = importlib.util.module_from_spec(module_spec)
        module_spec.loader.exec_module(module)
        module.LIMIT = 4
        with self.assertRaisesRegex(module.Refused, "基线容量"):
            module.baseline(self.root, self.base)
        ledger = self.root / ".git/atlas-worktrees"
        ledger.symlink_to(self.home)
        self.call("propose", self.plan, "--rehearsal", error="总账")
        self.assertFalse((self.home / "tasks.json").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
