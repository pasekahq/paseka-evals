#!/usr/bin/env python3
"""Isolated Paseka memory stack per benchmark container (MemoryBench provider helper).

Each container gets its own paseka.toml, archive, garden store, night state and sockets; the
owner's live garden, archive and inbox are never touched. LLM calls of the night go through the
qb gateway socket of this account.

  pstack.py up TAG [--roles a,b] [--services memory] [--route R] [--sources S]
                                    start paseka-memory and paseka-garden for TAG, or only
                                    the services named; the night's route (default small) and
                                    archive sources (default bench, `*` every source)
  pstack.py down TAG                stop them
  pstack.py put TAG FILE.jsonl      put C10 items (lines: {source, external_id, who, at, text})
  pstack.py night TAG [--record CASSETTE [--resume FILE] | --replay CASSETTE]
                                    run `paseka-engine night`, each run after the garden
                                    settled, until nothing is waiting; with
                                    --record (appending) or --replay through evals/c4g_proxy.py
                                    on the gateway or on the cassette alone, a record serving
                                    the answers of --resume by key; exits 3 after a replay miss
                                    or a request left unrecorded
  pstack.py search TAG K < query    C7 search, prints JSON with latency_ms
"""
import base64, hashlib, re, http.client, json, os, signal, socket, struct, subprocess, sys, time

ROOT = os.environ.get("PSTACK_ROOT", os.path.expanduser("~/.local/state/paseka/evals/memory-v0.2-2026-12"))
BIN = os.path.join(ROOT, "bin")
RUN = os.environ.get("PSTACK_RUN", "/run/user/%d/pe" % os.getuid())
GATEWAY = os.environ.get("PSTACK_GATEWAY", "/run/user/%d/qb-gateway/gateway.sock" % os.getuid())
EMBED_MODEL = os.environ.get("PSTACK_EMBED_MODEL", os.path.expanduser("~/.local/share/paseka/garden/e5-small"))
ORT = os.environ.get("PSTACK_ORT", os.path.expanduser("~/.local/share/paseka/garden/onnxruntime/libonnxruntime.so"))
C4G_PROXY = os.environ.get("PSTACK_C4G_PROXY", os.path.join(
    os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "evals", "c4g_proxy.py"))
SOURCE = "bench"
ROUTE = "small"
# A pinned clock for the paseka processes of a record or a replay (junk-nights.yml): the garden reads the wall
# clock, and a fact date it passes changes a night's request. With PSTACK_CLOCK_OFFSET (whole seconds, negative
# in the past) and PSTACK_FAKETIME_LIB (libfaketime's libfaketimeMT.so.1), every paseka process started here or by
# search_rerun.Garden runs through libfaketime at that offset, its children too; nothing else does (Python's
# sleep fails under the library).
CLOCK_OFFSET, FAKETIME_LIB = "PSTACK_CLOCK_OFFSET", "PSTACK_FAKETIME_LIB"
SERVICES = ("memory", "garden")
PT_INTERP = 3  # the ELF program header that names the dynamic loader
SETTLE_TIMEOUT_S = 120.0


def static_elf(path):
    """Whether `path` is a 64-bit little-endian ELF without a program interpreter: no dynamic loader runs for it,
    so LD_PRELOAD does nothing. A file of another kind (a script) is not."""
    with open(path, "rb") as f:
        head = f.read(64)
        if len(head) < 64 or head[:6] != b"\x7fELF\x02\x01":
            return False
        phoff, = struct.unpack_from("<Q", head, 32)
        phentsize, phnum = struct.unpack_from("<HH", head, 54)
        f.seek(phoff)
        table = f.read(phentsize * phnum)
    return all(struct.unpack_from("<I", table, i * phentsize)[0] != PT_INTERP for i in range(phnum))


def paseka_env(binary, env=None):
    """The environment of the paseka process `binary`: `env` (default os.environ), with the pinned clock when it
    names one. A static binary, as a release's are, cannot be pinned: it stops instead of running on the real clock."""
    env = dict(os.environ if env is None else env)
    offset, lib = env.get(CLOCK_OFFSET), env.get(FAKETIME_LIB)
    if offset is None and lib is None:
        return env
    if offset is None or lib is None or not re.fullmatch(r"[+-]?[0-9]+", offset) or not os.path.isfile(lib):
        raise SystemExit(f"pstack.py: a pinned clock needs {CLOCK_OFFSET} (whole seconds) and {FAKETIME_LIB} "
                         f"(a file), got {offset!r} and {lib!r}")
    if static_elf(binary):
        raise SystemExit(f"pstack.py: {binary} is statically linked, so libfaketime cannot pin its clock: run "
                         f"dynamically linked (CI) binaries, or leave {CLOCK_OFFSET} and {FAKETIME_LIB} unset")
    env.update(LD_PRELOAD=lib, FAKETIME=offset)
    return env


