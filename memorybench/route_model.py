#!/usr/bin/env python3
"""Checks that gateway routes run the models a MemoryBench run names, before the run starts.

  route_model.py ROUTE=MODEL...

Asks each route one short C4G turn at PSTACK_GATEWAY and prints {route: model}. The gateway's HTTP front, which
MemoryBench talks to, answers with the name it was asked for; the C4G stream names the model that ran. Exits 1 when a
route runs another model or gives no answer.
"""
import http.client, json, os, socket, sys, time

GATEWAY = os.environ.get("PSTACK_GATEWAY", "/run/user/%d/qb-gateway/gateway.sock" % os.getuid())
TRIES = 6


class Unix(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(120)
        self.sock.connect(GATEWAY)


def turn(route: str, attempt: int) -> dict:
    """The last event of the turn: a stop with its model, or an error."""
    body = {"route": route, "max_tokens": 1024, "request_id": f"route-model-{os.getpid()}-{route}-{attempt}"[-64:],
            "messages": [{"role": "user", "content": [{"type": "text", "text": "Reply with OK."}]}]}
    conn = Unix("gateway")
    try:
        conn.request("POST", "/v1/model/turn", json.dumps(body), {"Content-Type": "application/json"})
        answer = conn.getresponse()
        lines = answer.read().split(b"\n")
        last = json.loads([x for x in lines if x.strip()][-1])
    finally:
        conn.close()
    return last if last.get("type") == "stop" else {"error": last.get("error", last)}


def model_of(route: str) -> str:
    for n in range(1, TRIES + 1):
        try:
            said = turn(route, n)
        except (OSError, http.client.HTTPException, ValueError, IndexError) as e:
            said = {"error": {"message": f"{type(e).__name__}: {e}", "retryable": True}}
        if "error" not in said:
            return said.get("model") or "a model the gateway does not name"
        error = said["error"]
        if n == TRIES or not (isinstance(error, dict) and error.get("retryable")):
            raise SystemExit(f"route_model.py: route {route} gives no answer: {json.dumps(error)[:300]}")
        time.sleep(min(30, 2 ** n))


def main(argv: list[str]) -> int:
    pairs = [a.partition("=") for a in argv]
    if not pairs or not all(r and m for r, _, m in pairs):
        raise SystemExit("usage: route_model.py ROUTE=MODEL...")
    ran = {route: model_of(route) for route in dict.fromkeys(r for r, _, _ in pairs)}
    wrong = [f"route {r} runs {ran[r]}, not {m}" for r, _, m in pairs if ran[r] != m]
    if wrong:
        raise SystemExit("route_model.py: " + "; ".join(wrong))
    print(json.dumps(ran))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
