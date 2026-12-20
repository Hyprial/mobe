"""Interop harness: Rust zenoh 1.9.0 (pyo3 cdylib `zspike`) <-> Python eclipse-zenoh 1.9.0.

Every case runs in TWO separate processes, one per implementation, over tcp/127.0.0.1 or
unixsock-stream. The parent launches both children concurrently, they coordinate ONLY through
zenoh itself, and each reports what it observed as one JSON line on stdout. The parent — never
the children — computes the verdict by cross-checking the two observations.

Fencing rule (a pub/sub barrier cannot be "send then listen"):
    each side FIRST subscribes to `spike/fence/**`, THEN does anything that may make the peer
    send. Fence waits are satisfied by the number of observations of a fence key since the
    fence subscription was declared, so an early signal is never lost.

    A raised fence is REPEATED (every 200 ms, by every wait/collect loop of its side) until the
    peer confirms it no longer needs us (READ): with scouting off the two peers need ~1-2 s to
    exchange their declarations, so a signal published exactly once can be dropped by a peer that
    is not subscribed yet. Fences are therefore LEVELS (sets of keys seen), never counters.

    Invariant: every blocking wait is a loop of short slices + `f.tick()`, so a side that waits
    keeps draining and repeating. The only non-sliced calls are the Rust `get()`s (5 s timeout);
    they run after the peer's queryables are known to be declared (fence), so nothing can be lost.

Runtime facts (eclipse-zenoh 1.9.0, measured; its .pyi stubs disagree in places):
    * `Handler.try_recv()` -> None means OPEN-AND-EMPTY; a closed channel RAISES ZError.
    * `Session.info` is a property (a fresh SessionInfo per access); the fields of
      Transport/Link/TransportEvent/LinkEvent are properties; `str(SampleKind.PUT)` is
      "SampleKind.PUT" (compare against the enum member, not a string).

Child protocol (argv):  interop.py child <rust|py> <case> <transport> <endpoint> <listen|connect> <tag> [disjoint]
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import traceback

OCTET = "application/octet-stream"
JSON_ENC = "application/json"
SECRET_PAYLOAD = bytes(range(256)) * 4 + "interop-共享-🐌".encode()  # 1 KiB + non-ASCII tail
JSON_PAYLOAD = b'{"k":1,\xc2\xb5"n":[1,2,3]}'

# Fence key expressions: plain pub/sub used as barriers.
F_RUST_READY = "spike/fence/rust-ready"
F_PY_READY = "spike/fence/py-ready"
F_RUST_DONE = "spike/fence/rust-done"
F_PY_DONE = "spike/fence/py-done"
# End-of-case handshake. It takes TWO rounds (like TCP's three-way handshake): "peer-ALIVE received"
# only proves the peer has finished its work, not that it will still be there when we read
# `peers_zid()`. Each side may exit only once the peer has ACKed its ALIVE.
F_RUST_ALIVE = "spike/fence/rust-alive"
F_PY_ALIVE = "spike/fence/py-alive"
# "I have read everything I needed from the peer" -> the peer may exit.
F_RUST_READ = "spike/fence/rust-read"
F_PY_READ = "spike/fence/py-read"
FENCE_KE = "spike/fence/**"

# Data plane.
K_DATA = "spike/data/**"
K_DATA_RUST = "spike/data/from-rust"
K_DATA_PY = "spike/data/from-py"
K_Q_RUST = "spike/q/rust"      # rust queryable's declared (concrete) key
K_Q_PY = "spike/q/py"          # python queryable's declared (concrete) key
K_Q_GLOB = "spike/q/**"
K_Q_PY_CONCRETE = "spike/q/py/concrete-1"  # a concrete key matching K_Q_GLOB
K_LIVE = "spike/live/**"
K_LIVE_RUST = "spike/live/rust"
K_LIVE_PY = "spike/live/py"

WAIT = 12.0  # seconds: generic fence timeout


def make_config(endpoint: str, listen: bool) -> dict:
    """Zenoh peer config: scouting (multicast + gossip) off, explicit listen/connect only.

    `endpoint` carries its protocol (`tcp/<host>:<port>` or `unixsock-stream/<abs path>`)."""
    return {
        "mode": "peer",
        "connect": {"endpoints": [] if listen else [endpoint]},
        "listen": {"endpoints": [endpoint] if listen else []},
        "scouting": {"multicast": {"enabled": False}, "gossip": {"enabled": False}},
    }


def child_argv() -> dict:
    a = sys.argv[2:]
    return dict(
        role=a[0],
        case=a[1],
        transport=a[2],
        endpoint=a[3],
        listen=a[4] == "listen",
        tag=a[5],
        disjoint=(len(a) > 6 and a[6] == "disjoint"),
    )


# =============================================================================== RUST
class Fence:
    """LEVEL-based fence over plain pub/sub (`spike/fence/**`), shared by both sides.

    A fence key means "the peer has reached <state>". `seen` is a SET of keys observed, never a
    counter: signals are re-published, so counting them would not mean anything. Each side first
    subscribes to the whole fence key space, then may raise signals at any time.

    `side` supplies the two operations the two implementations name differently:
        recv(timeout_s) -> (key, payload) | None
        put(key, payload)
    """

    def __init__(self, side, own_alive: str, peer_alive: str, own_read: str, peer_read: str) -> None:
        self.side = side
        self.seen: set[str] = set()
        self.raised: list[str] = []   # own signals, in order; re-published until the peer is done
        self._own_alive, self._peer_alive = own_alive, peer_alive
        self._own_read, self._peer_read = own_read, peer_read
        self._next_rep = 0.0

    def _drain(self, timeout_s: float) -> None:
        ev = self.side.recv(timeout_s)
        while ev is not None:
            self.seen.add(ev[0])
            ev = self.side.recv(0.0)

    def tick(self, dt: float = 0.05) -> None:
        """House-keeping to call while blocked on something else."""
        self._drain(dt)
        # Repeat ALL our signals until the peer confirms it no longer needs us (READ). Stopping at
        # the peer's ALIVE is not enough: the peer may never have received OUR ALIVE.
        if self._peer_read not in self.seen and time.monotonic() >= self._next_rep:
            for k in self.raised:
                self.side.put(k, b"1")
            self._next_rep = time.monotonic() + 0.2

    def put(self, key: str) -> None:
        self.side.put(key, b"1")
        self.raised.append(key)

    def wait(self, key: str, timeout: float = WAIT) -> None:
        deadline = time.monotonic() + timeout
        while key not in self.seen:
            left = deadline - time.monotonic()
            if left <= 0:
                raise AssertionError(f"fence {key} not received within {timeout}s (seen {sorted(self.seen)})")
            self.tick(min(left, 0.05))

    def finish(self, read):
        """End-of-case handshake. `read()` is a callback that must run while the peer is STILL
        ALIVE (here: read the peer list); its result is returned. Neither process exits before the
        other one has run `read()`:

            A --ALIVE--> B ;  A <--ALIVE-- B     both sides have finished the case's work
            A --READ-->  B ;  A <--READ--  B     each side ran read() and tells the peer "you may exit"

        An ack of the ALIVE alone is not enough: "the peer got my ALIVE" does not mean "the peer
        is done using me" (measured: without the READ round the python side saw [] in ~2/3 runs).
        """
        self.put(self._own_alive)
        self.wait(self._peer_alive, timeout=WAIT)
        out = read()
        self.put(self._own_read)
        self.wait(self._peer_read, timeout=WAIT)
        self._drain(0.02)
        return out


def rust_side(a: dict) -> dict:
    sys.path.insert(0, os.environ["ZSPIKE_MOD"])
    import zspike  # type: ignore

    s = zspike.Session(json.dumps(make_config(a["endpoint"], a["listen"])))
    r: dict = {"zid": s.zid()}
    fsub = s.declare_subscriber(FENCE_KE)  # subscribed to every fence BEFORE anything else happens

    class _RustSide:
        recv = staticmethod(lambda t: (lambda e: None if e is None else (e[1], bytes(e[2])))(fsub.recv(timeout_ms=int(t * 1000))))
        put = staticmethod(lambda k, v: s.put(k, bytes(v), OCTET))

    f = Fence(_RustSide, F_RUST_ALIVE, F_PY_ALIVE, F_RUST_READ, F_PY_READ)

    def collect(sub, n: int, timeout: float = WAIT) -> list:
        out = []
        deadline = time.monotonic() + timeout
        while len(out) < n:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            f.tick(0.02)  # keeps repeating our fences until the peer has answered
            ev = sub.recv(timeout_ms=100)
            if ev is not None:
                out.append([ev[0], ev[1], list(ev[2]), ev[3]])
        return out

    case = a["case"]
    if case == "sub":
        sub = s.declare_subscriber(K_DATA)
        f.put(F_RUST_READY)
        r["samples"] = collect(sub, 2)
    elif case == "pub":
        f.wait(F_PY_READY)
        s.put(K_DATA_RUST, SECRET_PAYLOAD, OCTET)
        s.put(K_DATA_RUST, JSON_PAYLOAD, JSON_ENC)
        f.put(F_RUST_DONE)
        time.sleep(0.3)
    elif case == "qable":
        q = s.declare_queryable(K_Q_RUST, complete=True)
        f.put(F_RUST_READY)
        # Serve EVERY query until python says it is done (a queryable is long-lived: the python
        # side sends one get per consolidation/target combo).
        queries, disjoint, deadline = [], "not-tried", time.monotonic() + WAIT + 8.0
        while F_PY_DONE not in f.seen:
            if time.monotonic() > deadline:
                break
            f.tick(0.02)  # keeps fences flowing
            h = q.recv(timeout_ms=50)
            if h is None:
                continue
            queries.append({
                "key_expr": h.key_expr,
                "selector": h.selector,
                "payload": list(h.payload()),
                "encoding": h.encoding(),
            })
            if a["disjoint"] and len(queries) == 1:
                # MEASURED RULE: a reply key must intersect the query key. A sub-key of the
                # CONCRETE query key does not -> zenoh refuses it on the replier side (and the
                # querier never sees it). The handle stays usable afterwards.
                try:
                    h.reply(K_Q_RUST + "/answer", b"x", OCTET)
                    disjoint = "ACCEPTED"
                except Exception as e:  # noqa: BLE001
                    disjoint = f"REFUSED: {type(e).__name__}: {str(e)[:220]}"
            # Reply under the CONCRETE key = the queryable's declared key.
            h.reply(K_Q_RUST, SECRET_PAYLOAD, OCTET)
            # MEASURED: the queryable's "final response" is sent when the Query is DROPPED. Without
            # close() the python querier's get() runs to its timeout and also receives a `Timeout`
            # error reply (A/B: keep -> 1501 ms + Timeout; close() -> ~301 ms, data only).
            h.close()
        r["queries"] = queries
        r["disjoint_reply"] = disjoint
        f.wait(F_PY_DONE, timeout=WAIT)  # returns at once if the loop above already saw it
    elif case == "querier":
        f.wait(F_PY_READY)
        time.sleep(0.3)  # let the python queryables finish declaring
        r["replies"] = {}
        for cons in ("auto", "none"):
            for tgt in ("all", "best_matching"):
                # `encoding` describes the query payload; without it zenoh uses its default `zenoh/bytes`
                # (MEASURED: the python queryable then reports `zenoh/bytes` instead of octet-stream).
                rows = s.get(K_Q_PY + "?flag=1", SECRET_PAYLOAD, 5000, cons, tgt, OCTET)
                r["replies"][f"{cons}/{tgt}"] = [[k, list(p), e] for (k, p, e) in rows]
        rows = s.get(K_Q_GLOB, None, 5000, "none", "all")
        r["replies_glob"] = [[k, list(p), e] for (k, p, e) in rows]
        if a["disjoint"]:
            # Negative control (cross-process): python's `spike/dis` queryable tries to reply on the
            # sub-key `spike/dis/answer`, which does not intersect the concrete query key -> zenoh
            # refuses it on the REPLIER side, and the querier must receive NO reply.
            rows = s.get("spike/dis", None, 2500, "none", "all")
            r["disjoint_replies"] = [[k, list(p), e] for (k, p, e) in rows]
        f.put(F_RUST_DONE)
    elif case == "live_declare":
        f.wait(F_PY_READY)  # python's liveliness subscriber exists
        # A fence proves only that the peer sees the FENCE subscription, not subscriptions declared
        # later: their declarations travel independently. Leave a margin before declaring the token,
        # otherwise the subscriber can miss the token's PUT (measured: 1 of 2 runs saw only DELETE).
        time.sleep(0.3)
        tok = s.declare_liveliness(K_LIVE_RUST)
        f.put(F_RUST_READY)  # "rust's token exists"
        f.wait(F_PY_DONE)  # python observed PUT + get, and asks for the undeclare
        del tok  # undeclare -> the peer must see DELETE
        f.put(F_RUST_DONE)
        time.sleep(1.0)  # keep the session alive until python has seen the DELETE
    elif case == "live_watch":
        sub = s.declare_liveliness_subscriber(K_LIVE, history=True)
        f.put(F_RUST_READY)  # "rust's subscriber exists": python may declare its token
        f.wait(F_PY_READY)  # ... python declared it
        time.sleep(0.3)
        r["get_while"] = sorted(s.liveliness_get(K_LIVE, 2000))
        f.put(F_RUST_DONE)  # "rust saw it: you may undeclare"
        f.wait(F_PY_DONE)  # python undeclared
        time.sleep(1.0)  # let the DELETE propagate
        r["events"] = collect(sub, 2, timeout=4.0)
        r["get_after"] = sorted(s.liveliness_get(K_LIVE, 2000))
    elif case == "live_history":
        # Python declares its token FIRST; Rust then subscribes with history=True.
        f.put(F_RUST_READY)  # "rust is here": python may declare its token
        f.wait(F_PY_READY)  # ... python declared it
        time.sleep(0.3)
        sub = s.declare_liveliness_subscriber(K_LIVE, history=True)
        r["history_events"] = collect(sub, 1, timeout=5.0)
        r["get"] = sorted(s.liveliness_get(K_LIVE, 3000))
        f.put(F_RUST_DONE)
    elif case == "events":
        tl = s.transport_events_listener(history=True)
        ll = s.link_events_listener(history=True)
        f.put(F_RUST_READY)  # "rust's listeners exist"
        f.wait(F_PY_READY)
        time.sleep(0.5)  # transport/link events arrive asynchronously, shortly after the connection
        r["transport_events"] = _drain(tl)
        r["link_events"] = _drain(ll)
    else:
        raise AssertionError(f"rust: unknown case {case}")
    # the peer list is read INSIDE the handshake, i.e. while python is still alive
    r["peers_zid"] = f.finish(s.peers_zid)
    return r


def _drain(reader, n: int = 32, ms: int = 300) -> list:
    out = []
    for _ in range(n):
        ev = reader.recv(timeout_ms=ms)
        if ev is None:
            break
        out.append(ev)
    return out


# =============================================================================== PYTHON
def _recv_until_closed(handler, f, max_idle: float = 8.0):
    """Yield from a pyo3 channel handler until zenoh CLOSES it (end of the get).

    `try_recv()` returns None while the channel is open but empty and raises
    ZError("channel is empty and closed") once closed -> None is NOT the end.
    `f.tick()` keeps the fences flowing while we wait: a get can legitimately take seconds
    (e.g. the peer's queryable has not closed the query yet -> the get ends at its timeout)."""
    idle_since = time.monotonic()
    while True:
        try:
            rep = handler.try_recv()
        except Exception:  # noqa: BLE001 - "channel is empty and closed": the real end
            return
        if rep is None:
            if time.monotonic() - idle_since > max_idle:
                return
            f.tick(0.005)
            continue
        idle_since = time.monotonic()
        yield rep


def py_side(a: dict) -> dict:
    import zenoh

    s = zenoh.open(zenoh.Config.from_json5(json.dumps(make_config(a["endpoint"], a["listen"]))))
    r: dict = {"zid": str(s.zid())}
    fsub = s.declare_subscriber(FENCE_KE)  # subscribed to every fence BEFORE anything else happens

    def _py_recv(timeout_s: float):
        deadline = time.monotonic() + timeout_s
        while True:
            try:
                ev = fsub.handler.try_recv()
            except Exception:  # noqa: BLE001 - "channel is empty and closed" (session gone)
                return None
            if ev is not None:
                return str(ev.key_expr), bytes(ev.payload.to_bytes())
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.002)

    class _PySide:
        recv = staticmethod(_py_recv)
        put = staticmethod(lambda k, v: s.put(k, bytes(v), encoding=zenoh.Encoding(OCTET)))

    f = Fence(_PySide, F_PY_ALIVE, F_RUST_ALIVE, F_PY_READ, F_RUST_READ)

    def collect(sub, n: int, timeout: float = WAIT) -> list:
        out = []
        deadline = time.monotonic() + timeout
        while len(out) < n:
            if time.monotonic() > deadline:
                break
            f.tick()  # keeps repeating our fences until the peer has answered
            ev = sub.handler.try_recv()
            if ev is not None:
                out.append([str(ev.kind).rsplit(".", 1)[-1], str(ev.key_expr),
                            list(bytes(ev.payload.to_bytes())), str(ev.encoding)])
        return out

    case = a["case"]
    if case == "sub":
        f.wait(F_RUST_READY)
        s.put(K_DATA_PY, SECRET_PAYLOAD, encoding=OCTET)
        s.put(K_DATA_PY, JSON_PAYLOAD, encoding=zenoh.Encoding(JSON_ENC))
        time.sleep(0.3)
    elif case == "pub":
        sub = s.declare_subscriber(K_DATA)
        f.put(F_PY_READY)
        r["samples"] = collect(sub, 2)
    elif case == "qable":
        f.wait(F_RUST_READY)
        time.sleep(0.2)
        r["replies"] = {}
        for cons_name in ("auto", "none"):
            cons = zenoh.ConsolidationMode.AUTO if cons_name == "auto" else zenoh.ConsolidationMode.NONE
            for tgt_name in ("all", "best_matching"):
                tgt = zenoh.QueryTarget.ALL if tgt_name == "all" else zenoh.QueryTarget.BEST_MATCHING
                rows = []
                # timeout 2 s: with the rust queryable closing each query a get returns in ~20 ms
                # (measured), so a run to the timeout means a regression and shows up quickly.
                replies = s.get(K_Q_RUST + "?flag=1", target=tgt, consolidation=cons, payload=SECRET_PAYLOAD,
                                encoding=zenoh.Encoding(OCTET), timeout=2.0)
                for rep in _recv_until_closed(replies, f):
                    sm = rep.ok
                    if sm is not None:
                        rows.append([str(sm.key_expr), list(bytes(sm.payload.to_bytes())), str(sm.encoding)])
                        continue
                    err = rep.err
                    # An error reply (e.g. "Timeout") is flagged the same way as on the rust side.
                    rows.append(["<err>" if err is None else "", [] if err is None else list(bytes(err.payload.to_bytes())),
                                 "<reply_err:malformed>" if err is None else f"<reply_err:{err.encoding}>"])
                r["replies"][f"{cons_name}/{tgt_name}"] = rows
        f.put(F_PY_DONE)  # "no more queries": the rust queryable may stop serving
    elif case == "querier":
        queries: list = []

        def on_query(q: zenoh.Query) -> None:
            queries.append(
                {
                    "key_expr": str(q.key_expr),
                    "selector": str(q.selector),
                    "payload": None if q.payload is None else list(bytes(q.payload.to_bytes())),
                    "encoding": None if q.encoding is None else str(q.encoding),
                }
            )
            q.reply(K_Q_PY, SECRET_PAYLOAD, encoding=OCTET)

        def on_query_glob(q: zenoh.Query) -> None:
            # This queryable is declared on `spike/q/**`, so it ALSO receives the queries aimed at
            # the concrete key `spike/q/py`. A reply must intersect the query key: answer under the
            # query's own key, and use a fresh concrete key only for a real glob query.
            key = K_Q_PY_CONCRETE if "*" in str(q.key_expr) else str(q.key_expr)
            q.reply(key, SECRET_PAYLOAD, encoding=OCTET)

        disjoint = "not-tried"

        def on_query_disjoint(q: zenoh.Query) -> None:
            nonlocal disjoint
            try:
                q.reply("spike/dis/answer", b"x", encoding=OCTET)
                disjoint = "ACCEPTED"
            except Exception as e:  # noqa: BLE001
                disjoint = f"REFUSED: {type(e).__name__}: {str(e)[:220]}"

        keep = [  # declared entities are undeclared on drop: keep them alive for the whole case
            s.declare_queryable(K_Q_PY, on_query, complete=True),
            s.declare_queryable(K_Q_GLOB, on_query_glob, complete=True),
            s.declare_queryable("spike/dis", on_query_disjoint, complete=True),
        ]
        f.put(F_PY_READY)
        f.wait(F_RUST_DONE, timeout=WAIT + 8.0)  # rust did all its queries (incl. the `spike/dis` one)
        time.sleep(0.2)
        r["queries"] = queries
        r["disjoint_reply"] = disjoint
        # MEASURED (eclipse-zenoh 1.9.0): a CALLBACK-style entity runs its callback on a NON-DAEMON
        # `threading.Thread` ("pyo3-closure", one per entity). Dropping the handle does NOT end that
        # thread, and interpreter shutdown joins all non-daemon threads -> the process hangs forever
        # after main() returns. Only undeclare() / session.close() ends it.
        for q in keep:
            q.undeclare()
    elif case == "live_declare":
        sub = s.liveliness().declare_subscriber(K_LIVE)
        f.put(F_PY_READY)  # "python's liveliness subscriber exists": rust may declare its token
        f.wait(F_RUST_READY)  # ... rust declared it
        time.sleep(0.3)
        got = [str(rep.ok.key_expr) for rep in _recv_until_closed(s.liveliness().get(K_LIVE, timeout=3.0), f)
               if rep.ok is not None]
        r["get_while"] = sorted(got)
        f.put(F_PY_DONE)  # "seen: you may undeclare"
        r["events"] = collect(sub, 2, timeout=8.0)  # PUT (token) ... DELETE (after undeclare)
    elif case == "live_watch":
        f.wait(F_RUST_READY)  # rust's subscriber exists
        tok = s.liveliness().declare_token(K_LIVE_PY)
        f.put(F_PY_READY)  # "the token exists"
        f.wait(F_RUST_DONE)  # rust saw PUT (+ get)
        tok.undeclare()
        f.put(F_PY_DONE)  # "undeclared"
        time.sleep(0.5)
    elif case == "live_history":
        f.wait(F_RUST_READY)  # rust is here
        tok = s.liveliness().declare_token(K_LIVE_PY)
        f.put(F_PY_READY)  # "the token exists": rust may now subscribe with history=True
        f.wait(F_RUST_DONE)
        tok.undeclare()
    elif case == "events":
        tevl = s.info.declare_transport_events_listener(history=True)  # `info` is a property
        levl = s.info.declare_link_events_listener(history=True)
        f.put(F_PY_READY)  # "python's listeners exist"
        f.wait(F_RUST_READY)
        time.sleep(0.5)  # transport/link events arrive asynchronously, shortly after the connection
        r["transport_events"] = _py_drain(tevl, f)
        r["link_events"] = _py_drain(levl, f)
        f.put(F_PY_DONE)
    else:
        raise AssertionError(f"py: unknown case {case}")
    # the peer list is read INSIDE the handshake, i.e. while rust is still alive
    r["peers_zid"] = f.finish(lambda: sorted(str(z) for z in s.info.peers_zid()))
    return r


