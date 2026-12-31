"""Play in the online arena from your own laptop.

    python -m lineshift connect --server https://<arena address> --token <team token> agent.py:Agent

or from a notebook:

    from lineshift.connect import play_online
    import agent
    play_online(agent.Agent, "https://<arena address>", "<team token>")

Your agent runs here, on your machine: use any library, model or data you like. The client asks the
server for work, runs your agent's reset/act and sends the answers back. A fresh agent is created for
every duel, exactly as in the final, so do not rely on state carried over between duels. The two
duels (legs) of a match run at the same time, each with its own agent object: keep your agent's state
on the object (self.x), not in module-level variables, which both legs would share.

Each quarterly decision has a deadline (shown in the message, 30 s by default); a late answer is
ignored and that quarter runs on your standing rules. If the client stops, the baseline agent takes
over your company for the rest of the match. Download your match logs with --logs to replay them with
`python -m lineshift check . --log <file>`.

The same client is what the "LineShift play" workflow (.github/workflows/play.yml) runs on GitHub
Actions when the arena starts an automatic run for your team: see docs/GAME.md.

Only the Python standard library is used. Proxies set in HTTPS_PROXY / HTTP_PROXY are honoured.
Connections are kept open and reused, so each decision costs one network round trip instead of a new
HTTPS handshake; two of them are used so both legs are answered at the same time.
"""
import base64
import gzip
import http.client
import json
import os
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request

# a kept-alive connection the server or a proxy has quietly closed: reconnect and send again
STALE = (http.client.RemoteDisconnected, http.client.CannotSendRequest, http.client.ResponseNotReady,
         BrokenPipeError, ConnectionResetError, ConnectionAbortedError)


class Client:
    def __init__(self, server, token, timeout=40.0, run=None):
        self.run = run                  # id of the arena's automatic run this client was started for, if any
        self.server = server.rstrip("/")
        self.token = token
        self.timeout = timeout
        u = urllib.parse.urlsplit(self.server)
        if u.scheme not in ("http", "https") or not u.hostname:
            raise SystemExit(f"--server must look like https://host, not {server!r}")
        self.https = u.scheme == "https"
        self.host, self.port = u.hostname, u.port or (443 if self.https else 80)
        self.base = u.path.rstrip("/")
        self.conn = None
        self.via_proxy = False

    def _connect(self):
        cls = http.client.HTTPSConnection if self.https else http.client.HTTPConnection
        proxy = urllib.request.getproxies().get("https" if self.https else "http")
        self.via_proxy = bool(proxy) and not urllib.request.proxy_bypass(self.host)
        if not self.via_proxy:
            return cls(self.host, self.port, timeout=self.timeout)
        p = urllib.parse.urlsplit(proxy if "://" in proxy else "http://" + proxy)
        auth = {}
        if p.username:
            cred = f"{urllib.parse.unquote(p.username)}:{urllib.parse.unquote(p.password or '')}"
            auth = {"Proxy-Authorization": "Basic " + base64.b64encode(cred.encode()).decode()}
        if self.https:                  # tunnel through the proxy with CONNECT, TLS end to end
            conn = cls(p.hostname, p.port or 8080, timeout=self.timeout)
            conn.set_tunnel(self.host, self.port, headers=auth)
            return conn
        conn = http.client.HTTPConnection(p.hostname, p.port or 8080, timeout=self.timeout)
        conn.proxy_headers = auth
        return conn

    def close(self):
        if self.conn is not None:
            try:
                self.conn.close()
            finally:
                self.conn = None

    def _exchange(self, method, path, data):
        if self.conn is None:
            self.conn = self._connect()
        target = self.base + path
        headers = {"Authorization": "Bearer " + self.token, "Content-Type": "application/json", "Accept-Encoding": "gzip"}
        if self.via_proxy and not self.https:
            target = self.server + path
            headers.update(getattr(self.conn, "proxy_headers", {}))
        self.conn.request(method, target, body=data, headers=headers)
        r = self.conn.getresponse()
        raw = r.read()
        if raw and (r.getheader("Content-Encoding") or "").lower() == "gzip":     # e.g. a match log, stored packed
            raw = gzip.decompress(raw)
        if r.will_close:
            self.close()
        return r, raw

    def _req(self, method, path, body=None):
        data = json.dumps(body, separators=(",", ":")).encode("utf-8") if body is not None else None
        for attempt in (0, 1):
            reused = self.conn is not None
            try:
                r, raw = self._exchange(method, path, data)
                break
            except STALE:
                self.close()
                if attempt or not reused:
                    raise
            except BaseException:
                self.close()
                raise
        if r.status == 429 and b"slow down" in (raw or b""):     # this team's token is sending too much: back off, retry
            time.sleep(min(60.0, float(r.getheader("Retry-After") or 30)))
            raise OSError("the arena asked this client to slow down")
        if r.status in (401, 429):      # 429: the same, and many wrong tokens have come from this network lately
            raise SystemExit("the server does not know this team token: check --token, or in a GitHub run the LINESHIFT_TOKEN secret"
                             + ("" if r.status == 401 else " (the arena has had many wrong tokens from your network: try again in 10 to 60 minutes)"))
        if r.status == 409:             # answer arrived after the deadline
            return {"accepted": False}
        if r.status >= 400:
            raise urllib.error.HTTPError(self.server + path, r.status, r.reason, r.headers, None)
        return json.loads(raw) if (r.getheader("Content-Type") or "").startswith("application/json") else raw

    def poll(self, wait=25):
        # "parallel": this client keeps one agent per leg, so the server may run both legs at once
        body = {"wait": wait, "parallel": True}
        if self.run:
            body["run"] = self.run
        if os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("GITHUB_REPOSITORY"):
            body["repo"] = os.environ["GITHUB_REPOSITORY"]     # on GitHub Actions: tell the arena which repository this is
        return self._req("POST", "/api/poll", body)

    def answer(self, seq, **kw):
        return self._req("POST", "/api/answer", dict(seq=seq, **kw))

    def bye(self):
        try:
            self._req("POST", "/api/bye", {})
        except Exception:
            pass

    def me(self):
        return self._req("GET", "/api/me")

    def log(self, match_id):
        return self._req("GET", f"/api/logs/{match_id}")