def cdir(tag):
    return os.path.join(ROOT, "containers", tag)


def rdir(tag, run=None):
    """The directory of `tag`'s sockets under `run`, by default PSTACK_RUN."""
    return os.path.join(RUN if run is None else run, hashlib.sha1(tag.encode()).hexdigest()[:10])


def proxy_socket(tag, run=None):
    """The socket the C4G proxy of `tag`'s night listens on."""
    return os.path.join(rdir(tag, run), "c4g.sock")


def config(tag, roles, route=ROUTE, sources=SOURCE):
    d, r = cdir(tag), rdir(tag)
    return f"""# isolated eval stack for container {tag}
[inbox]
socket = "{r}/inbox.sock"

[qb]
socket = "{GATEWAY}"

[engine]
c6_socket = "{r}/c6.sock"

[garden]
store = "{d}/garden.sqlite3"
socket = "{r}/garden.sock"
producer_key_file = "{d}/producer.key"
core_file = "{d}/core.md"

[garden.embedder]
enabled = true
helper = "{BIN}/paseka-garden-embed"
model_dir = "{EMBED_MODEL}"
ort_library = "{ORT}"

[night]
route = "{route}"
state = "{d}/night"
max_usd = "50.0"
judge_max_usd = "20.0"
price_input = "1.0"
price_output = "5.0"
price_cache_read = "0.1"
price_cache_write = "1.25"
sources = "{sources}"
separator = "/"
roles = "{roles}"
message_chars = 3000

[memory]
archive = "{d}/memory.archive"
socket = "{r}/memory.sock"
"""


class UnixHTTP(http.client.HTTPConnection):
    def __init__(self, path, timeout=60):
        super().__init__("localhost", timeout=timeout)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


def post(sock, method, body, timeout=60):
    c = UnixHTTP(sock, timeout)
    c.request("POST", "/v1/" + method, json.dumps(body), {"content-type": "application/json"})
    r = c.getresponse()
    data = r.read()
    c.close()
    if r.status != 200:
        raise RuntimeError(f"{method}: {r.status} {data[:500]!r}")
    return json.loads(data)


def alive(pidfile):
    try:
        pid = int(open(pidfile).read())
        os.kill(pid, 0)
        return pid
    except Exception:
        return None


def up(tag, roles, services=SERVICES, route=None, sources=None):
    d, r = cdir(tag), rdir(tag)
    os.makedirs(os.path.join(d, "night"), exist_ok=True)
    os.chmod(d, 0o700)
    os.chmod(os.path.join(d, "night"), 0o700)
    os.makedirs(os.path.join(d, "logs"), exist_ok=True)
    os.makedirs(r, mode=0o700, exist_ok=True)
    cfg = os.path.join(d, "paseka.toml")
    if not os.path.exists(cfg) or roles or route or sources:
        open(cfg, "w").write(config(tag, roles or "user,assistant", route or ROUTE, sources or SOURCE))
    key = os.path.join(d, "producer.key")
    if not os.path.exists(key):
        fd = os.open(key, os.O_WRONLY | os.O_CREAT, 0o600)
        os.write(fd, os.urandom(32))
        os.close(fd)
    for name in services:
        sock = name + ".sock"
        pidfile = os.path.join(d, name + ".pid")
        if alive(pidfile) and os.path.exists(os.path.join(r, sock)):
            continue
        log = open(os.path.join(d, "logs", name + ".log"), "ab")
        binary = os.path.join(BIN, "paseka-" + name)
        p = subprocess.Popen([binary, "serve", "--config", cfg],
                             stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                             start_new_session=True, env=paseka_env(binary))
        open(pidfile, "w").write(str(p.pid))
        for _ in range(600):
            if os.path.exists(os.path.join(r, sock)):
                break
            if p.poll() is not None:
                raise RuntimeError(f"paseka-{name} exited {p.returncode}; see {d}/logs/{name}.log")
            time.sleep(0.1)
        else:
            raise RuntimeError(f"paseka-{name} not ready")
    if "garden" not in services:
        return {"services": list(services)}
    # wait for the dense side
    for _ in range(300):
        try:
            h = post(os.path.join(r, "garden.sock"), "health", {})
            if h.get("dense") in ("on", "ready", True) or h.get("dense") != "starting":
                return h
        except Exception:
            pass
        time.sleep(0.2)
    return h


