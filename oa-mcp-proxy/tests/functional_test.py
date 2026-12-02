#!/usr/bin/env python3
"""Functional test of the oa-mcp-proxy Envoy configuration, run in Docker (not pytest).

Each proxy container runs as ECS runs it: the template's ProxyImage default (Envoy distroless, its
own entrypoint /usr/local/bin/envoy and non-root user), read-only root file system, and as command
the arguments ProxyTaskDefinition gives (`--config-yaml <JSON> --disable-hot-restart --concurrency
N --log-level info`), rendered offline by tests/render.py from the scenario's parameters
(CustomerId=example, TargetUrl=https://upstream.test/, TargetPort=8443, plus overrides). The one
change to the rendered configuration: trusted_ca points to a throwaway test CA (Docker volume,
read-only at /certs) instead of the system bundle, except in the scenarios that test the bundle.
The origin secret is passed as env PROXY_ORIGIN_SECRET, as the ECS secret is.

Needs a Docker daemon that can create IPv6 networks (it may be remote: nothing is bind-mounted,
clients run in containers on the same networks), PyYAML, and the images ProxyImage,
public.ecr.aws/docker/library/python:3.13-alpine and alpine:3 (`apk add openssl` makes the CA).
No AWS access. Run from the repository root:

  .venv/bin/python oa-mcp-proxy/tests/functional_test.py [--template PATH]

Prints PASS/FAIL per check, `info` lines for behaviour that is reported but not judged, exits 1 on
any failure, 2 if setup fails. Everything it creates is named oamcpproxy-test-<random>-* and is
removed at the end, also on failure.
"""
import argparse
import ipaddress
import json
import secrets
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from render import TEMPLATE, Template  # noqa: E402

PYTHON = "public.ecr.aws/docker/library/python:3.13-alpine"
ALPINE = "alpine:3"
VHOST = "quick.example.test"  # the Host a client (CloudFront) sends to the proxy
P = "/_/proxy/example"  # CustomerId=example
SAMPLE = P + "/a%2Fb/c?x=1&y=%20"
TEST_CA = "/certs/ca.pem"
SYSTEM_CA = "/etc/ssl/certs/ca-certificates.crt"
SECRET_ARN = "arn:aws:secretsmanager:us-west-2:111122223333:secret:oamcpproxy-test"  # never read
BASE = {"CustomerId": "example", "TargetUrl": "https://upstream.test/", "TargetPort": "8443"}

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

