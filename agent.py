import http.client
import json
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

HOME = "/tmp/.testbox"
RETRY_CODES = {0, 408, 425, 429}
GONE_CODES = {401, 404, 409}
TUNNEL_TRIES = 60
BROKEN = (OSError, http.client.HTTPException)


def passes(code):
    return code in RETRY_CODES or code >= 500


def read_state(key, fallback=""):
    try:
        with open(os.path.join(HOME, key)) as handle:
            return handle.read().strip()
    except OSError:
        return fallback


def write_state(key, value):
    path = os.path.join(HOME, key)
    with open(path, "w") as handle:
        handle.write(value)
    os.chmod(path, 0o600)


def touch(path):
    with open(path, "a"):
        os.utime(path, None)


def mtime(path):
    try:
        return os.stat(path).st_mtime
    except OSError:
        return 0.0


class Box:
    def __init__(self):
        root = read_state("api_url").rstrip("/")
        self.base = root + "/v1/testboxes/" + urllib.parse.quote(read_state("testbox_id"), safe="")
        self.jwt = ("", 0.0)
        self.jwt_lock = threading.Lock()
        self.halted = threading.Event()
        self.open_tunnels = 0
        self.count_lock = threading.Lock()

    def identity(self):
        with self.jwt_lock:
            value, at = self.jwt
            if value and time.time() - at < 100:
                return value
            sep = "&" if "?" in read_state("oidc_url") else "?"
            ask = urllib.request.Request(
                read_state("oidc_url") + sep + "audience=xenoci-testbox",
                headers={"Authorization": "Bearer " + read_state("oidc_request_token")},
            )
            with urllib.request.urlopen(ask, timeout=20) as answer:
                value = json.loads(answer.read().decode())["value"]
            self.jwt = (value, time.time())
            return value

    def request(self, path, body=None, wait=60, kind="application/octet-stream"):
        headers = {"Authorization": "Bearer " + self.identity()}
        if body is not None:
            headers["Content-Type"] = kind
        req = urllib.request.Request(self.base + path, data=body, headers=headers, method="GET" if body is None else "POST")
        return urllib.request.urlopen(req, timeout=wait)

    def report(self, status):
        payload = {
            "status": status,
            "working_directory": os.environ.get("GITHUB_WORKSPACE") or read_state("working_directory"),
            "adopted_run_id": os.environ.get("GITHUB_RUN_ID") or read_state("adopted_run_id"),
        }
        try:
            with self.request("/phone-home", json.dumps(payload).encode(), 30, "application/json") as answer:
                return answer.status, answer.read()
        except urllib.error.HTTPError as failure:
            return failure.code, failure.read()
        except Exception as failure:
            return 0, str(failure).encode()

    def hello(self, budget=90):
        deadline = time.time() + budget
        while True:
            code, raw = self.report("hydrating")
            if 200 <= code < 300:
                data = json.loads(raw.decode() or "{}")
                write_state("ssh_public_key", (data.get("ssh_public_key") or "").strip() + "\n")
                write_state("idle_timeout", str(data.get("idle_timeout") or 30))
                return 0
            if not passes(code):
                print("::error::XenoBox refused this sandbox (HTTP %d): %s" % (code, raw.decode(errors="replace")))
                return 1
            if time.time() >= deadline:
                print("::error::XenoBox API did not answer within %d s (last HTTP %d)" % (budget, code))
                return 1
            time.sleep(2)

    def bridge(self, tunnel):
        lane = "/vm/tun/" + tunnel
        try:
            local = socket.create_connection(("127.0.0.1", 22), 10)
        except OSError:
            self.close_tunnel(lane)
            return
        local.settimeout(None)
        with self.count_lock:
            self.open_tunnels += 1
        ended = threading.Event()

        def end():
            if ended.is_set():
                return
            ended.set()
            try:
                local.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self.close_tunnel(lane)

        def outbound():
            sequence = 0
            try:
                while not ended.is_set():
                    chunk = local.recv(131072)
                    if not chunk:
                        return
                    sequence += 1
                    if not self.send_chunk(lane, sequence, chunk):
                        return
            except OSError:
                return
            finally:
                end()

        sender = threading.Thread(target=outbound, daemon=True)
        sender.start()
        try:
            self.receive(lane, local, ended)
        finally:
            end()
            sender.join(5)
            with self.count_lock:
                self.open_tunnels -= 1

    def send_chunk(self, lane, sequence, chunk):
        misses = 0
        while misses < TUNNEL_TRIES:
            try:
                self.request("%s/up?seq=%d" % (lane, sequence), chunk).read()
                return True
            except urllib.error.HTTPError as failure:
                if failure.code == 429:
                    time.sleep(0.25)
                    continue
                if not passes(failure.code):
                    return False
            except BROKEN:
                pass
            misses += 1
            time.sleep(0.5)
        return False

    def receive(self, lane, local, ended):
        cursor, misses = 0, 0
        while not ended.is_set():
            try:
                answer = self.request("%s/down?after=%d" % (lane, cursor))
                chunk = answer.read()
            except BROKEN as failure:
                misses += 1
                gone = isinstance(failure, urllib.error.HTTPError) and not passes(failure.code)
                if gone or misses > TUNNEL_TRIES:
                    return
                time.sleep(0.5)
                continue
            misses = 0
            if chunk:
                try:
                    local.sendall(chunk)
                except OSError:
                    return
            cursor = int(answer.headers.get("x-box-seq") or cursor)
            if answer.headers.get("x-box-eof"):
                return

    def close_tunnel(self, lane):
        try:
            self.request(lane + "/close", b"", 10).read()
        except Exception:
            pass

    def pulse(self):
        while not self.halted.wait(30):
            with self.count_lock:
                busy = self.open_tunnels > 0
            if busy:
                touch(os.path.join(HOME, "tunnel_activity"))
            try:
                with self.request("/heartbeat", b"{}", 10, "application/json") as answer:
                    if json.loads(answer.read().decode() or "{}").get("stop"):
                        self.halted.set()
            except urllib.error.HTTPError as failure:
                if failure.code in GONE_CODES:
                    self.halted.set()
            except Exception:
                pass

    def serve(self):
        threading.Thread(target=self.pulse, daemon=True).start()
        backoff = 0
        while not self.halted.is_set():
            try:
                with self.request("/vm/tun") as answer:
                    news = json.loads(answer.read().decode() or "{}")
                backoff = 0
            except urllib.error.HTTPError as failure:
                if failure.code in GONE_CODES:
                    return 0
                backoff += 1
                time.sleep(min(30, backoff))
                continue
            except Exception:
                backoff += 1
                time.sleep(min(30, backoff))
                continue
            for tunnel in news.get("tunnels") or []:
                threading.Thread(target=self.bridge, args=(tunnel,), daemon=True).start()
            if news.get("stop"):
                self.halted.set()
        return 0


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ValueError):
        return False