def down(tag):
    d = cdir(tag)
    for name in ("garden", "memory"):
        pid = alive(os.path.join(d, name + ".pid"))
        if pid:
            os.killpg(pid, signal.SIGTERM)
            for _ in range(100):
                if not alive(os.path.join(d, name + ".pid")):
                    break
                time.sleep(0.1)


def item_bytes(it):
    return json.dumps({k: it.get(k) for k in ("external_id", "who", "at", "text")},
                      ensure_ascii=False, sort_keys=True).encode()


def put(tag, path):
    sock = os.path.join(rdir(tag), "memory.sock")
    out = []
    for line in open(path):
        it = json.loads(line)
        raw = item_bytes(it)
        req = {"source": it.get("source", SOURCE), "external_id": it["external_id"],
               "kind": "application/vnd.paseka.bench-message+json", "text": it["text"],
               "bytes_b64": base64.b64encode(raw).decode()}
        if it.get("who"):
            req["who"] = it["who"]
        if it.get("at") is not None:
            req["at"] = it["at"]
        res = post(sock, "put", req)
        assert res["id"] == hashlib.sha256(raw).hexdigest()
        out.append({"external_id": it["external_id"], "id": res["id"], "status": res["status"]})
    idx = os.path.join(cdir(tag), "items.jsonl")
    with open(idx, "a") as f:
        for o in out:
            f.write(json.dumps(o) + "\n")
    return {"put": len(out)}


def settle(tag, timeout=SETTLE_TIMEOUT_S):
    """Waits until `tag`'s garden health has `vectors_missing` and `reconcile.waiting` 0: its worker
    embeds and hints facts in the background, and a night's judge asks only about hinted facts.
    A health without either field fails at once."""
    sock = os.path.join(rdir(tag), "garden.sock")
    deadline = time.monotonic() + timeout
    while True:
        h = post(sock, "health", {})
        if "vectors_missing" not in h:
            raise RuntimeError(f"container {tag}: garden health has no vectors_missing: {h}")
        if "reconcile" not in h or "waiting" not in h["reconcile"]:
            raise RuntimeError(f"container {tag}: garden health has no reconcile.waiting: {h}")
        if h["vectors_missing"] == 0 and h["reconcile"]["waiting"] == 0:
            return
        if time.monotonic() > deadline:
            raise RuntimeError(f"container {tag}: the garden did not settle in {timeout:g} s: {h}")
        time.sleep(0.05)


def night_runs(tag, cfg, max_runs, missed=lambda: False):
    d = cdir(tag)
    runs = []
    for i in range(max_runs):
        # a recorded night and its replay ask the same turns only from the same settled garden
        settle(tag)
        t0 = time.time()
        engine = os.path.join(BIN, "paseka-engine")
        p = subprocess.run([engine, "night", "--config", cfg], capture_output=True, text=True, env=paseka_env(engine))
        with open(os.path.join(d, "logs", "night.log"), "a") as f:
            f.write(f"=== run {i} at {time.strftime('%FT%TZ', time.gmtime())} exit {p.returncode} "
                    f"{time.time()-t0:.1f}s\n{p.stdout}\n--- stderr\n{p.stderr}\n")
        m = re.search(r"waiting (\d+)", p.stderr)
        waiting = int(m.group(1)) if m else None
        runs.append({"exit": p.returncode, "s": round(time.time() - t0, 1), "waiting": waiting,
                     "stderr": p.stderr[-1500:]})
        # A failed session or judge batch stays waiting for the next night, which retries it up to
        # the engine's GIVE_UP_AFTER (3) runs; rerun the night as the owner's timer would. A replay
        # miss fails every rerun the same way.
        if waiting is None or waiting == 0 or missed():
            break
    return runs


