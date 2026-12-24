"""Loopback stand-in for the model API that answers mobe messages through the harness_reply tool.

Usage: model.py PORT LOG. An answer counts in mobe only when the Agent calls harness_reply, so plain text is not enough.
Only the part of the request after the last inbox batch decides what is called, so a resumed session behaves like a new one.
A message that expects no reply is acknowledged, which keeps two Agents from answering each other for ever.
Newer Claude Code versions offer the tools only after a ToolSearch call; that call is made first when needed.
checks/restart-asks.sh makes a slow copy with sed and needs the counter line exactly as it is.
The log has one JSON line per request; "markers" are all question markers in the whole request, which shows session history.
"""
import json, re, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MARK = re.compile(r"TURN-[A-Za-z0-9]+-[0-9]+-[0-9a-f]{6}")
ITEM = re.compile(r"\[\d+/\d+ class=\S+ expected=(\w+)\]\s+messageId: (\S+)")
N = [0]
LOCK = threading.Lock()


def answer_text(marker):
    return "Answer to %s.\nSecond line, 第二行." % marker


def blocks(message):
    content = message.get("content")
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return [b for b in content or [] if isinstance(b, dict)]


def decide(q):
    """(tool name, input) for the next call, or (None, text) to end the turn."""
    messages = [m for m in q.get("messages") or [] if isinstance(m, dict)]
    start, batch = None, ""
    for at in range(len(messages) - 1, -1, -1):
        if messages[at].get("role") != "user":
            continue
        text = "\n".join(str(b.get("text", "")) for b in blocks(messages[at]) if b.get("type") == "text")
        if "[Harness Network inbox batch" in text and ITEM.search(text):
            start, batch = at, text
            break
    if start is None:
        return None, "ok"
    calls = [b for m in messages[start + 1:] if m.get("role") == "assistant" for b in blocks(m) if b.get("type") == "tool_use"]
    settled = {str((c.get("input") or {}).get("messageId")) for c in calls}
    offered = [str(t.get("name")) for t in q.get("tools") or [] if isinstance(t, dict)]
    found = list(ITEM.finditer(batch))
    for index, item in enumerate(found):
        expected, message_id = item.groups()
        if message_id in settled:
            continue
        end = found[index + 1].start() if index + 1 < len(found) else len(batch)
        marker = MARK.search(batch, item.start(), end)
        want = "harness_reply" if expected == "reply" else "harness_ack"
        name = next((t for t in offered if t.endswith("__" + want)), None)
        if name is None:
            if "ToolSearch" in offered and not any(c.get("name") == "ToolSearch" and want in json.dumps(c.get("input")) for c in calls):
                return "ToolSearch", {"query": "select:mcp__mobe__" + want, "max_results": 5}
            return None, "NO-TOOL " + want
        if want == "harness_ack":
            return name, {"messageId": message_id}
        return name, {"messageId": message_id, "summary": "answer", "message": answer_text(marker.group(0) if marker else message_id)}
    return None, "done"


def stream(model, number, tool, value):
    start = {"id": "msg_%d" % number, "type": "message", "role": "assistant", "model": model, "content": [], "stop_reason": None,
             "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 1}}
    if tool:
        block = {"type": "tool_use", "id": "toolu_%d_%d" % (int(time.time() * 1000), number), "name": tool, "input": {}}
        delta, stop = {"type": "input_json_delta", "partial_json": json.dumps(value)}, "tool_use"
    else:
        block, delta, stop = {"type": "text", "text": ""}, {"type": "text_delta", "text": value}, "end_turn"
    events = [("message_start", {"message": start}), ("content_block_start", {"index": 0, "content_block": block}),
              ("content_block_delta", {"index": 0, "delta": delta}), ("content_block_stop", {"index": 0}),
              ("message_delta", {"delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 3}}), ("message_stop", {})]
    whole = dict(start, content=[dict(block, input=value) if tool else {"type": "text", "text": value}], stop_reason=stop)
    return "".join("event: %s\ndata: %s\n\n" % (k, json.dumps(dict(v, type=k))) for k, v in events).encode(), json.dumps(whole).encode()


def log(row):
    with LOCK, open(sys.argv[2], "a", encoding="utf-8") as out:
        out.write(json.dumps(dict(row, at=round(time.time(), 3))) + "\n")


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def send(self, code, body, kind="application/json"):
        self.send_response(code)
        self.send_header("content-type", kind)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_HEAD(self):
        self.send(200, b"")

    def do_GET(self):
        self.send(404, b'{"type":"error","error":{"type":"not_found_error","message":"x"}}')

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("content-length") or 0))
        try:
            q = json.loads(raw)
        except ValueError:
            q = {}
        if "count_tokens" in self.path:
            return self.send(200, b'{"input_tokens":10}')
        if "/v1/messages" not in self.path:
            return self.send(404, b"{}")
        N[0] += 1
        number = N[0]
        tool, value = decide(q)
        log({"n": number, "tool": tool, "value": value, "tools": len(q.get("tools") or []),
             "markers": sorted(set(MARK.findall(json.dumps(q.get("messages") or []))))})
        events, whole = stream(q.get("model"), number, tool, value)
        return self.send(200, events, "text/event-stream") if q.get("stream") else self.send(200, whole)


if __name__ == "__main__":
    log({"event": "MODEL UP"})
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
