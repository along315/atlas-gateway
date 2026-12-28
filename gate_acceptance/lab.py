"""P03 / P05 发布门禁的隔离环境。进程只接收为本次生成的凭据，不读取部署配置。"""

import io
import json
import os
import secrets
import subprocess
import sys
import tarfile
import time
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import quote

import httpx
import psycopg

HERE = Path(__file__).resolve().parent
EVALS = "atlas-evals"
GATEWAY = "atlas-gateway"
SHOPS = ("shop-a", "shop-b")
DATABASES = {EVALS: "p03", GATEWAY: "p05"}
BASELINE = {EVALS: "2af75ee2337f5a31ce658d8d35dde73322d62d7f",
            GATEWAY: "8fcf6128e40fb7c44f6140f153051486f52b8b66"}
MODELS = {"atlas-lite": "qa-brief-v1", "atlas-pro": "qa-long-v2"}
ANSWERS = {"纸质手册应该在哪里领取": "请在服务台领取手册", "资料可以代他人领取吗": "代领需要出示授权书"}


def docker(*args: str) -> str:
    """仅使用本机 Docker 套接字。args 为命令字符串序列，返回标准输出字符串，失败抛 CalledProcessError。"""
    # 不沿用外部上下文或远程地址，确保只操作脚本新建的容器。
    result = subprocess.run(["docker", "--host=unix:///var/run/docker.sock", *args],
                            env={"PATH": os.environ["PATH"]}, check=True, stdout=subprocess.PIPE, text=True)
    return result.stdout.strip()


def postgres(root: Path, image: str, stack: ExitStack) -> None:
    """在 root（Path 临时目录）用 image（本地镜像名 str）建立双库，stack（ExitStack）负责回收。无返回，超时抛 RuntimeError，建库失败抛数据库异常。"""
    pg = root / "pg"
    pg.mkdir()
    # 网络关闭且只有本次创建的 0700 父目录能访问套接字，绝不映射端口或复用数据卷。
    container = docker("run", "--rm", "--detach", "--pull=never", "--network", "none",
                       "--tmpfs", "/var/lib/postgresql/data:rw,noexec,nosuid,size=384m",
                       "--mount", f"type=bind,source={pg},target=/var/run/postgresql",
                       "-e", "POSTGRES_HOST_AUTH_METHOD=trust", image, "-c", "listen_addresses=")
    stack.callback(docker, "stop", "--timeout", "5", container)
    for _ in range(150):
        # 初始化阶段官方入口会启动一个临时实例，等到主进程切换为 postgres 后再建库。
        if (pg / ".s.PGSQL.5432").exists() and docker("exec", container, "cat", "/proc/1/comm") == "postgres":
            # 主进程刚切换时可能还在恢复系统目录，仅重试无副作用的握手，绝不重复建库。
            try:
                connection = psycopg.connect(host=str(pg), dbname="postgres", user="postgres", autocommit=True)
            except psycopg.OperationalError:
                time.sleep(0.15)
                continue
            with connection as conn:
                conn.execute("CREATE ROLE p03 LOGIN")
                conn.execute("CREATE ROLE p05 LOGIN")
                conn.execute("CREATE DATABASE p03 OWNER p03")
                conn.execute("CREATE DATABASE p05 OWNER p05")
                conn.execute("REVOKE CONNECT ON DATABASE p03 FROM PUBLIC")
                conn.execute("REVOKE CONNECT ON DATABASE p05 FROM PUBLIC")
                print("PostgreSQL", conn.info.server_version, "临时双库就绪，容器无网络")
                return
        time.sleep(0.15)
    raise RuntimeError("隔离 PostgreSQL 启动超时")


def checkout(repo: Path, root: Path, revision: str) -> Path:
    """从 repo（仓路径 Path）提取 revision（提交号 str）到 root（临时 Path）。返回临时 Path，提交缺失或归档非法抛进程或解包异常。"""
    archive = subprocess.check_output(["git", "-C", str(repo), "archive", revision, "app"])
    with tarfile.open(fileobj=io.BytesIO(archive)) as stream:
        stream.extractall(root, filter="data")
    return root


def stop(process: subprocess.Popen) -> None:
    """终止本次启动的 process（Popen 子进程）。无返回，终止失败抛 OSError，超时才强制回收。"""
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=6)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)


class LocalTransport(httpx.HTTPTransport):
    """让浏览器模拟客户端在私有套接字内保留安全 Cookie 的生产访问语义。"""

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        """将 request（httpx.Request 请求）临时改为套接字内 HTTP，返回 Response，连接失败抛 TransportError。"""
        original = request.url
        try:
            request.url = original.copy_with(scheme="http")
            return super().handle_request(request)
        finally:
            request.url = original