def _py_drain(listener, f, n: int = 32, timeout: float = 0.5) -> list:
    out = []
    deadline = time.monotonic() + timeout
    while len(out) < n and time.monotonic() < deadline:
        f.tick(0.002)  # keeps repeating our fences until the peer has answered
        ev = listener.handler.try_recv()
        if ev is None:
            continue
        # NB: on the real objects `kind`, `transport` and `link` are attributes (the .pyi stubs
        #     say methods); str(SampleKind.PUT) is "SampleKind.PUT"; whatami is a str ("peer").
        #     Normalised to the same shape as the rust side: "KIND <zid> <whatami>" / "KIND src -> dst (zid Z)".
        kind = str(ev.kind).rsplit(".", 1)[-1]
        if hasattr(ev, "transport"):
            t = ev.transport
            out.append(f"{kind} {t.zid} {t.whatami}")
        else:
            lk = ev.link
            out.append(f"{kind} {lk.src} -> {lk.dst} (zid {lk.zid})")
    return out


# =============================================================================== PARENT
CASES = ("sub", "pub", "qable", "querier", "live_declare", "live_watch", "live_history", "events")


def _spawn(side: str, case: str, transport: str, endpoint: str, listen: bool, tag: str):
    env = dict(os.environ)
    env["RUST_LOG"] = "off"
    # ZENOH_RUNTIME is read (as RON) by every zenoh process; "" or garbage makes open() PANIC.
    env.pop("ZENOH_RUNTIME", None)
    if os.environ.get("ZSPIKE_ZENOH_RUNTIME"):
        env["ZENOH_RUNTIME"] = os.environ["ZSPIKE_ZENOH_RUNTIME"]
    cmd = [sys.executable, __file__, "child", side, case, transport, endpoint, "listen" if listen else "connect", tag]
    if case in ("qable", "querier"):
        cmd.append("disjoint")
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)