class C4GProxy:
    """evals/c4g_proxy.py listening on `sock` in `mode` on `cassette`, recording from the gateway
    `upstream`; its unrecorded or missed turns go to `failed`, its output to `log`."""

    def __init__(self, mode, cassette, sock, failed, log, upstream=None, resume=None, system=None):
        self.mode, self.cassette = mode, os.path.abspath(cassette)
        self.sock, self.failed, self.log = sock, failed, log
        if os.path.exists(self.sock):
            os.unlink(self.sock)
        argv = [sys.executable, "-I", C4G_PROXY, mode, "--listen", self.sock, "--cassette", self.cassette]
        argv += ["--upstream", upstream, "--unrecorded", self.failed] if mode == "record" else ["--misses", self.failed]
        argv += ["--resume", os.path.abspath(resume)] if resume else []
        argv += ["--system", os.path.abspath(system)] if system else []
        with open(self.log, "ab") as log:
            self.p = subprocess.Popen(argv, stdout=log, stderr=log, stdin=subprocess.DEVNULL)
        for _ in range(100):
            if os.path.exists(self.sock):
                return
            if self.p.poll() is not None:
                raise RuntimeError(f"c4g_proxy {mode} exited {self.p.returncode}; see {self.log}")
            time.sleep(0.05)
        self.stop()
        raise RuntimeError(f"c4g_proxy {mode} not ready; see {self.log}")

    def missed(self):
        return self.mode == "replay" and os.path.getsize(self.failed) > 0

    def stop(self):
        self.p.send_signal(signal.SIGTERM)
        try:
            return self.p.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.p.kill()
            return self.p.wait()


def proxied_config(cfg, sock):
    """`cfg` with `[qb] socket` set to `sock`."""
    text, n = re.subn(r'(?m)^(\[qb\]\nsocket = )"[^"]*"$', lambda m: f'{m.group(1)}"{sock}"', open(cfg).read())
    if n != 1:
        raise RuntimeError(f"{cfg}: no single [qb] socket line to point at the proxy")
    return text


def night(tag, record=None, replay=None, max_runs=4, resume=None):
    d = cdir(tag)
    cfg = os.path.join(d, "paseka.toml")
    if record and replay:
        raise ValueError("--record and --replay exclude each other")
    if resume and not record:
        raise ValueError("--resume goes with --record")
    if not (record or replay):
        return {"runs": night_runs(tag, cfg, max_runs)}
    mode, cassette = ("record", record) if record else ("replay", replay)
    logs = os.path.join(d, "logs")
    failed_file = os.path.join(logs, "c4g-unrecorded.jsonl" if mode == "record" else "c4g-misses.jsonl")
    proxy = C4GProxy(mode, cassette, proxy_socket(tag), failed_file, os.path.join(logs, "c4g-proxy.log"),
                     GATEWAY if mode == "record" else None, resume)
    night_cfg = os.path.join(d, "paseka.night.toml")
    try:
        with open(night_cfg, "w") as f:
            f.write(proxied_config(cfg, proxy.sock))
        runs = night_runs(tag, night_cfg, max_runs, proxy.missed)
    finally:
        code = proxy.stop()
        if os.path.exists(night_cfg):
            os.unlink(night_cfg)
    out = {"mode": mode, "cassette": proxy.cassette, "exit": code}
    failed = "unrecorded" if mode == "record" else "misses"
    out[failed] = sum(1 for _ in open(proxy.failed))
    out[failed + "_file"] = proxy.failed
    return {"runs": runs, "proxy": out}


def search(tag, k, q):
    sock = os.path.join(rdir(tag), "garden.sock")
    t0 = time.perf_counter()
    res = post(sock, "search", {"q": q, "k": k, "private": True, "no_miss": True})
    res["latency_ms"] = (time.perf_counter() - t0) * 1000
    return res


def main(argv):
    cmd, tag = argv[0], argv[1]
    if cmd == "up":
        roles = argv[argv.index("--roles") + 1] if "--roles" in argv else None
        services = argv[argv.index("--services") + 1].split(",") if "--services" in argv else SERVICES
        if set(services) - set(SERVICES):
            raise SystemExit(f"--services {','.join(services)}: only {', '.join(SERVICES)}")
        route = argv[argv.index("--route") + 1] if "--route" in argv else None
        sources = argv[argv.index("--sources") + 1] if "--sources" in argv else None
        r = up(tag, roles, services, route, sources)
    elif cmd == "down":
        r = down(tag)
    elif cmd == "put":
        r = put(tag, argv[2])
    elif cmd == "night":
        record = argv[argv.index("--record") + 1] if "--record" in argv else None
        replay = argv[argv.index("--replay") + 1] if "--replay" in argv else None
        resume = argv[argv.index("--resume") + 1] if "--resume" in argv else None
        r = night(tag, record, replay, resume=resume)
    elif cmd == "search":
        r = search(tag, int(argv[2]), sys.stdin.read())
    else:
        raise SystemExit(__doc__)
    print(json.dumps(r, ensure_ascii=False))
    return r["proxy"]["exit"] if cmd == "night" and "proxy" in r else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
