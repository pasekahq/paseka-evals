#!/usr/bin/env python3
"""Isolated Paseka memory stack per benchmark container (MemoryBench provider helper).

Each container gets its own paseka.toml, archive, garden store, night state and sockets; the
owner's live garden, archive and inbox are never touched. LLM calls of the night go through the
qb gateway socket of this account.

  pstack.py up TAG [--roles a,b]    start paseka-memory and paseka-garden for TAG
  pstack.py down TAG                stop them
  pstack.py put TAG FILE.jsonl      put C10 items (lines: {source, external_id, who, at, text})
  pstack.py night TAG               run `paseka-engine night` until nothing is waiting
  pstack.py search TAG K < query    C7 search, prints JSON with latency_ms
"""
import base64, hashlib, re, http.client, json, os, signal, socket, subprocess, sys, time

ROOT = os.environ.get("PSTACK_ROOT", os.path.expanduser("~/.local/state/paseka/evals/memory-v0.2-2026-12"))
BIN = os.path.join(ROOT, "bin")
RUN = os.environ.get("PSTACK_RUN", "/run/user/%d/pe" % os.getuid())
GATEWAY = os.environ.get("PSTACK_GATEWAY", "/run/user/%d/qb-gateway/gateway.sock" % os.getuid())
EMBED_MODEL = os.environ.get("PSTACK_EMBED_MODEL", os.path.expanduser("~/.local/share/paseka/garden/e5-small"))
ORT = os.environ.get("PSTACK_ORT", os.path.expanduser("~/.local/share/paseka/garden/onnxruntime/libonnxruntime.so"))
SOURCE = "bench"


def cdir(tag):
    return os.path.join(ROOT, "containers", tag)


def rdir(tag):
    return os.path.join(RUN, hashlib.sha1(tag.encode()).hexdigest()[:10])


def config(tag, roles):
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
route = "small"
state = "{d}/night"
max_usd = "50.0"
judge_max_usd = "20.0"
price_input = "1.0"
price_output = "5.0"
price_cache_read = "0.1"
price_cache_write = "1.25"
sources = "{SOURCE}"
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


def up(tag, roles):
    d, r = cdir(tag), rdir(tag)
    os.makedirs(os.path.join(d, "night"), exist_ok=True)
    os.chmod(d, 0o700)
    os.chmod(os.path.join(d, "night"), 0o700)
    os.makedirs(os.path.join(d, "logs"), exist_ok=True)
    os.makedirs(r, mode=0o700, exist_ok=True)
    cfg = os.path.join(d, "paseka.toml")
    if not os.path.exists(cfg) or roles:
        open(cfg, "w").write(config(tag, roles or "user,assistant"))
    key = os.path.join(d, "producer.key")
    if not os.path.exists(key):
        fd = os.open(key, os.O_WRONLY | os.O_CREAT, 0o600)
        os.write(fd, os.urandom(32))
        os.close(fd)
    for name, sock in (("memory", "memory.sock"), ("garden", "garden.sock")):
        pidfile = os.path.join(d, name + ".pid")
        if alive(pidfile) and os.path.exists(os.path.join(r, sock)):
            continue
        log = open(os.path.join(d, "logs", name + ".log"), "ab")
        p = subprocess.Popen([os.path.join(BIN, "paseka-" + name), "serve", "--config", cfg],
                             stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                             start_new_session=True)
        open(pidfile, "w").write(str(p.pid))
        for _ in range(600):
            if os.path.exists(os.path.join(r, sock)):
                break
            if p.poll() is not None:
                raise RuntimeError(f"paseka-{name} exited {p.returncode}; see {d}/logs/{name}.log")
            time.sleep(0.1)
        else:
            raise RuntimeError(f"paseka-{name} not ready")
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


def night(tag, max_runs=4):
    d = cdir(tag)
    cfg = os.path.join(d, "paseka.toml")
    runs = []
    for i in range(max_runs):
        t0 = time.time()
        p = subprocess.run([os.path.join(BIN, "paseka-engine"), "night", "--config", cfg],
                           capture_output=True, text=True)
        with open(os.path.join(d, "logs", "night.log"), "a") as f:
            f.write(f"=== run {i} at {time.strftime('%FT%TZ', time.gmtime())} exit {p.returncode} "
                    f"{time.time()-t0:.1f}s\n{p.stdout}\n--- stderr\n{p.stderr}\n")
        m = re.search(r"waiting (\d+)", p.stderr)
        waiting = int(m.group(1)) if m else None
        runs.append({"exit": p.returncode, "s": round(time.time() - t0, 1), "waiting": waiting,
                     "stderr": p.stderr[-1500:]})
        # A failed session or judge batch stays waiting for the next night, which retries it up to
        # the engine's GIVE_UP_AFTER (3) runs; rerun the night as the owner's timer would.
        if waiting is None or waiting == 0:
            break
    return {"runs": runs}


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
        r = up(tag, roles)
    elif cmd == "down":
        r = down(tag)
    elif cmd == "put":
        r = put(tag, argv[2])
    elif cmd == "night":
        r = night(tag)
    elif cmd == "search":
        r = search(tag, int(argv[2]), sys.stdin.read())
    else:
        raise SystemExit(__doc__)
    print(json.dumps(r, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1:])
