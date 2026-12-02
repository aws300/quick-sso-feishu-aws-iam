#!/usr/bin/env python3
"""Functional test of the oa-mcp-proxy nginx start-up script, run in Docker (not pytest).

Needs a Docker daemon that can create IPv6 networks (it may be remote: nothing is bind-mounted,
clients run in containers) and network access to pull the template's ProxyImage default,
public.ecr.aws/docker/library/python:3.13-alpine and alpine:3 and to `apk add openssl` (throwaway
test CA, kept only in a Docker volume). No AWS access. Run from the repository root:

  .venv/bin/python oa-mcp-proxy/tests/functional_test.py                # script from template.yaml
  .venv/bin/python oa-mcp-proxy/tests/functional_test.py --script /tmp/oa-mcp-proxy-entrypoint.sh

Without --script the script is Resources.ProxyTaskDefinition.Properties.ContainerDefinitions[0]
.Command[0] of oa-mcp-proxy/template.yaml (needs PyYAML). The proxy runs as in production:
read-only root, tmpfs /run, /var/cache/nginx, /etc/nginx/conf.d, `/bin/sh -c <script>`. Prints
PASS/FAIL per check, exits 1 on any failure, 2 if setup fails. Everything it creates is named
oamcpproxy-test-<random>-* and removed at the end, also on failure.
"""
import argparse
import ipaddress
import json
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parents[1] / "template.yaml"
NGINX = "ecr-public.aws.com/nginx/nginx:1.30.8-alpine"  # replaced by the template's ProxyImage default
PYTHON = "public.ecr.aws/docker/library/python:3.13-alpine"
ALPINE = "alpine:3"
VHOST = "quick.example.test"  # the Host a client (CloudFront) sends to the proxy
SAMPLE = "/_/proxy/cust-1/a%2Fb/c?x=1&y=%20"

MAKE_CERTS = """set -e
apk add -q --no-cache openssl >/dev/null
cd /certs
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 2 -keyout ca.key \
  -out ca.pem -subj /CN=oamcpproxy-test-ca -addext keyUsage=critical,keyCertSign,cRLSign 2>/dev/null
openssl req -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -keyout server.key -out server.csr \
  -subj /CN=upstream.test 2>/dev/null
printf 'subjectAltName=DNS:upstream.test,DNS:v4only.test\\nextendedKeyUsage=serverAuth\\n' > ext.cnf
openssl x509 -req -in server.csr -CA ca.pem -CAkey ca.key -CAcreateserial -days 2 -extfile ext.cnf \
  -out server.pem 2>/dev/null
rm ca.key server.csr ext.cnf && chmod 644 *
"""