def _clean(x):
    """Make an action JSON-safe (numpy numbers, tuples) before sending it."""
    return json.loads(json.dumps(x, default=lambda o: o.item() if hasattr(o, "item") else list(o) if hasattr(o, "__iter__") else str(o)))


def _say(*a):
    print(*a, flush=True)


POLLERS = 2                     # one per leg: both legs of a match are answered at the same time


def play_online(make_agent, server, token, matches=None, say=_say, run=None):
    """Connect and play until stopped (or `matches` matches have finished). make_agent() returns a new agent.
    run: the id the arena gave an automatic run (the play workflow passes it on); the arena then lines up
    this run's matches and tells the client to stop when they are done."""
    c = Client(server, token)
    me = c.me()
    say(f"connected as {me['team']} (Elo {me['entry']['rating']:.0f}); waiting for a match...")
    st = {"done": 0, "agents": {}, "error": None, "lock": threading.Lock(), "stop": threading.Event()}
    workers = [threading.Thread(target=_worker, args=(Client(server, token, run=run), make_agent, matches, say, st), daemon=True)
               for _ in range(POLLERS)]
    try:
        for w in workers:
            w.start()
        while not st["stop"].is_set():          # short waits keep Ctrl-C working on Windows
            st["stop"].wait(0.5)
    finally:
        st["stop"].set()
        c.bye()                      # tell the server at once, so no new match is started for us
        end = time.time() + 5        # the bye ends their open polls; repeat it in case one polled again meanwhile
        for w in workers:
            w.join(max(0.0, end - time.time()))
        c.bye()
        c.close()
    if st["error"] is not None:
        raise st["error"]
    return st["done"]


NET_ERRORS = (urllib.error.URLError, OSError, TimeoutError, http.client.HTTPException)


def _send(c, seq, say, **kw):
    """Send an answer; retry brief network problems for a few seconds instead of giving up."""
    for attempt in range(4):
        try:
            return c.answer(seq, **kw)
        except NET_ERRORS as e:
            if attempt == 3:
                say(f"  could not send the answer ({e})")
                return {"accepted": False}
            time.sleep(0.5 * (attempt + 1))