def hold(box):
    try:
        minutes = max(1, int(read_state("idle_timeout", "30")))
    except ValueError:
        minutes = 30
    try:
        server = int(read_state("serve_pid", "0"))
    except ValueError:
        server = 0
    marks = [os.path.expanduser("~/.testbox-last-activity"), os.path.join(HOME, "tunnel_activity")]
    seen = time.time()
    print("XenoBox sandbox %s is ready. It stays up until it is idle for %d min." % (read_state("testbox_id"), minutes))
    print("Working directory: %s" % read_state("working_directory"))
    print("Run commands in it from your computer: box sandbox run --id %s -- <command>" % read_state("testbox_id"))
    while True:
        time.sleep(30)
        if not alive(server):
            print("XenoBox stopped this sandbox.")
            return 0
        seen = max([seen] + [mtime(m) for m in marks])
        if time.time() - seen >= minutes * 60:
            print("No activity for %d min, closing the sandbox." % minutes)
            box.report("completed")
            try:
                os.kill(server, 15)
            except OSError:
                pass
            return 0


def main(argv):
    box = Box()
    verb = argv[1] if len(argv) > 1 else ""
    if verb == "hello":
        return box.hello()
    if verb == "serve":
        return box.serve()
    if verb == "report":
        code, raw = box.report(argv[2])
        if not 200 <= code < 300:
            print("::warning::XenoBox did not accept status %s (HTTP %d): %s" % (argv[2], code, raw.decode(errors="replace")))
        return 0
    if verb == "hold":
        return hold(box)
    print("usage: agent.py hello|serve|report <status>|hold", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