# Upstream: TLS on [::]:8443. Echoes the request as JSON, /stream sends 3 chunks 1 s apart,
# Upgrade: websocket gets a 101 and one echoed text frame. Logs each peer address.
UPSTREAM = r'''
import base64, hashlib, json, os, socket, ssl, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
NAME = os.environ["UPSTREAM_ID"]

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def setup(self):  # TLS handshake in the request thread, not in accept()
        print("conn", self.client_address[0], flush=True)
        self.request.do_handshake()
        super().setup()
    def log_message(self, fmt, *args):
        print(self.client_address[0], fmt % args, flush=True)
    def read_body(self):  # the client always sends Content-Length, which nginx keeps
        digest, n, left = hashlib.sha256(), 0, int(self.headers.get("Content-Length") or 0)
        while left and (data := self.rfile.read(min(left, 1 << 16))):
            digest.update(data); n += len(data); left -= len(data)
        return n, digest.hexdigest()
    def send(self, status, headers, body=b""):
        self.send_response(status)
        for k, v in headers: self.send_header(k, v)
        self.end_headers(); self.wfile.write(body); self.wfile.flush()
    def reply(self):
        if self.headers.get("Upgrade", "").lower() == "websocket":
            return self.websocket()
        n, digest = self.read_body()
        if self.path.endswith("/stream"):
            self.send(200, [("Content-Type", "text/plain"), ("Transfer-Encoding", "chunked")])
            for i in (1, 2, 3):
                time.sleep(0 if i == 1 else 1)
                self.wfile.write(b"8\r\nchunk-%d\n\r\n" % i); self.wfile.flush()
            return self.wfile.write(b"0\r\n\r\n")
        out = json.dumps({"upstream": NAME, "method": self.command, "path": self.path,
                          "headers": [[k, v] for k, v in self.headers.items()], "body_len": n,
                          "body_sha256": digest, "client": self.client_address[0]}).encode()
        self.send(200, [("Content-Type", "application/json"), ("Content-Length", str(len(out)))], out)
    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = reply
    def websocket(self):
        key = self.headers["Sec-WebSocket-Key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
        self.send(101, [("Upgrade", "websocket"), ("Connection", "Upgrade"), ("Sec-WebSocket-Accept",
                  base64.b64encode(hashlib.sha1(key.encode()).digest()).decode())])
        b0, b1 = self.rfile.read(2)
        mask = self.rfile.read(4) if b1 & 0x80 else b"\0\0\0\0"
        reply = b"echo:" + bytes(c ^ mask[i % 4] for i, c in enumerate(self.rfile.read(b1 & 0x7F)))
        self.wfile.write(bytes([0x81, len(reply)]) + reply); self.wfile.flush()
        self.close_connection = True

class Server(ThreadingHTTPServer):  # [::]:8443 also accepts IPv4 (Linux bindv6only=0)
    daemon_threads, address_family = True, socket.AF_INET6

server = Server(("::", 8443), Handler)
ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
ctx.load_cert_chain("/certs/server.pem", "/certs/server.key")
server.socket = ctx.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
print("listening", NAME, flush=True)
server.serve_forever()
'''

# Client, run with `docker exec`: argv[1] is a JSON list of operations, prints a JSON list of results.
CLIENT = r'''
import base64, hashlib, http.client, json, os, socket, ssl, sys, time

def req(o):
    if o.get("ca"):
        c = http.client.HTTPSConnection(o["host"], o["port"], timeout=30,
                                        context=ssl.create_default_context(cafile=o["ca"]))
    else:
        c = http.client.HTTPConnection(o["host"], o["port"], timeout=30)
    n = o.get("body_len", 0)
    body = (bytes(range(256)) * (n // 256 + 1))[:n] if n else None
    c.request(o.get("method", "GET"), o["path"], body=body, headers=o.get("headers", {}))
    local = c.sock.getsockname()[0]
    r = c.getresponse(); data = r.read(); c.close()
    try: js = json.loads(data)
    except ValueError: js = None
    return {"status": r.status, "json": js, "text": data[:300].decode("latin-1"), "local": local,
            "location": r.getheader("Location"), "sent_sha256": hashlib.sha256(body or b"").hexdigest()}

def wait(o):
    end, last = time.time() + o.get("timeout", 20), None
    while time.time() < end:
        try:
            last = req(o)["status"]
            if last == o["status"]: return {"ok": True}
        except Exception as e: last = repr(e)
        time.sleep(0.3)
    return {"ok": False, "last": str(last)}

def resolve(o):
    out = {}
    for fam, rr in ((socket.AF_INET, "A"), (socket.AF_INET6, "AAAA")):
        try: out[rr] = sorted({a[4][0] for a in socket.getaddrinfo(o["name"], 443, fam)})
        except socket.gaierror: out[rr] = []
    return out

def raw(o):
    s = socket.create_connection((o["host"], o["port"]), timeout=15)
    s.sendall(o["data"].encode("latin-1")); t0 = time.time(); buf, t_marker = b"", None
    while True:
        try: b = s.recv(65536)
        except socket.timeout: break
        if not b: break
        buf += b
        if t_marker is None and o.get("marker", "\0").encode() in buf: t_marker = time.time() - t0
    text = buf.decode("latin-1")
    try: js = json.loads(text[text.find("{"):text.rfind("}") + 1])
    except ValueError: js = None
    return {"text": text, "json": js, "t_marker": t_marker, "t_end": time.time() - t0}

def ws(o):
    key = base64.b64encode(os.urandom(16)).decode()
    s = socket.create_connection((o["host"], o["port"]), timeout=10)
    s.sendall(("GET %s HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n"
               % (o["path"], o["vhost"], key)).encode())
    buf = b""
    while b"\r\n\r\n" not in buf and (b := s.recv(4096)): buf += b
    head, _, rest = buf.partition(b"\r\n\r\n")
    want = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest())
    out = {"status_line": head.split(b"\r\n")[0].decode(), "accept_ok": want in head, "echo": None}
    if b" 101 " not in head.split(b"\r\n")[0]: return out
    msg, mask = o["text"].encode(), os.urandom(4)
    s.sendall(bytes([0x81, 0x80 | len(msg)]) + mask + bytes(c ^ mask[i % 4] for i, c in enumerate(msg)))
    while len(rest) < 2 or len(rest) < 2 + (rest[1] & 0x7F): rest += s.recv(4096)
    out["echo"] = rest[2:2 + (rest[1] & 0x7F)].decode()
    return out

results = []
for o in json.loads(sys.argv[1]):
    try: results.append(globals()[o["op"]](o))
    except Exception as e: results.append({"error": repr(e)})
    if o["op"] == "wait" and not results[-1].get("ok"): break  # report the first failed wait
print(json.dumps(results))
'''