def _worker(c, make_agent, matches, say, st):
    try:
        _loop(c, make_agent, matches, say, st)
    except BaseException as e:      # e.g. an unknown token: stop the client and report it from the main thread
        st["error"] = e
    finally:
        st["stop"].set()
        c.close()


def _loop(c, make_agent, matches, say, st):
    agents, lock, stop, backoff = st["agents"], st["lock"], st["stop"], 1.0
    while not stop.is_set():
        try:
            msg = c.poll()
            backoff = 1.0
        except NET_ERRORS as e:
            if stop.is_set():
                return
            say(f"connection problem ({e}); retrying in {backoff:.0f} s")
            stop.wait(backoff)
            backoff = min(30.0, backoff * 2)
            continue
        kind = msg.get("type")
        key = (msg.get("match"), msg.get("leg"))
        if kind == "idle":
            if msg.get("note") and not c.run and not agents:      # e.g. the daily practice limit: no use waiting
                say(msg["note"] + "; stopping")
                stop.set()
            continue
        if kind == "stop":
            if c.run and msg.get("run") == c.run:
                say("the arena has no more matches for this run; stopping")
                stop.set()
            continue
        if kind == "match":
            say(f"match {msg['match']} ({msg['mode']}) against {msg['opponent']}")
        elif kind == "reset":
            try:
                agent = make_agent()
                if hasattr(agent, "reset"):
                    agent.reset(msg["info"])
            except Exception as e:
                traceback.print_exc()
                _send(c, msg["seq"], say, ok=False, error=repr(e))
            else:
                with lock:
                    agents[key] = agent
                _send(c, msg["seq"], say, ok=True)
                say(f"  leg {msg['leg']} started")
        elif kind == "act":
            t0 = time.time()
            with lock:
                agent = agents.get(key)
            try:
                if agent is None:
                    raise RuntimeError(f"no agent for match {key[0]} leg {key[1]} (its reset failed)")
                action = _clean(agent.act(msg["obs"]) or {})
            except Exception as e:
                traceback.print_exc()
                r = _send(c, msg["seq"], say, error=repr(e))
            else:
                r = _send(c, msg["seq"], say, action=action)
            if not r.get("accepted"):
                say(f"  week {msg['obs'].get('week')}: " + (r["error"] if r.get("error") else
                    f"answer too late ({time.time() - t0:.1f} s, limit {msg['deadline_s']:.0f} s)"))
        elif kind == "result":
            sc = msg.get("score")
            with lock:
                for k in [k for k in agents if k[0] == msg["match"]]:
                    del agents[k]
                st["done"] += 1
                if matches is not None and st["done"] >= matches:
                    stop.set()
            say(f"match {msg['match']} finished: " + (msg.get("note") or "void" if sc is None else {1.0: "won", 0.5: "drawn", 0.0: "lost"}.get(sc, f"score {sc}"))
                + (f", Elo {msg['elo'][0]:.0f} -> {msg['elo'][1]:.0f}" if msg.get("elo") else "")
                + (f", decisions {msg['decisions']}" if msg.get("decisions") else ""))


def download_logs(server, token, folder="match_logs", say=_say):
    c = Client(server, token)
    os.makedirs(folder, exist_ok=True)
    n = 0
    for m in c.me()["matches"]:
        path = os.path.join(folder, f"{m['id']}.jsonl")
        if os.path.exists(path):
            continue
        try:
            data = c.log(m["id"])
        except urllib.error.HTTPError:
            continue
        with open(path, "wb") as f:
            f.write(data if isinstance(data, bytes) else json.dumps(data).encode())
        n += 1
    say(f"{n} new match logs in {folder}/")
    return n


def main(args):
    if args.logs:
        download_logs(args.server, args.token, args.logs)
        return 0
    from .scoring import load_agent
    try:
        play_online(lambda: load_agent(args.agent), args.server, args.token, matches=args.matches, run=getattr(args, "run", None) or None)
    except KeyboardInterrupt:
        print("stopped")
    return 0