def _collect(side: str, case: str, proc: subprocess.Popen) -> dict:
    try:
        out, err = proc.communicate(timeout=100)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate()
        return {"error": f"child {side}/{case} timed out after 100 s", "stderr": err[-2500:]}
    lines = [l for l in out.splitlines() if l.startswith("{")]
    try:
        return json.loads(lines[-1])
    except (IndexError, ValueError):
        tail = "\n".join(l for l in err.splitlines() if "callback error" not in l)[-1800:]
        return {"error": f"child {side}/{case} exit={proc.returncode} produced no result", "stderr": tail}


def run_pair(case: str, transport: str, endpoint: str, listener: str, tag: str) -> tuple[dict, dict]:
    """Run BOTH sides of a case concurrently (they coordinate through zenoh fences)."""
    # Start the listener side first so its socket exists before the connector's first attempt.
    if listener == "rust":
        p_rust = _spawn("rust", case, transport, endpoint, True, tag)
        time.sleep(0.4)
        p_py = _spawn("py", case, transport, endpoint, False, tag)
    else:
        p_py = _spawn("py", case, transport, endpoint, True, tag)
        time.sleep(0.4)
        p_rust = _spawn("rust", case, transport, endpoint, False, tag)
    return _collect("rust", case, p_rust), _collect("py", case, p_py)


