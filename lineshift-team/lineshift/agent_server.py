"""Agent side of the stdio protocol (see lineshift/remote.py).

    python -m lineshift.agent_server agent.py:Agent

Reads one JSON message per line from standard input and answers on standard output. Anything the
agent prints is redirected to standard error so it cannot break the protocol.
"""
import json
import sys
import traceback


def serve(spec):
    proto_out = sys.stdout
    sys.stdout = sys.stderr            # team prints go to stderr
    from .scoring import load_agent
    agent = None

    def send(msg):
        proto_out.write(json.dumps(msg, separators=(",", ":")) + "\n")
        proto_out.flush()

    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            send({"error": "bad message"})
            continue
        kind = msg.get("type")
        if kind == "close":
            break
        try:
            if kind == "reset":
                agent = load_agent(spec)
                if hasattr(agent, "reset"):
                    agent.reset(msg.get("info") or {})
                send({"ok": True})
            elif kind == "act":
                action = agent.act(msg.get("obs") or {}) if agent else {}
                json.dumps(action)     # must be JSON-serialisable
                send({"action": action or {}})
            else:
                send({"error": f"unknown message type {kind!r}"})
        except Exception as e:
            traceback.print_exc(file=sys.stderr)
            send({"error": repr(e)[:500]})


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: python -m lineshift.agent_server path/agent.py:Agent", file=sys.stderr)
        sys.exit(2)
    serve(sys.argv[1])