def load_template(path):
    """The CloudFormation template as plain data (any !Tag accepted)."""
    import yaml

    class Loader(yaml.SafeLoader):
        pass

    def tagged(loader, suffix, node):
        construct = {yaml.ScalarNode: loader.construct_scalar,
                     yaml.SequenceNode: lambda n: loader.construct_sequence(n, deep=True),
                     yaml.MappingNode: lambda n: loader.construct_mapping(n, deep=True)}[type(node)]
        return {suffix if suffix in ("Ref", "Condition") else "Fn::" + suffix: construct(node)}

    Loader.add_multi_constructor("!", tagged)
    if not path.is_file():
        sys.exit(f"{path} not found; pass --script PATH")
    return yaml.load(path.read_text(), Loader=Loader)


def script_from_template(path):
    """Command[0] of the proxy container in the CloudFormation template."""
    doc = load_template(path)
    cmd = doc["Resources"]["ProxyTaskDefinition"]["Properties"]["ContainerDefinitions"][0]["Command"][0]
    if isinstance(cmd, dict) and "Fn::Sub" in cmd:  # !Sub: only escaped ${!...} may appear
        text = cmd["Fn::Sub"][0] if isinstance(cmd["Fn::Sub"], list) else cmd["Fn::Sub"]
        if refs := re.findall(r"\$\{(?!!)([^}]*)\}", text):
            sys.exit(f"Command[0] uses CloudFormation references {refs}; pass --script PATH")
        cmd = text.replace("${!", "${")
    if not isinstance(cmd, str):
        sys.exit(f"Command[0] in {path} is not a string: {cmd!r}")
    return cmd


def docker(*args, check=True, timeout=180):
    r = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)
    if check and r.returncode:
        raise RuntimeError(f"docker {' '.join(args[:2])} failed: {r.stderr.strip()[-800:]}")
    return r


def hdr(echo, name):
    return [v for k, v in (echo or {}).get("headers", []) if k.lower() == name.lower()]


def eq(label, got, want):
    return (label, got == want, got)


def norm_ip(text):
    try:
        a = ipaddress.ip_address(text.strip().split("%")[0])
    except ValueError:
        return text.strip()
    return str(a.ipv4_mapped or a) if a.version == 6 else str(a)