def judge(case: str, transport: str, rust: dict, py: dict) -> dict:
    """Verdict of one case, computed from BOTH sides' observations."""
    v: dict = {"case": case, "transport": transport, "checks": []}

    def check(name: str, ok: bool, detail: str = "") -> None:
        v["checks"].append({"name": name, "ok": bool(ok), "detail": str(detail)[:600]})

    for side, res in (("rust", rust), ("python", py)):
        if "error" in res:
            check(f"{side} child ran", False, res["error"] + " | " + res.get("stderr", "")[-700:])
    if v["checks"] and not all(c["ok"] for c in v["checks"]):
        v["pass"] = False
        return v

    check("both sessions opened with distinct zid", bool(rust.get("zid")) and rust.get("zid") != py.get("zid"), f"rust={rust.get('zid')} py={py.get('zid')}")
    rp, pp = set(rust.get("peers_zid") or []), set(py.get("peers_zid") or [])
    check("rust sees python as peer", py.get("zid") in rp, f"rust sees {sorted(rp)}")
    check("python sees rust as peer", rust.get("zid") in pp, f"py sees {sorted(pp)}")

    if case in ("sub", "pub"):
        obs = (rust if case == "sub" else py).get("samples") or []
        want_key = K_DATA_PY if case == "sub" else K_DATA_RUST
        check("2 samples received", len(obs) == 2, f"got {len(obs)}")
        if len(obs) == 2:
            check("sample key exact", obs[0][1] == want_key and obs[1][1] == want_key, f"{obs[0][1]}, {obs[1][1]}")
            check("payload bytes identical (1 KiB binary)", obs[0][2] == list(SECRET_PAYLOAD), f"len={len(obs[0][2])}")
            check("payload bytes identical (json utf-8)", obs[1][2] == list(JSON_PAYLOAD), f"len={len(obs[1][2])}")
            check("encoding seen by other side", obs[0][3] == OCTET and obs[1][3] == JSON_ENC, f"{obs[0][3]}, {obs[1][3]}")
            check("kind PUT", obs[0][0] == "PUT" and obs[1][0] == "PUT", f"{obs[0][0]}, {obs[1][0]}")
    elif case in ("qable", "querier"):
        qside, rside = (rust, py) if case == "qable" else (py, rust)
        # The queryable side lists EVERY query it served; keep the ones aimed at the concrete key.
        queries = [q for q in qside.get("queries", []) if q.get("key_expr") in (K_Q_RUST, K_Q_PY)]
        check("query delivered with payload", len(queries) >= 1 and all(q.get("payload") == list(SECRET_PAYLOAD) for q in queries), f"n={len(queries)}")
        check("query encoding seen by queryable", len(queries) >= 1 and all(q.get("encoding") == OCTET for q in queries), str([q.get("encoding") for q in queries[:2]]))
        check("query key_expr is the concrete key", len(queries) >= 1 and all(q.get("key_expr") in (K_Q_RUST, K_Q_PY) for q in queries), str([q.get("key_expr") for q in queries[:2]]))
        check("query selector keeps parameters", len(queries) >= 1 and all("flag=1" in q.get("selector", "") for q in queries), str([q.get("selector") for q in queries[:2]]))
        rep = rside.get("replies", {})
        # Expected reply COUNT per combo. "qable": exactly one queryable answers (rust declares one).
        # "querier": python declares TWO queryables matching the concrete key `spike/q/py` (its own
        # concrete one and the one on `spike/q/**`) -> 2 replies; AUTO consolidates them into 1.
        n_q = 1 if case == "qable" else 2
        want = {"auto/all": 1, "auto/best_matching": 1, "none/all": n_q, "none/best_matching": n_q}
        check("4 consolidation/target combos: AUTO consolidates, NONE keeps every reply",
              {k: len(x) for k, x in rep.items()} == want,
              json.dumps({"got": {k: len(x) for k, x in rep.items()}, "want": want}))
        want_key = K_Q_RUST if case == "qable" else K_Q_PY
        check("no error reply (no Timeout) in any combo",
              not any(str(r[2]).startswith("<reply_err") for rows in rep.values() for r in rows),
              str([[r[0], bytes(r[1]).decode("latin1")[:20], r[2]] for rows in rep.values() for r in rows if str(r[2]).startswith("<reply_err")]))
        for combo, rows in rep.items():
            check(f"reply key = concrete key, payload identical, encoding octet-stream [{combo}]",
                  len(rows) == want[combo] and all(r == [want_key, list(SECRET_PAYLOAD), OCTET] for r in rows),
                  str([[r[0], len(r[1]), r[2]] for r in rows]))
        qd = qside.get("disjoint_reply", "not-tried")
        check("reply on non-intersecting sub-key is REFUSED by zenoh (on the replier side)",
              str(qd).startswith("REFUSED"), str(qd)[:400])
        if case == "querier":  # ... and the querier on the other side receives nothing for that query
            check("querier receives NO reply for a query whose only reply was refused",
                  rside.get("disjoint_replies") == [], str(rside.get("disjoint_replies")))
        if case == "querier":  # only here does the rust side send the glob query `spike/q/**`
            g = rside.get("replies_glob", [])
            # MEASURED RULE: a queryable receives every query whose key intersects its declared key,
            # and for a glob query any reply key intersecting it is accepted. Python declares TWO
            # queryables intersecting `spike/q/**`: `spike/q/py` (answers under its own key) and
            # `spike/q/**` (answers under a fresh concrete key) -> exactly these two replies.
            want_glob = sorted([K_Q_PY, K_Q_PY_CONCRETE])
            check("glob query answered by both intersecting queryables (one under a fresh concrete key)",
                  sorted(r[0] for r in g) == want_glob and all(r[1] == list(SECRET_PAYLOAD) for r in g),
                  str({"got": [[r[0], len(r[1])] for r in g], "want keys": want_glob}))
    elif case == "live_declare":
        ev = py.get("events", [])
        kinds = [(e[0], e[1]) for e in ev]
        check("python liveliness subscriber: PUT then DELETE of rust token", kinds == [("PUT", K_LIVE_RUST), ("DELETE", K_LIVE_RUST)], str(kinds))
        check("python liveliness get returns the live rust token", py.get("get_while") == [K_LIVE_RUST], str(py.get("get_while")))
    elif case == "live_watch":
        ev = rust.get("events", [])
        kinds = [(e[0], e[1]) for e in ev]
        check("rust liveliness subscriber: PUT then DELETE of python token", kinds == [("PUT", K_LIVE_PY), ("DELETE", K_LIVE_PY)], str(kinds))
        check("rust liveliness get empty after undeclare", rust.get("get_after") == [], str(rust.get("get_after")))
    elif case == "live_history":
        ev = rust.get("history_events", [])
        check("rust history=True reports the pre-existing python token", len(ev) == 1 and ev[0][0] == "PUT" and ev[0][1] == K_LIVE_PY, str([(e[0], e[1]) for e in ev]))
        check("rust liveliness get sees the pre-existing token", rust.get("get") == [K_LIVE_PY], str(rust.get("get")))
    elif case == "events":
        # Both sides normalise an event to "KIND ..." with KIND in {PUT, DELETE}; whatami is
        # "Peer" on the rust side (enum name) and "peer" on the python side (a str).
        def put_ev(e: str) -> bool:
            return e.startswith("PUT ")

        for side, res, other in (("rust", rust, py), ("python", py, rust)):
            te, le = res.get("transport_events", []), res.get("link_events", [])
            label = "rust" if side == "rust" else "python"
            check(f"{label} transport_events_listener: PUT for the other peer",
                  any(put_ev(e) and other.get("zid", "@") in e for e in te), str(te))
            check(f"{label} transport event reports whatami=peer",
                  any(put_ev(e) and e.rstrip().lower().endswith(" peer") for e in te), str(te))
            check(f"{label} link_events_listener: PUT with src -> dst",
                  any(put_ev(e) and " -> " in e for e in le), str(le))
    v["pass"] = all(c["ok"] for c in v["checks"])
    return v


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "child":
        a = child_argv()
        try:
            res = rust_side(a) if a["role"] == "rust" else py_side(a)
        except Exception:  # noqa: BLE001
            res = {"error": traceback.format_exc()[-2500:]}
        sys.stdout.write(json.dumps(res) + "\n")
        sys.stdout.flush()
        return 0
    # ---------------- parent ----------------
    run_dir = os.environ.get("ZSPIKE_RUN", "/tmp/zenoh-spike-20261221/run")
    os.makedirs(run_dir, exist_ok=True)
    transports = sys.argv[1].split(",") if len(sys.argv) > 1 else ["tcp", "unixsock-stream"]
    base_port = int(sys.argv[2]) if len(sys.argv) > 2 else 17447
    results = []
    port = base_port
    n = 0
    for transport in transports:
        for case in CASES:
            for listener in ("rust", "py"):
                n += 1
                if transport == "tcp":
                    port += 1
                    endpoint = f"tcp/127.0.0.1:{port}"
                else:
                    endpoint = f"unixsock-stream/{run_dir}/s-{n}.sock"
                    try:
                        os.unlink(endpoint.split("/", 1)[1])
                    except OSError:
                        pass
                rust, py = run_pair(case, transport, endpoint, listener, str(n))
                v = judge(case, transport, rust, py)
                v.update(listener=listener, endpoint=endpoint, rust=rust, python=py)
                results.append(v)
                bad = [c for c in v["checks"] if not c["ok"]]
                print(
                    f"[{'PASS' if v['pass'] else 'FAIL'}] {transport:17s} {case:13s} listener={listener:4s} checks={len(v['checks'])}"
                    + ("" if not bad else "  <- " + " | ".join(f"{c['name']}: {c['detail'][:200]}" for c in bad)),
                    flush=True,
                )
                if transport != "tcp":
                    try:
                        os.unlink(endpoint.split("/", 1)[1])
                    except OSError:
                        pass
    out = os.environ.get("ZSPIKE_RESULT", "/tmp/zenoh-spike-20261221/logs/interop.json")
    with open(out, "w") as fh:
        json.dump(results, fh, indent=1, ensure_ascii=False)
    total = len(results)
    passed = sum(1 for x in results if x["pass"])
    print(f"\nSUMMARY: {passed}/{total} cases PASS ({total - passed} FAIL)")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
