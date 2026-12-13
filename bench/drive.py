import json, os, socket, struct, base64, sys, time
from urllib.parse import urlparse

def ws_connect(url):
    u = urlparse(url)
    s = socket.create_connection((u.hostname, u.port), timeout=30)
    key = base64.b64encode(os.urandom(16)).decode()
    req = (f"GET {u.path} HTTP/1.1\r\nHost: {u.hostname}:{u.port}\r\n"
           f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
    s.sendall(req.encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        c = s.recv(4096)
        if not c: raise EOFError("handshake failed")
        buf += c
    return s

def ws_send(s, obj):
    data = json.dumps(obj).encode()
    hdr = bytearray([0x81]); n = len(data); mask = os.urandom(4)
    if n < 126: hdr.append(0x80 | n)
    elif n < 65536: hdr.append(0x80 | 126); hdr += struct.pack(">H", n)
    else: hdr.append(0x80 | 127); hdr += struct.pack(">Q", n)
    hdr += mask
    s.sendall(bytes(hdr) + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

def ws_recv(s):
    def rd(n):
        b = b""
        while len(b) < n:
            c = s.recv(n - len(b))
            if not c: raise EOFError
            b += c
        return b
    h = rd(2); ln = h[1] & 0x7F
    if ln == 126: ln = struct.unpack(">H", rd(2))[0]
    elif ln == 127: ln = struct.unpack(">Q", rd(8))[0]
    return json.loads(rd(ln).decode(errors="replace"))

def cdp(url, method, params=None, timeout=45):
    s = ws_connect(url)
    s.settimeout(timeout)
    ws_send(s, {"id": 1, "method": method, "params": params or {}})
    deadline = time.time() + timeout
    while time.time() < deadline:
        msg = ws_recv(s)
        if msg.get("id") == 1:
            s.close()
            return msg
    s.close()
    return {"error": "timeout"}

if __name__ == "__main__":
    target_ws = sys.argv[1]
    action = sys.argv[2]
    arg = sys.argv[3] if len(sys.argv) > 3 else None
    if action == "navigate":
        r = cdp(target_ws, "Page.navigate", {"url": arg})
        print(json.dumps(r))
    elif action == "eval":
        r = cdp(target_ws, "Runtime.evaluate", {"expression": arg, "returnByValue": True})
        print(json.dumps(r))
    elif action == "title":
        r = cdp(target_ws, "Runtime.evaluate", {"expression": "document.title", "returnByValue": True})
        print(json.dumps(r))
