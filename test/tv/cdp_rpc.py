import json, urllib.request, socket, struct, base64, os, urllib.parse, time

def get_ws_url():
    tabs = json.load(urllib.request.urlopen('http://127.0.0.1:9333/json/list', timeout=5))
    return tabs[0]['webSocketDebuggerUrl']

class WS:
    def __init__(self, url):
        u = urllib.parse.urlparse(url)
        self.sock = socket.create_connection((u.hostname, u.port), timeout=8)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (f"GET {u.path} HTTP/1.1\r\nHost: {u.hostname}:{u.port}\r\n"
               f"Upgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
               f"Sec-WebSocket-Version: 13\r\n\r\n")
        self.sock.sendall(req.encode())
        resp = b''
        while b'\r\n\r\n' not in resp: resp += self.sock.recv(4096)
    def send(self, obj):
        data = json.dumps(obj).encode()
        h = bytearray([0x81]); n = len(data); mask = os.urandom(4)
        if n < 126: h.append(0x80 | n)
        elif n < 65536: h.append(0x80 | 126); h += struct.pack('>H', n)
        else: h.append(0x80 | 127); h += struct.pack('>Q', n)
        h += mask
        self.sock.sendall(bytes(h) + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))
    def recv(self):
        def read(n):
            buf = b''
            while len(buf) < n: buf += self.sock.recv(n - len(buf))
            return buf
        b1, b2 = read(2); n = b2 & 0x7f
        if n == 126: n = struct.unpack('>H', read(2))[0]
        elif n == 127: n = struct.unpack('>Q', read(8))[0]
        return json.loads(read(n).decode())
    def close(self): self.sock.close()

_id = [0]

def one_rpc(expr, timeout=20):
    ws = WS(get_ws_url())
    _id[0] += 1
    myid = _id[0]
    try:
        ws.send({"id": myid, "method": "Runtime.evaluate", "params": {"expression": expr, "returnByValue": True, "awaitPromise": True, "timeout": 20000}})
        deadline = time.time() + timeout
        while time.time() < deadline:
            m = ws.recv()
            if m.get('id') == myid:
                return m['result']['result'].get('value')
        return 'TIMEOUT'
    except Exception as e:
        return 'ERR:' + str(e)[:60]
    finally:
        try: ws.close()
        except Exception: pass

def press_key(key):
    ws = WS(get_ws_url())
    try:
        ws.send({"id": 999, "method": "Input.dispatchKeyEvent", "params": {"type": "rawKeyDown", "key": key, "code": key, "windowsVirtualKeyCode": 40 if key == "ArrowDown" else 38}})
        ws.send({"id": 998, "method": "Input.dispatchKeyEvent", "params": {"type": "keyUp", "key": key, "code": key, "windowsVirtualKeyCode": 40 if key == "ArrowDown" else 38}})
        time.sleep(0.2)
    finally:
        try: ws.close()
        except Exception: pass

def shot(path):
    ws = WS(get_ws_url())
    try:
        ws.send({"id": 500, "method": "Page.captureScreenshot", "params": {"format": "png"}})
        while True:
            m = ws.recv()
            if m.get('id') == 500:
                open(path, 'wb').write(base64.b64decode(m['result']['data']))
                return True
    except Exception:
        return False
    finally:
        try: ws.close()
        except Exception: pass