# Upstream: TLS on [::]:8443 (certificate for upstream.test and v4only.test), plain HTTP on
# [::]:8080. Echoes the request as JSON (raw request target, TLS SNI); /stream sends 3 chunks 1 s apart; /cached
# answers with Cache-Control and ETag; Upgrade: websocket gets a 101 and one echoed text frame.
# Logs each peer address.
UPSTREAM = r'''
import base64, hashlib, json, os, socket, ssl, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
NAME = os.environ["UPSTREAM_ID"]

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def setup(self):  # TLS handshake in the request thread, not in accept()
        print("conn", self.client_address[0], flush=True)
        if isinstance(self.request, ssl.SSLSocket): self.request.do_handshake()
        super().setup()
    def log_message(self, fmt, *args):
        print(self.client_address[0], fmt % args, flush=True)
    def read_body(self):  # the client always sends Content-Length, which Envoy keeps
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
        tls = isinstance(self.connection, ssl.SSLSocket)
        target = self.requestline.split(" ")[1]  # as sent; self.path has a leading // collapsed
        out = json.dumps({"upstream": NAME, "method": self.command, "path": target,
                          "headers": [[k, v] for k, v in self.headers.items()], "body_len": n,
                          "body_sha256": digest, "client": self.client_address[0], "tls": tls,
                          "sni": getattr(self.connection, "sni", None)}).encode()
        extra = [("Cache-Control", "public, max-age=3600"), ("ETag", '"v1"')] if "/cached" in self.path else []
        self.send(200, [("Content-Type", "application/json"), ("Content-Length", str(len(out)))] + extra, out)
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

class Server(ThreadingHTTPServer):  # [::]:port also accepts IPv4 (Linux bindv6only=0)
    daemon_threads, address_family = True, socket.AF_INET6

ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
ctx.load_cert_chain("/certs/server.pem", "/certs/server.key")
ctx.sni_callback = lambda sock, name, _ctx: setattr(sock, "sni", name)
tls = Server(("::", 8443), Handler)
tls.socket = ctx.wrap_socket(tls.socket, server_side=True, do_handshake_on_connect=False)
threading.Thread(target=Server(("::", 8080), Handler).serve_forever, daemon=True).start()
print("listening", NAME, flush=True)
tls.serve_forever()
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
            "headers": r.getheaders(), "sent_sha256": hashlib.sha256(body or b"").hexdigest()}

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


def docker(*args, check=True, timeout=180):
    r = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)
    if check and r.returncode:
        raise RuntimeError(f"docker {' '.join(args[:2])} failed: {r.stderr.strip()[-800:]}")
    return r


def hdr(headers, name):
    """Values of header `name` in a list of [name, value] pairs (or an upstream echo)."""
    if isinstance(headers, dict) or headers is None:
        headers = (headers or {}).get("headers", [])
    return [v for k, v in headers if k.lower() == name.lower()]


def eq(label, got, want):
    return (label, got == want, got)


def info(label, got):
    return (label, None, got)


def norm_ip(text):
    try:
        a = ipaddress.ip_address(text.strip().strip("[]").split("%")[0])
    except ValueError:
        return text.strip()
    return str(a.ipv4_mapped or a) if a.version == 6 else str(a)


def set_trusted_ca(node, filename):
    """Point every trusted_ca.filename in the Envoy configuration to `filename`; returns the count."""
    n = 0
    if isinstance(node, dict):
        if isinstance(node.get("trusted_ca"), dict) and "filename" in node["trusted_ca"]:
            node["trusted_ca"]["filename"] = filename
            n += 1
        n += sum(set_trusted_ca(v, filename) for v in node.values())
    elif isinstance(node, list):
        n += sum(set_trusted_ca(v, filename) for v in node)
    return n


class Harness:
    def __init__(self, template):
        self.tpl = Template(template)
        self.image = self.tpl.params()["ProxyImage"]
        self.prefix = f"oamcpproxy-test-{secrets.token_hex(3)}"
        self.net6, self.net4, self.vol = (self.name(n) for n in ("net6", "net4", "certs"))
        self.results = []
        self.secret = secrets.token_urlsafe(30)  # 40 chars of [A-Za-z0-9_-]
        while self.secret.swapcase() == self.secret:
            self.secret = secrets.token_urlsafe(30)
        self.short_secret = secrets.token_urlsafe(8)[:10]  # valid characters, too short
        # name: (template parameters on top of BASE, environment, test CA instead of the system bundle)
        secret = {"OriginSecretArn": SECRET_ARN}
        self.scenarios = {
            "strip": ({}, {}, True),  # defaults: StripPathPrefix=true, ipv6-preferred, TLS verified
            "keep": ({"StripPathPrefix": "false"}, {}, True),
            "secret": (secret, {"PROXY_ORIGIN_SECRET": self.secret}, True),
            "nosecret": (secret, {}, True),
            "shortsecret": (secret, {"PROXY_ORIGIN_SECRET": self.short_secret}, True),
            "sysca": ({}, {}, False),
            "noverify": ({"TargetTlsVerify": "false"}, {}, False),
            "othersan": ({"TargetUrl": "https://other.test/"}, {}, True),  # not on the certificate
            "plain": ({"TargetUrl": "http://upstream.test/", "TargetPort": "8080"}, {}, True),
            "v4only": ({"TargetUrl": "https://v4only.test/"}, {}, True),
            "v4fixed": ({"EgressMode": "ipv4-fixed", "TargetIPv4": "192.0.2.10"}, {}, True),
        }
        self.configs = {}  # name: the configuration the container got

    def name(self, short):
        return f"{self.prefix}-{short}"

    def run(self, short, *args):
        docker("run", "-d", "--name", self.name(short), *args)

    def envoy_args(self, params, test_ca):
        """The container Command for these parameters; with test_ca the CA file is the test CA."""
        args = self.tpl.envoy_command(**{**BASE, **params})
        i = args.index("--config-yaml") + 1
        cfg = json.loads(args[i])
        if test_ca and not set_trusted_ca(cfg, TEST_CA) and params.get("TargetTlsVerify") != "false":
            raise RuntimeError(f"no trusted_ca in the rendered configuration for {params}")
        args[i] = json.dumps(cfg)
        return args, cfg

    def setup(self):
        subnet = f"fd00:5a:{secrets.randbelow(0xffff):x}::/64"
        r = docker("network", "create", "--ipv6", "--subnet", subnet, self.net6, check=False)
        if r.returncode:
            raise RuntimeError(f"the Docker daemon refused an IPv6 network ({r.stderr.strip()}); "
                               "ipv6-preferred mode cannot be tested without one")
        docker("network", "create", self.net4)  # IPv4 only
        docker("volume", "create", self.vol)
        docker("run", "--rm", "-v", f"{self.vol}:/certs", ALPINE, "sh", "-c", MAKE_CERTS)
        certs = ["-v", f"{self.vol}:/certs:ro"]
        for short, net, aliases in (("up", self.net6, ["upstream.test", "other.test"]),
                                    ("up4", self.net4, ["v4only.test"])):
            self.run(short, "--network", net, *[a for n in aliases for a in ("--network-alias", n)], *certs,
                     "-e", f"UPSTREAM_ID={aliases[0]}", PYTHON, "python", "-u", "-c", UPSTREAM)
        self.run("client", "--network", self.net6, "--network", self.net4, *certs, PYTHON, "sleep", "1800")
        for short, (params, env, test_ca) in self.scenarios.items():
            args, self.configs[short] = self.envoy_args(params, test_ca)
            nets = ["--network", self.net6] + (["--network", self.net4] if short == "v4only" else [])
            envs = [a for k, v in env.items() for a in ("-e", f"{k}={v}")]
            # As ECS: the image's own entrypoint and user, read-only root, nothing else writable.
            self.run(short, *nets, *envs, *certs, "--read-only", self.image, *args)
        waits = [dict(op="wait", host=h, port=8443, path="/ready", ca=TEST_CA,
                      headers={"Host": f"{h}:8443"}, status=200, name=c)
                 for h, c in (("upstream.test", "up"), ("v4only.test", "up4"))]
        waits += [dict(self.req(p, "/healthz"), op="wait", status=200, name=p) for p in self.scenarios]
        waits += [dict(self.req(p, P + "/ready", {"X-Origin-Verify": self.secret}), op="wait", status=200, name=p)
                  for p in ("strip", "keep", "secret", "noverify", "plain")]
        for w, r in zip(waits, self.client(waits)):
            if not r.get("ok"):  # e.g. Envoy rejected its configuration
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

    def access_log(self, short, paths, count=1, timeout=20):
        """Access log entries (JSON lines on stdout) of a proxy whose path is in `paths`. Envoy
        flushes the log every 10 s (--file-flush-interval-msec default), so wait for `count`."""
        end = time.time() + timeout
        while True:
            entries = []
            for ln in docker("logs", self.name(short), check=False).stdout.splitlines():
                try:
                    entry = json.loads(ln)
                except ValueError:
                    continue
                if entry.get("path") in paths:
                    entries.append(entry)
            if len(entries) >= count or time.time() > end:
                return entries
            time.sleep(0.5)

    def check(self, num, title, fn):
        try:
            conds = fn()
        except Exception as e:  # a broken check is a failed check; the others still run
            conds = [("check raised", False, repr(e))]
        bad = [f"{label} (got {got!r})" for label, ok, got in conds if ok is False]
        self.results.append((num, not bad))
        print(f"{'PASS' if not bad else 'FAIL'}  {num:>3}  {title}", flush=True)
        for b in bad:
            print(f"             - {b}")
        for label, ok, got in conds:
            if ok is None:
                print(f"             info: {label}: {got!r}")

    # ---- checks; each returns [(label, ok, got), ...]; ok None = reported only ----
    def c0_production(self):
        task = self.tpl.doc["Resources"]["ProxyTaskDefinition"]["Properties"]
        tpl_entry = task["ContainerDefinitions"][0]["EntryPoint"]
        image = json.loads(docker("image", "inspect", "-f", "{{json .Config}}", self.image).stdout)
        c = json.loads(docker("inspect", "-f", "{{json .}}", self.name("strip")).stdout)
        top = docker("top", self.name("strip")).stdout.splitlines()  # ps on the daemon host
        col = next((i for i, c in enumerate(top[0].split()) if c in ("UID", "USER")), 0) if top else 0
        uids = [ln.split()[col] for ln in top[1:] if ln.strip()]
        return [eq("image entrypoint = template EntryPoint", image.get("Entrypoint"), tpl_entry),
                eq("container started with the image entrypoint", c["Config"]["Entrypoint"], tpl_entry),
                eq("read-only root file system", c["HostConfig"]["ReadonlyRootfs"], True),
                ("image user is not root", image.get("User") not in ("", "0", "root"), image.get("User")),
                ("Envoy process runs as uid 65532", bool(uids) and set(uids) == {"65532"}, top)]

    def c1_routes(self):
        h, o, p, other, hq, hqs = self.client([
            self.req("strip", "/healthz"), self.req("strip", "/other"), self.req("strip", P),
            self.req("strip", "/_/proxy/other/x"), self.req("strip", "/healthz?x=1"),
            self.req("secret", "/healthz?x=1")])
        return [eq("/healthz 200 ok", (h.get("status"), h.get("text")), (200, "ok\n")),
                eq("/other 404", o.get("status"), 404),
                eq(f"{P} (no trailing slash) 404", p.get("status"), 404),
                eq("/_/proxy/other/x 404", other.get("status"), 404),
                info("/healthz?x=1 -> status, body", (hq.get("status"), hq.get("text"))),
                info("/healthz?x=1 with origin secret set, no header", (hqs.get("status"), hqs.get("text")))]

    def c2_strip(self):
        a, b, c = self.client([self.req("strip", SAMPLE),
                               self.req("strip", SAMPLE, {"CloudFront-Forwarded-Proto": "https"}),
                               self.req("strip", SAMPLE, {"X-Forwarded-Proto": "https"})])
        ea = a.get("json") or {}
        xff = [norm_ip(x) for v in hdr(ea, "X-Forwarded-For") for x in v.split(",")]
        sent = {"host", "accept-encoding", "x-forwarded-proto", "cloudfront-forwarded-proto"}
        added = [[k, v] for k, v in ea.get("headers", []) if k.lower() not in sent]
        down = a.get("headers") or []
        return [eq("200", a.get("status"), 200),
                eq("upstream path", ea.get("path"), SAMPLE[len(P):]),
                eq("Host upstream.test:8443", hdr(ea, "Host"), ["upstream.test:8443"]),
                eq("X-Forwarded-Host = client Host", hdr(ea, "X-Forwarded-Host"), [VHOST]),
                ("X-Forwarded-For contains the client", norm_ip(a.get("local", "?")) in xff,
                 (hdr(ea, "X-Forwarded-For"), a.get("local"))),
                eq("X-Forwarded-Proto https (CloudFront-Forwarded-Proto: https)",
                   hdr(b.get("json"), "X-Forwarded-Proto"), ["https"]),
                ("no x-envoy-* header reaches the upstream",
                 not [k for k, _ in ea.get("headers", []) if k.lower().startswith("x-envoy-")], added),
                ("no x-envoy-* header in the response", not [k for k, _ in down if k.lower().startswith("x-envoy-")],
                 down),
                ("upstream Server header kept", any(v.startswith("BaseHTTP/") for v in hdr(down, "Server")),
                 hdr(down, "Server")),
                info("X-Forwarded-Proto without CloudFront-Forwarded-Proto", hdr(ea, "X-Forwarded-Proto")),
                info("X-Forwarded-Proto when the client sends X-Forwarded-Proto: https only",
                     hdr(c.get("json"), "X-Forwarded-Proto")),
                info("headers the upstream got besides Host/Accept-Encoding", added)]

    def c3_keep(self):
        (a,) = self.client([self.req("keep", SAMPLE)])
        e = a.get("json") or {}
        return [eq("200", a.get("status"), 200), eq("upstream path unchanged", e.get("path"), SAMPLE),
                eq("Host upstream.test:8443", hdr(e, "Host"), ["upstream.test:8443"])]

    def c4_ipv6(self):
        (a,) = self.client([self.req("strip", P + "/v6")])
        seen = (a.get("json") or {}).get("client", "")
        mine = self.inspect_ip("strip", self.net6, "GlobalIPv6Address")
        ip = ipaddress.ip_address(seen) if seen else None
        return [("upstream saw an IPv6 client", bool(ip) and ip.version == 6 and not ip.ipv4_mapped, seen),
                (f"it is the proxy's IPv6 address {mine}", ip == ipaddress.ip_address(mine), seen)]

    def c5_ssrf(self):
        absolute = f"GET http://evil.test{P}/x HTTP/1.1\r\nHost: evil.test\r\nConnection: close\r\n\r\n"
        a, b, c, d, e = self.client([
            self.req("strip", P + "/x", {"Host": "evil.test"}),
            dict(op="raw", host=self.name("strip"), port=8080, data=absolute),
            self.req("keep", P + "/@evil.test/x"), self.req("strip", P + "/@evil.test/x"),
            self.req("strip", P + "//evil.test/x")])
        conds = []
        for label, echo, path in [("Host: evil.test", a.get("json"), "/x"),
                                  ("absolute-form request line", b.get("json"), "/x"),
                                  ("@evil.test keep", c.get("json"), P + "/@evil.test/x"),
                                  ("@evil.test strip", d.get("json"), "/@evil.test/x"),
                                  ("//evil.test strip", e.get("json"), "//evil.test/x")]:
            echo = echo or {}
            conds += [eq(f"{label}: reached upstream.test", echo.get("upstream"), "upstream.test"),
                      eq(f"{label}: Host upstream.test:8443", hdr(echo, "Host"), ["upstream.test:8443"]),
                      eq(f"{label}: path", echo.get("path"), path)]
        return conds

    def c6_methods(self):
        size, methods = 5 * 1024 * 1024, ("PUT", "PATCH", "DELETE")
        post, *rest = self.client([self.req("strip", P + "/upload", method="POST", body_len=size)]
                                  + [self.req("strip", P + "/m", method=m, body_len=10) for m in methods])
        e = post.get("json") or {}
        return [eq("POST 200", post.get("status"), 200), eq(f"upstream got {size} bytes", e.get("body_len"), size),
                eq("body sha256 matches", e.get("body_sha256"), post.get("sent_sha256"))] + [
                eq(f"{m} 200, seen as {m}", (r.get("status"), (r.get("json") or {}).get("method")), (200, m))
                for m, r in zip(methods, rest)]

    def c7_stream(self):
        data = f"GET {P}/stream HTTP/1.1\r\nHost: {VHOST}\r\nConnection: close\r\n\r\n"
        (r,) = self.client([dict(op="raw", host=self.name("strip"), port=8080, data=data, marker="chunk-1")])
        first, total = r.get("t_marker"), r.get("t_end", 0)
        return [("first chunk < 0.9 s", first is not None and first < 0.9, first),
                ("full response >= 2 s", total >= 2.0, total),
                ("all 3 chunks", "chunk-3" in r.get("text", ""), r.get("text", "")[-80:])]

    def c8_websocket(self):
        (r,) = self.client([dict(op="ws", host=self.name("strip"), port=8080, path=P + "/ws",
                                 vhost=VHOST, text="hello-through-proxy")])
        return [("101", " 101 " in r.get("status_line", ""), r.get("status_line") or r.get("error")),
                eq("Sec-WebSocket-Accept valid", r.get("accept_ok"), True),
                eq("echo came back", r.get("echo"), "echo:hello-through-proxy")]

    def c9_secret(self):
        wrong = self.secret[:-1] + ("A" if self.secret[-1] != "A" else "B")
        x = P + "/s"
        none, bad, swapped, right, health, *closed = self.client(
            [self.req("secret", x, {"X-Origin-Verify": v} if v else {})
             for v in (None, wrong, self.secret.swapcase(), self.secret)] + [self.req("secret", "/healthz")]
            + [self.req("nosecret", x), self.req("nosecret", x, {"X-Origin-Verify": ""}),
               self.req("nosecret", x, {"X-Origin-Verify": self.secret}), self.req("nosecret", "/healthz"),
               self.req("shortsecret", x, {"X-Origin-Verify": self.short_secret}),
               self.req("shortsecret", "/healthz")])
        seen = hdr(right.get("json"), "X-Origin-Verify")
        return [eq("no header 403", none.get("status"), 403),
                eq("wrong header (last character changed) 403", bad.get("status"), 403),
                eq("right secret in another letter case 403", swapped.get("status"), 403),
                eq("right header 200", right.get("status"), 200),
                ("upstream does not see X-Origin-Verify", right.get("json") is not None and not seen, seen),
                eq("/healthz 200 without header", health.get("status"), 200),
                eq("env var missing: no header / empty header / a 40-char header 403, /healthz 200",
                   [r.get("status") for r in closed[:4]], [403, 403, 403, 200]),
                eq("10-char env var: that value as header 403, /healthz 200",
                   [r.get("status") for r in closed[4:]], [403, 200])]

    def c10_tls(self):
        good, sysca, noverify, othersan = self.client([self.req(p, P + "/tls") for p in
                                                      ("strip", "sysca", "noverify", "othersan")])
        log = lambda p: [(e.get("status"), e.get("flags")) for e in self.access_log(p, ("/tls", P + "/tls"))]
        return [eq("test CA: 200", good.get("status"), 200),
                eq("SNI upstream.test", (good.get("json") or {}).get("sni"), "upstream.test"),
                ("system CA bundle: not 200", sysca.get("status") not in (200, None), sysca.get("status")),
                info("system CA bundle: status, body", (sysca.get("status"), sysca.get("text"))),
                info("system CA bundle: access log (status, flags)", log("sysca")),
                info("system CA bundle: Cache-Control on Envoy's 503",
                     hdr(sysca.get("headers") or [], "Cache-Control")),
                eq("TargetTlsVerify=false, system bundle: 200", noverify.get("status"), 200),
                ("test CA, host not in the certificate SAN (other.test): not 200",
                 othersan.get("status") not in (200, None), othersan.get("status")),
                info("SAN mismatch: body, access log", (othersan.get("text"), log("othersan")))]

    def c11_ipv4_fixed(self):
        args, cfg = self.envoy_args(self.scenarios["v4fixed"][0], test_ca=False)  # exactly as rendered
        test = docker("run", "--rm", "--read-only", self.image, *args, "--mode", "validate", check=False)
        clusters = cfg["static_resources"]["clusters"]
        eps = [(c["name"], c["type"], a["address"], a["port_value"]) for c in clusters
               for a in [c["load_assignment"]["endpoints"][0]["lb_endpoints"][0]["endpoint"]["address"]
                         ["socket_address"]]]
        nat64 = ipaddress.ip_address("64:ff9b::192.0.2.10")
        (r,) = self.client([self.req("v4fixed", P + "/x")])
        dialled = [e.get("upstream") for e in self.access_log("v4fixed", ("/x", P + "/x"))]
        return [("envoy --mode validate passes", test.returncode == 0, (test.stdout + test.stderr).strip()[-300:]),
                ("both clusters STATIC at 64:ff9b::192.0.2.10",
                 all(t == "STATIC" and ipaddress.ip_address(a) == nat64 for _, t, a, _ in eps), eps),
                eq("rendered address text", sorted({a for _, _, a, _ in eps}), ["64:ff9b::192.0.2.10"]),
                ("running proxy dialled [64:ff9b::c000:20a]:8443", bool(dialled) and all(
                    norm_ip(d.rsplit(":", 1)[0]) == str(nat64) and d.endswith(":8443") for d in dialled), dialled),
                info("its answer (nothing listens there)", (r.get("status"), r.get("text", "")[:120]))]

    def c12_ipv4_only_name(self):
        res, direct, *proxied = self.client(
            [dict(op="resolve", name="v4only.test"),
             dict(op="req", host="v4only.test", port=8443, path="/direct", ca=TEST_CA,
                  headers={"Host": "v4only.test:8443"})] + [self.req("v4only", P + "/x")] * 2)
        time.sleep(1)  # let the upstream's log catch up
        proxy_v4 = self.inspect_ip("v4only", self.net4, "IPAddress")
        seen = [norm_ip(ln.split()[1]) for ln in docker("logs", self.name("up4")).stdout.splitlines()
                if ln.startswith("conn ")]
        return [("control: v4only.test has an A record", bool(res.get("A")), res),
                eq("control: v4only.test has no AAAA record", res.get("AAAA"), []),
                eq("control: reachable over IPv4 from the test network",
                   (direct.get("json") or {}).get("upstream"), "v4only.test"),
                eq("proxy (also on that IPv4 network) answers 503", [p.get("status") for p in proxied], [503, 503]),
                (f"upstream copy never saw the proxy's IPv4 {proxy_v4}", proxy_v4 not in seen, seen),
                info("access log (status, flags)",
                     [(e.get("status"), e.get("flags")) for e in self.access_log("v4only", ("/x", P + "/x"), 2)])]

    def c13_no_cache(self):
        cached, missing, denied = self.client([self.req("strip", P + "/cached"), self.req("strip", "/other"),
                                               self.req("secret", P + "/cached")])
        h = cached.get("headers") or []
        return [eq("200", cached.get("status"), 200),
                eq("Cache-Control: no-store (upstream sent public, max-age=3600)", hdr(h, "Cache-Control"),
                   ["no-store"]),
                info("ETag passed through", hdr(h, "ETag")),
                info("Cache-Control on Envoy's own 404 / Lua 403",
                     [hdr(r.get("headers") or [], "Cache-Control") for r in (missing, denied)])]

    def c14_access_log(self):
        self.client([self.req("strip", P + "/log?token=secret")])
        entries = self.access_log("strip", ("/log", P + "/log", "/log?token=secret", P + "/log?token=secret"))
        out = docker("logs", self.name("strip"), check=False).stdout
        return [("an access log line (JSON on stdout) for the request", bool(entries), out[-300:]),
                ("its path has no query", bool(entries) and all("?" not in e["path"] for e in entries),
                 [e.get("path") for e in entries]),
                ("token=secret appears nowhere on stdout", "token=secret" not in out, None),
                info("the line", entries[-1] if entries else None)]

    def c15_plain_http(self):
        (a,) = self.client([self.req("plain", P + "/h?q=1")])
        e = a.get("json") or {}
        cluster = self.configs["plain"]["static_resources"]["listeners"][0]["filter_chains"][0]["filters"][0][
            "typed_config"]["route_config"]["virtual_hosts"][0]["routes"][1]["route"]["cluster"]
        return [eq("route uses cluster target_http", cluster, "target_http"),
                eq("200", a.get("status"), 200), eq("upstream got plain HTTP", e.get("tls"), False),
                eq("path", e.get("path"), "/h?q=1"),
                eq("Host upstream.test:8080", hdr(e, "Host"), ["upstream.test:8080"])]


def main():
    ap = argparse.ArgumentParser(description="Docker functional test of the oa-mcp-proxy Envoy configuration.")
    ap.add_argument("--template", type=Path, default=TEMPLATE, help=f"default {TEMPLATE}")
    args = ap.parse_args()
    h = Harness(args.template)
    print(f"prefix {h.prefix}, image {h.image}, template {args.template}", flush=True)
    try:
        h.setup()
        for num, title, fn in [
            (0, "runs as on ECS: image entrypoint, non-root, read-only root", h.c0_production),
            (1, "/healthz 200, everything else 404", h.c1_routes),
            (2, "default (strip): raw path, Host, X-Forwarded-*", h.c2_strip),
            (3, "StripPathPrefix=false: path unchanged", h.c3_keep),
            (4, "upstream reached over IPv6", h.c4_ipv6),
            (5, "SSRF: Host / absolute-form / @host / //host stay on upstream.test", h.c5_ssrf),
            (6, "5 MB POST complete; PUT PATCH DELETE pass", h.c6_methods),
            (7, "streaming (not buffered)", h.c7_stream),
            (8, "WebSocket upgrade and echo", h.c8_websocket),
            (9, "origin secret enforced, not forwarded, fails closed", h.c9_secret),
            (10, "TLS verification of the upstream (CA, SAN, off)", h.c10_tls),
            (11, "ipv4-fixed: validate, NAT64 endpoint", h.c11_ipv4_fixed),
            (12, "A-only name not reached in ipv6-preferred mode", h.c12_ipv4_only_name),
            (13, "no caching: Cache-Control no-store", h.c13_no_cache),
            (14, "access log without the query string", h.c14_access_log),
            (15, "http:// TargetUrl uses target_http", h.c15_plain_http),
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