class Harness:
    def __init__(self, script):
        self.script = script
        self.prefix = f"oamcpproxy-test-{secrets.token_hex(3)}"
        self.net6, self.net4, self.vol = (self.name(n) for n in ("net6", "net4", "certs"))
        self.results = []
        self.secret = secrets.token_urlsafe(30)  # 40 chars of [A-Za-z0-9_-]
        while self.secret.swapcase() == self.secret:
            self.secret = secrets.token_urlsafe(30)

    def name(self, short):
        return f"{self.prefix}-{short}"

    def run(self, short, *args):
        docker("run", "-d", "--name", self.name(short), *args)

    def setup(self):
        subnet = f"fd00:5a:{secrets.randbelow(0xffff):x}::/64"
        r = docker("network", "create", "--ipv6", "--subnet", subnet, self.net6, check=False)
        if r.returncode:
            raise RuntimeError(f"the Docker daemon refused an IPv6 network ({r.stderr.strip()}); "
                               "ipv6-preferred mode (ipv4=off) cannot be tested without one")
        docker("network", "create", self.net4)  # IPv4 only
        docker("volume", "create", self.vol)
        docker("run", "--rm", "-v", f"{self.vol}:/certs", ALPINE, "sh", "-c", MAKE_CERTS)
        certs = ["-v", f"{self.vol}:/certs:ro"]
        for short, net, alias in (("up", self.net6, "upstream.test"), ("up4", self.net4, "v4only.test")):
            self.run(short, "--network", net, "--network-alias", alias, *certs,
                     "-e", f"UPSTREAM_ID={alias}", PYTHON, "python", "-u", "-c", UPSTREAM)
        self.run("client", "--network", self.net6, "--network", self.net4, *certs, PYTHON, "sleep", "1800")
        base = {"PROXY_TARGET_ORIGIN": "https://upstream.test", "PROXY_TARGET_PORT": "8443",
                "PROXY_EGRESS_MODE": "ipv6-preferred", "PROXY_STRIP_PREFIX": "off",
                "PROXY_BUFFERING": "off", "PROXY_TLS_VERIFY": "on",
                "PROXY_RESOLVER": "127.0.0.11", "PROXY_CA_FILE": "/certs/ca.pem"}
        proxies = {
            "keep": base,
            "strip": {**base, "PROXY_STRIP_PREFIX": "on"},
            "secret": {**base, "PROXY_ORIGIN_SECRET": self.secret},
            "sysca": {k: v for k, v in base.items() if k != "PROXY_CA_FILE"},
            "v4fixed": {**{k: v for k, v in base.items() if k != "PROXY_TARGET_PORT"},
                        "PROXY_EGRESS_MODE": "ipv4-fixed", "PROXY_TARGET_IPV4": "192.0.2.10"},
            "v4only": {**base, "PROXY_TARGET_ORIGIN": "https://v4only.test"},
        }
        for short, env in proxies.items():
            nets = ["--network", self.net6] + (["--network", self.net4] if short == "v4only" else [])
            envs = [a for k, v in env.items() for a in ("-e", f"{k}={v}")]
            self.run(short, *nets, *envs, *certs, "--read-only", "--tmpfs", "/run",
                     "--tmpfs", "/var/cache/nginx", "--tmpfs", "/etc/nginx/conf.d",
                     "--entrypoint", "/bin/sh", NGINX, "-c", self.script)
        waits = [dict(op="wait", host=h, port=8443, path="/ready", ca="/certs/ca.pem",
                      headers={"Host": f"{h}:8443"}, status=200, name=c)
                 for h, c in (("upstream.test", "up"), ("v4only.test", "up4"))]
        waits += [dict(self.req(p, "/healthz"), op="wait", status=200, name=p) for p in proxies]
        waits += [dict(self.req(p, "/_/proxy/ready", {"X-Origin-Verify": self.secret}),
                       op="wait", status=200, name=p) for p in ("keep", "strip", "secret")]
        for w, r in zip(waits, self.client(waits)):
            if not r.get("ok"):  # e.g. the script rejected its variables or `nginx -t` failed
                logs = docker("logs", "--tail", "15", self.name(w["name"]), check=False)
                raise RuntimeError(f"{w['name']} not ready ({r}): {logs.stdout}{logs.stderr}")

    def cleanup(self):
        for kind, rm in (("container", ["rm", "-f"]), ("network", ["network", "rm"]),
                         ("volume", ["volume", "rm"])):
            ls = ["ps", "-a"] if kind == "container" else [kind, "ls"]
            names = docker(*ls, "-q", "--filter", f"name={self.prefix}", check=False).stdout.split()
            if names and docker(*rm, *names, check=False).returncode:
                print(f"cleanup: could not remove {kind}s {names}")
        print(f"cleanup: removed everything named {self.prefix}-*")

    def req(self, proxy, path, headers=None, **kw):
        return dict(op="req", host=self.name(proxy), port=8080, path=path,
                    headers={"Host": VHOST, **(headers or {})}, **kw)

    def client(self, ops):
        return json.loads(docker("exec", self.name("client"), "python", "-c", CLIENT, json.dumps(ops)).stdout)

    def inspect_ip(self, short, net, key):
        nets = json.loads(docker("inspect", "-f", "{{json .NetworkSettings.Networks}}", self.name(short)).stdout)
        return nets[net][key]

    def check(self, num, title, fn):
        try:
            conds = fn()
        except Exception as e:  # a broken check is a failed check; the others still run
            conds = [("check raised", False, repr(e))]
        bad = [f"{label} (got {got!r})" for label, ok, got in conds if not ok]
        self.results.append((num, not bad))
        print(f"{'PASS' if not bad else 'FAIL'}  {num:>3}  {title}", flush=True)
        for b in bad:
            print(f"             - {b}")

    # ---- checks; each returns [(label, ok, got), ...] ----
    def c1_routes(self):
        h, o, p, s = self.client([self.req("keep", "/healthz"), self.req("keep", "/other"),
                                  self.req("keep", "/_/proxy"), self.req("secret", "/_/proxy")])
        return [eq("/healthz 200", h.get("status"), 200), eq("/other 404", o.get("status"), 404),
                eq("/_/proxy (no trailing slash) 404", (p.get("status"), p.get("location")), (404, None)),
                eq("same with origin secret set, no header", (s.get("status"), s.get("location")), (404, None))]

    def c2_keep(self):
        a, b = self.client([self.req("keep", SAMPLE),
                            self.req("keep", SAMPLE, {"CloudFront-Forwarded-Proto": "https"})])
        ea = a.get("json") or {}
        xff = [norm_ip(x) for v in hdr(ea, "X-Forwarded-For") for x in v.split(",")]
        return [eq("200", a.get("status"), 200), eq("raw path unchanged", ea.get("path"), SAMPLE),
                eq("Host upstream.test:8443", hdr(ea, "Host"), ["upstream.test:8443"]),
                eq("X-Forwarded-Proto https (no CloudFront header)", hdr(ea, "X-Forwarded-Proto"), ["https"]),
                eq("X-Forwarded-Proto https (CloudFront-Forwarded-Proto: https)",
                   hdr(b.get("json"), "X-Forwarded-Proto"), ["https"]),
                eq("X-Forwarded-Host = client Host", hdr(ea, "X-Forwarded-Host"), [VHOST]),
                ("X-Forwarded-For contains the client", norm_ip(a.get("local", "?")) in xff,
                 (hdr(ea, "X-Forwarded-For"), a.get("local")))]

    def c3_strip(self):
        (a,) = self.client([self.req("strip", SAMPLE)])
        return [eq("200", a.get("status"), 200),
                eq("upstream path", (a.get("json") or {}).get("path"), SAMPLE[len("/_/proxy"):])]

    def c4_ipv6(self):
        (a,) = self.client([self.req("keep", "/_/proxy/v6")])
        seen = (a.get("json") or {}).get("client", "")
        mine = self.inspect_ip("keep", self.net6, "GlobalIPv6Address")
        ip = ipaddress.ip_address(seen) if seen else None
        return [("upstream saw an IPv6 client", bool(ip) and ip.version == 6 and not ip.ipv4_mapped, seen),
                (f"it is the proxy's IPv6 address {mine}", ip == ipaddress.ip_address(mine), seen)]

    def c5_ssrf(self):
        absolute = "GET http://evil.test/_/proxy/x HTTP/1.1\r\nHost: evil.test\r\nConnection: close\r\n\r\n"
        a, b, c, d = self.client([
            self.req("keep", "/_/proxy/x", {"Host": "evil.test"}),
            dict(op="raw", host=self.name("keep"), port=8080, data=absolute),
            self.req("keep", "/_/proxy/@evil.test/x"), self.req("strip", "/_/proxy/@evil.test/x")])
        conds = []
        for label, e, path in [("Host: evil.test", a.get("json"), "/_/proxy/x"),
                               ("absolute-form request line", b.get("json"), "/_/proxy/x"),
                               ("@evil.test keep", c.get("json"), "/_/proxy/@evil.test/x"),
                               ("@evil.test strip", d.get("json"), "/@evil.test/x")]:
            e = e or {}
            conds += [eq(f"{label}: reached upstream.test", e.get("upstream"), "upstream.test"),
                      eq(f"{label}: Host upstream.test:8443", hdr(e, "Host"), ["upstream.test:8443"]),
                      eq(f"{label}: path", e.get("path"), path)]
        return conds

    def c6_methods(self):
        size, methods = 5 * 1024 * 1024, ("PUT", "PATCH", "DELETE")
        post, *rest = self.client([self.req("keep", "/_/proxy/upload", method="POST", body_len=size)]
                                  + [self.req("keep", "/_/proxy/m", method=m, body_len=10) for m in methods])
        e = post.get("json") or {}
        return [eq("POST 200", post.get("status"), 200), eq(f"upstream got {size} bytes", e.get("body_len"), size),
                eq("body sha256 matches", e.get("body_sha256"), post.get("sent_sha256"))] + [
                eq(f"{m} 200, seen as {m}", (r.get("status"), (r.get("json") or {}).get("method")), (200, m))
                for m, r in zip(methods, rest)]

    def c7_stream(self):
        data = f"GET /_/proxy/stream HTTP/1.1\r\nHost: {VHOST}\r\nConnection: close\r\n\r\n"
        (r,) = self.client([dict(op="raw", host=self.name("keep"), port=8080, data=data, marker="chunk-1")])
        first, total = r.get("t_marker"), r.get("t_end", 0)
        return [("first chunk < 0.9 s", first is not None and first < 0.9, first),
                ("full response >= 2 s", total >= 2.0, total),
                ("all 3 chunks", "chunk-3" in r.get("text", ""), r.get("text", "")[-80:])]

    def c8_websocket(self):
        (r,) = self.client([dict(op="ws", host=self.name("keep"), port=8080, path="/_/proxy/ws",
                                 vhost=VHOST, text="hello-through-proxy")])
        return [("101", " 101 " in r.get("status_line", ""), r.get("status_line") or r.get("error")),
                eq("Sec-WebSocket-Accept valid", r.get("accept_ok"), True),
                eq("echo came back", r.get("echo"), "echo:hello-through-proxy")]

    def c9_secret(self):
        wrong = self.secret[:-1] + ("A" if self.secret[-1] != "A" else "B")
        none, bad, swapped, right, health = self.client(
            [self.req("secret", "/_/proxy/s", {"X-Origin-Verify": v} if v else {})
             for v in (None, wrong, self.secret.swapcase(), self.secret)] + [self.req("secret", "/healthz")])
        seen = hdr(right.get("json"), "X-Origin-Verify")
        return [eq("no header 403", none.get("status"), 403),
                eq("wrong header (last character changed) 403", bad.get("status"), 403),
                eq("wrong header (letter case of the secret swapped) 403", swapped.get("status"), 403),
                eq("right header 200", right.get("status"), 200),
                ("upstream does not see X-Origin-Verify", right.get("json") is not None and not seen, seen),
                eq("/healthz 200 without header", health.get("status"), 200)]

    def c10_tls(self):
        good, bad = self.client([self.req("keep", "/_/proxy/tls"), self.req("sysca", "/_/proxy/tls")])
        logs = docker("logs", self.name("sysca"), check=False).stderr
        return [eq("PROXY_CA_FILE = test CA: 200", good.get("status"), 200),
                eq("system CA bundle: 502", bad.get("status"), 502),
                ("nginx logged a certificate verify error", "certificate verify" in logs, logs[-300:])]

    def c11_ipv4_fixed(self):
        test = docker("exec", self.name("v4fixed"), "nginx", "-t", check=False)
        conf = docker("exec", self.name("v4fixed"), "cat", "/etc/nginx/conf.d/default.conf").stdout
        line = next((ln.strip() for ln in conf.splitlines() if ln.strip().startswith("server [")), "")
        m = re.fullmatch(r"server \[([0-9a-f:]+)\]:443;", line)
        same = bool(m) and ipaddress.ip_address(m.group(1)) == ipaddress.ip_address("64:ff9b::c000:20a")
        return [("nginx -t passes", test.returncode == 0, test.stderr.strip()[-200:]),
                ("server address is 64:ff9b::c000:20a port 443", same, line),
                eq("rendered text is 'server [64:ff9b::c000:20a]:443;'", line, "server [64:ff9b::c000:20a]:443;")]

    def c12_ipv4_only_name(self):
        res, direct, *proxied = self.client(
            [dict(op="resolve", name="v4only.test"),
             dict(op="req", host="v4only.test", port=8443, path="/direct", ca="/certs/ca.pem",
                  headers={"Host": "v4only.test:8443"})] + [self.req("v4only", "/_/proxy/x")] * 2)
        time.sleep(1)  # let the upstream's log catch up
        proxy_v4 = self.inspect_ip("v4only", self.net4, "IPAddress")
        seen = [norm_ip(ln.split()[1]) for ln in docker("logs", self.name("up4")).stdout.splitlines()
                if ln.startswith("conn ")]
        return [("control: v4only.test has an A record", bool(res.get("A")), res),
                eq("control: v4only.test has no AAAA record", res.get("AAAA"), []),
                eq("control: reachable over IPv4 from the test network",
                   (direct.get("json") or {}).get("upstream"), "v4only.test"),
                eq("proxy (also on that IPv4 network) answers 502", [p.get("status") for p in proxied], [502, 502]),
                (f"upstream copy never saw the proxy's IPv4 {proxy_v4}", proxy_v4 not in seen, seen)]