class Lab:
    """分进程运行两个仓库，隔离租户、双向凭据和持久层，允许保留数据库重启单个进程。"""

    def __init__(self, root: Path, stack: ExitStack, evals: Path, baseline: bool) -> None:
        """创建隔离环境。root 和 evals 分别为临时目录与仓路径（Path），stack 为清理栈 ExitStack，baseline 为旧版标志 bool。无返回，目录错误抛 OSError。"""
        self.root, self.stack = root, stack
        self.repos = {EVALS: evals, GATEWAY: HERE.parent}
        if baseline:
            self.repos = {name: checkout(repo, root / ("old-" + name), BASELINE[name])
                          for name, repo in self.repos.items()}
        self.processes: dict[str, subprocess.Popen] = {}
        self.clients: dict[tuple[str, str], httpx.Client] = {}
        self.password = secrets.token_urlsafe(24)
        self.upstream_token = secrets.token_urlsafe(36)
        self.tokens = {(sender, shop): secrets.token_urlsafe(40)
                       for sender in (EVALS, GATEWAY, "atlas-advisor") for shop in SHOPS}
        self.models = MODELS.copy()
        self.binding: dict = {}
        self.write_rules()

    def write_rules(self, **overrides: str) -> None:
        """写入合成模型词典，overrides 为故障控制字符串。无返回，文件操作失败抛 OSError。"""
        (self.root / "rules.json").write_text(json.dumps({"answers": ANSWERS, **overrides}), encoding="utf-8")

    def events(self, to: str) -> list[dict]:
        """按目标名称 to（str）读取调用元数据，返回字典列表，文件损坏抛 JSONDecodeError。"""
        path = self.root / "events.jsonl"
        if not path.exists():
            return []
        records = (json.loads(line) for line in path.read_text(encoding="utf-8").splitlines())
        return [row for row in records if row["to"] == to]

    def start(self, name: str) -> None:
        """启动或重启 name（str）指定的服务，等待业务探针。无返回，启动异常抛 RuntimeError。"""
        peer = GATEWAY if name == EVALS else EVALS
        restart = name in self.processes
        if restart:
            stop(self.processes[name])
            for key in list(self.clients):
                if key[0] == name:
                    self.clients.pop(key).close()
        incoming = [{"name": src, "shop_id": shop, "token": token} for (src, shop), token in self.tokens.items()
                    if src == peer or src == "atlas-advisor"]
        outgoing = {peer: {shop: {"url": f"https://{peer}.test", "token": self.tokens[name, shop]} for shop in SHOPS}}
        db = DATABASES[name]
        # 白名单组装环境，避免当前终端上的库地址、代理或真实模型配置被子进程继承。
        env = {"PATH": os.environ["PATH"], "PYTHONPATH": str(self.repos[name]), "HOME": str(self.root),
               "TMPDIR": str(self.root), "PYTHONDONTWRITEBYTECODE": "1", "QA_PASSWORD": self.password,
               "QA_RESTART": str(int(restart)), "ATLAS_ENV": "production", "ATLAS_SECURE_COOKIE": "1",
               "ATLAS_DATA_DIR": str(self.root / name), "ATLAS_BOOTSTRAP_SCHEMA": "1", "ATLAS_LLM_MODE": "offline",
               "DATABASE_URL": f"postgresql+psycopg://{db}@/{db}?host={quote(str(self.root / 'pg'), safe='')}",
               "ATLAS_PEERS_JSON": json.dumps(outgoing), "ATLAS_SERVICES_JSON": json.dumps(incoming)}
        if name == GATEWAY:
            upstream = {"url": "https://model.test/v1", "secret_env": "ATLAS_UPSTREAM_QA", "models": self.models}
            env.update(ATLAS_GATEWAY_PROFILE="production", ATLAS_UPSTREAM_QA=self.upstream_token,
                       ATLAS_GATEWAY_CLIENTS_JSON=json.dumps({s: [EVALS, "atlas-advisor"] for s in SHOPS}),
                       ATLAS_GATEWAY_UPSTREAMS_JSON=json.dumps({s: {"trial": upstream, "other": upstream} for s in SHOPS}),
                       ATLAS_GATEWAY_GATES_JSON=json.dumps(self.binding))
        log = self.stack.enter_context((self.root / (name + ".log")).open("w", encoding="utf-8"))
        process = subprocess.Popen([sys.executable, str(HERE / "serve.py")], env=env, cwd=self.root,
                                   stdout=log, stderr=subprocess.STDOUT)
        self.processes[name] = process
        self.stack.callback(stop, process)
        probe = self.client(name)
        for _ in range(900):
            if process.poll() is not None:
                break
            try:
                if probe.get("/health", timeout=1).json().get("service") == name:
                    return
            except httpx.TransportError:
                pass
            time.sleep(0.1)
        # 只给出异常类型与最后一个调用位置，避免打印携带配置值的完整回溯。
        lines = Path(log.name).read_text(encoding="utf-8").splitlines()
        position = next((line for line in reversed(lines) if line.strip().startswith('File "')), "")
        raise RuntimeError(f"{name} 启动失败 {position} {lines[-1].split(':')[0] if lines else '探针超时'}")

    def client(self, name: str, login: str = "") -> httpx.Client:
        """按 name 服务名与 login 可选用户名（均为 str）建立客户端，返回 Client，认证失败抛 HTTPStatusError。"""
        key = name, login
        if key not in self.clients:
            transport = LocalTransport(uds=str(self.root / (name + ".sock")), trust_env=False)
            client = self.stack.enter_context(httpx.Client(base_url=f"https://{name}.test", transport=transport,
                                                           timeout=120, trust_env=False))
            if login:
                client.post("/api/auth/login", json={"username": login, "password": self.password}).raise_for_status()
            self.clients[key] = client
        return self.clients[key]

    def bearer(self, sender: str, shop: str = "shop-a") -> dict[str, str]:
        """根据 sender 服务名与 shop 店铺号（均为 str）返回认证头字典，身份不存在抛 KeyError。"""
        return {"Authorization": "Bearer " + self.tokens[sender, shop]}
