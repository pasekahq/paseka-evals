"""BitLaunch helpers for the soak machine. Every call goes through bl.sh, which reads the token
at call time; nothing here sees, prints or stores it.

usage:
  bl.py key-create            ephemeral ed25519 key in $SOAK_STATE/ssh/, registered as PREFIX without
                              its last dash
  bl.py key-delete            deletes that key from the account and the private key locally
  bl.py create ROLE PLAN HOST IMAGE REGION
                              one server named PREFIX + ROLE; id appended to servers.created
  bl.py ip ID                 the server's IPv4 once it has one (polls up to 10 min)
  bl.py list                  servers named PREFIX* (ours or not) with status, and the balance
  bl.py teardown [ID ...]     destroys our servers (all of servers.created by default), retrying,
                              then checks via GET servers that none is left; exit 1 if any is
  bl.py balance               the account's balance and costPerHr (for the cost ledger)

Rules kept here: only names starting with enc-bench-; never a DELETE of an id we did not create;
the ledger files are append-only.
"""

from __future__ import annotations

import datetime
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
# Local state (ssh key, append-only ledgers), outside version control.
D = os.environ.get("SOAK_STATE") or os.path.join(HERE, "state")
os.makedirs(D, mode=0o700, exist_ok=True)
# Only servers with this name prefix are created, listed and destroyed, and only ids in the ledger.
PREFIX = os.environ.get("BL_PREFIX", "enc-bench-soak-")
KEY_NAME = PREFIX.rstrip("-")
SSH_DIR = os.path.join(D, "ssh")
CREATED = os.path.join(D, "servers.created")
DESTROYED = os.path.join(D, "servers.destroyed")
KEYS = os.path.join(D, "keys.created")


def now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def call(method: str, path: str, body: dict | None = None) -> tuple[str, str]:
    out = subprocess.run(
        [os.path.join(HERE, "bl.sh"), method, path],
        input=json.dumps(body) if body is not None else None,
        capture_output=True, text=True, check=False,
    ).stdout
    resp, _, code = out.rpartition("\nHTTP ")
    return code.strip(), resp


def log(path: str, line: str) -> None:
    with open(path, "a", encoding="utf-8") as f:
        f.write(line.rstrip("\n") + "\n")


def created_ids() -> list[str]:
    if not os.path.exists(CREATED):
        return []
    ids = []
    for line in open(CREATED, encoding="utf-8"):
        sid = line.split("\t")[0]
        if sid not in ("", "None"):
            ids.append(sid)
    return ids


def servers() -> dict[str, dict] | None:
    code, body = call("GET", "servers")
    if code != "200":
        return None
    return {s["id"]: s for s in json.loads(body)}


def key_create() -> int:
    os.makedirs(SSH_DIR, mode=0o700, exist_ok=True)
    key = os.path.join(SSH_DIR, "id_soak")
    if not os.path.exists(key):
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", KEY_NAME, "-f", key],
                       check=True)
    content = open(key + ".pub", encoding="utf-8").read().strip()
    # Assumption (not kept from E10r, check the answer): POST ssh-keys {name, content}.
    code, body = call("POST", "ssh-keys", {"name": KEY_NAME, "content": content})
    kid = None
    try:
        kid = json.loads(body).get("id")
    except ValueError:
        pass
    log(KEYS, f"{kid}\t{KEY_NAME}\tPOST {now()}\tHTTP {code}")
    print(code, kid)
    with open(os.path.join(SSH_DIR, "config"), "w", encoding="utf-8") as f:
        f.write(
            "Host *\n  User root\n"
            f"  IdentityFile {key}\n  IdentitiesOnly yes\n"
            f"  UserKnownHostsFile {SSH_DIR}/known_hosts\n  StrictHostKeyChecking accept-new\n"
            "  ServerAliveInterval 30\n  ServerAliveCountMax 10\n  ConnectTimeout 20\n"
            f"  ControlMaster auto\n  ControlPath {SSH_DIR}/cm-%C\n  ControlPersist 600\n"
        )
    return 0 if code in ("200", "201") and kid else 1