def main():
    ap = argparse.ArgumentParser(description="Docker functional test of the oa-mcp-proxy start-up script.")
    ap.add_argument("--script", type=Path, help="shell script file (default: extract from --template)")
    ap.add_argument("--template", type=Path, default=TEMPLATE, help=f"default {TEMPLATE}")
    args = ap.parse_args()
    script = args.script.read_text() if args.script else script_from_template(args.template)
    if args.template.is_file():  # test the image the stack deploys
        global NGINX
        NGINX = load_template(args.template)["Parameters"]["ProxyImage"]["Default"]
    h = Harness(script)
    print(f"prefix {h.prefix}, script {args.script or args.template}", flush=True)
    try:
        h.setup()
        for num, title, fn in [
            (1, "/healthz 200, everything else 404", h.c1_routes),
            (2, "keep mode: raw path, Host, X-Forwarded-*", h.c2_keep),
            (3, "strip mode: /_/proxy removed, rest unchanged", h.c3_strip),
            (4, "upstream reached over IPv6", h.c4_ipv6),
            (5, "SSRF: Host / absolute-form / @host stay on upstream.test", h.c5_ssrf),
            (6, "5 MB POST complete; PUT PATCH DELETE pass", h.c6_methods),
            (7, "streaming with buffering off", h.c7_stream),
            (8, "WebSocket upgrade and echo", h.c8_websocket),
            (9, "origin secret enforced and not forwarded", h.c9_secret),
            (10, "TLS verification of the upstream", h.c10_tls),
            (11, "ipv4-fixed: nginx -t, NAT64 server address", h.c11_ipv4_fixed),
            (12, "A-only name not reached in ipv6-preferred mode", h.c12_ipv4_only_name),
        ]:
            h.check(num, title, fn)
    except Exception as e:
        print(f"FAIL  setup: {e}")
        return 2
    finally:
        h.cleanup()
    failed = [str(n) for n, ok in h.results if not ok]
    print(f"{len(h.results) - len(failed)}/{len(h.results)} checks passed"
          + (f"; failed: {', '.join(failed)}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