def key_id() -> str:
    ids = [l.split("\t")[0] for l in open(KEYS, encoding="utf-8") if not l.startswith("None")]
    if not ids:
        raise SystemExit("no key id in keys.created")
    return ids[-1]


def key_delete() -> int:
    kid = key_id()
    code, body = call("DELETE", f"ssh-keys/{kid}")
    log(KEYS, f"{kid}\t{KEY_NAME}\tDELETE {now()}\tHTTP {code}\t{body.strip()[:200]}")
    code2, body2 = call("GET", "ssh-keys")
    left = [k for k in json.loads(body2) if k.get("id") == kid] if code2 == "200" else None
    for name in ("id_soak", "id_soak.pub"):
        p = os.path.join(SSH_DIR, name)
        if os.path.exists(p):
            os.remove(p)
    print("delete", code, "still listed:", left)
    return 0 if left == [] else 1


def create(role: str, plan: str, host: str, image: str, region: str) -> int:
    name = PREFIX + role
    body = {"server": {"name": name, "hostID": int(host), "hostImageID": image, "sizeID": plan,
                       "regionID": region, "sshKeys": [key_id()]}}
    t = now()
    code, resp = call("POST", "servers", body)
    sid = None
    try:
        j = json.loads(resp)
        sid = j.get("id") if isinstance(j, dict) else None
    except ValueError:
        pass
    log(CREATED, f"{sid}\t{name}\t{plan}\thost{host}\t{region}\tPOST {t}\tHTTP {code}")
    print(code, sid, resp[:400])
    return 0 if sid else 1


def ip(sid: str) -> int:
    assert sid in created_ids(), sid
    for _ in range(60):
        live = servers()
        s = (live or {}).get(sid)
        if s and s.get("ipv4"):
            print(s["ipv4"])
            return 0
        time.sleep(10)
    return 1


def listing() -> int:
    live = servers()
    if live is None:
        print("GET servers failed")
        return 1
    for sid, s in live.items():
        if s.get("name", "").startswith(PREFIX):
            print(sid, s.get("name"), s.get("status"), s.get("ipv4"), "ours" if sid in created_ids() else "NOT OURS")
    code, body = call("GET", "user")
    if code == "200":
        u = json.loads(body)
        print("balance", u.get("balance"), "costPerHr", u.get("costPerHr"))
    return 0


def teardown(ids: list[str]) -> int:
    mine = created_ids()
    ids = ids or mine
    for sid in ids:
        assert sid in mine, f"{sid} was not created by this task"
        for _ in range(8):
            live = servers()
            if live is not None and sid not in live:
                print(sid, "gone")
                break
            if live is not None:
                assert live[sid]["name"].startswith(PREFIX), live[sid]["name"]
            code, body = call("DELETE", f"servers/{sid}")
            log(DESTROYED, f"{sid}\tDELETE {now()}\tHTTP {code}\t{body.strip()[:200]}")
            print(sid, "DELETE", code)
            time.sleep(20 if code == "429" else 6)
    live = servers()
    left = [sid for sid in mine if live is None or sid in live]
    print("left:", left)
    return 0 if not left else 1


def balance() -> int:
    code, body = call("GET", "user")
    if code != "200":
        return 1
    u = json.loads(body)
    line = f"{now()}\tbalance {u.get('balance')}\tcostPerHr {u.get('costPerHr')}"
    log(os.path.join(D, "balance.log"), line)
    print(line)
    return 0


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    cmd, rest = argv[0], argv[1:]
    if cmd == "key-create":
        return key_create()
    if cmd == "key-delete":
        return key_delete()
    if cmd == "create" and len(rest) == 5:
        return create(*rest)
    if cmd == "ip" and len(rest) == 1:
        return ip(rest[0])
    if cmd == "list":
        return listing()
    if cmd == "teardown":
        return teardown(rest)
    if cmd == "balance":
        return balance()
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
