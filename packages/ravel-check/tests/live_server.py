"""Live servers for the server's tests: the real `ravel-security serve` in a subprocess, or uvicorn in a thread of
the test process when a test needs to hold a check still. Requests go over a real socket with http.client."""

import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time

KEY = "test-key-" + "k" * 40


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Response:
    def __init__(self, status: int, headers: dict[str, str], body: bytes):
        self.status, self.headers, self.body = status, headers, body

    @property
    def json(self):
        return json.loads(self.body)


def request(port: int, method: str, path: str, body=None, *, key: str | None = KEY, headers=None, raw: bytes | None = None,
            timeout: float = 10) -> Response:
    """One request. body is sent as JSON; raw is sent as it is."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    sent = {"Content-Type": "application/json"} if method == "POST" else {}
    if key is not None:
        sent["Authorization"] = f"Bearer {key}"
    sent.update(headers or {})
    data = raw if raw is not None else None if body is None else json.dumps(body).encode()
    try:
        conn.request(method, path, body=data, headers=sent)
        reply = conn.getresponse()
        return Response(reply.status, {k.lower(): v for k, v in reply.getheaders()}, reply.read())
    finally:
        conn.close()


def open_request(port: int, path: str = "/v1/check", *, length: int, sent: bytes = b"", key: str | None = KEY,
                 headers: dict[str, str] | None = None) -> socket.socket:
    """A socket that has sent a POST's head, saying the body is `length` bytes, and `sent` of the body: the rest is up
    to the test, or never comes."""
    sock = socket.create_connection(("127.0.0.1", port), timeout=10)
    head = {"Host": "127.0.0.1", "Content-Type": "application/json", "Content-Length": str(length), **(headers or {})}
    if key is not None:
        head["Authorization"] = f"Bearer {key}"
    lines = "".join(f"{name}: {value}\r\n" for name, value in head.items())
    sock.sendall(f"POST {path} HTTP/1.1\r\n{lines}\r\n".encode() + sent)
    return sock


def read_reply(sock: socket.socket, timeout: float = 10) -> Response:
    """The one answer on the socket, read up to its Content-Length."""
    sock.settimeout(timeout)
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(65536)
        if not chunk:
            raise ConnectionError(f"closed with no answer, after {data!r}")
        data += chunk
    head, _, body = data.partition(b"\r\n\r\n")
    status_line, *header_lines = head.decode("latin-1").split("\r\n")
    headers = {k.strip().lower(): v.strip() for k, _, v in (line.partition(":") for line in header_lines)}
    while len(body) < int(headers.get("content-length", "0")):
        chunk = sock.recv(65536)
        if not chunk:
            break
        body += chunk
    return Response(int(status_line.split()[1]), headers, body)


def closed_within(sock: socket.socket, seconds: float) -> bool:
    """Whether the server closes the connection within `seconds`, without sending anything more."""
    sock.settimeout(seconds)
    try:
        return sock.recv(65536) == b""
    except TimeoutError:
        return False
    except ConnectionResetError:
        return True


def wait_ready(port: int, process: subprocess.Popen | None = None, seconds: float = 60) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if process is not None and process.poll() is not None:
            raise RuntimeError(f"the server exited with {process.returncode}")
        try:
            if request(port, "GET", "/v1/health", key=None, timeout=2).status == 200:
                return
        except OSError:
            pass
        time.sleep(0.05)
    raise RuntimeError("the server did not become ready")


def clean_env(**env: str) -> dict[str, str]:
    """The test process's environment without any RAVEL_* variable, plus these."""
    out = {k: v for k, v in os.environ.items() if not k.startswith("RAVEL_")}
    out.update(env)
    return out


class Live:
    """`ravel-security serve` in a subprocess. Its log (stderr) goes to a file the test can read."""

    def __init__(self, *args: str, wait: bool = True, port: int | None = None, **env: str):
        self.port = port or int(env.setdefault("RAVEL_PORT", str(free_port())))
        self.log_file = tempfile.NamedTemporaryFile("w+", suffix=".log", delete=False)
        self.process = subprocess.Popen([sys.executable, "-m", "ravel.cli", "serve", *args], env=clean_env(**env),
                                        stdout=subprocess.DEVNULL, stderr=self.log_file)
        if wait:
            wait_ready(self.port, self.process)

    def request(self, method: str, path: str, body=None, **kwargs) -> Response:
        return request(self.port, method, path, body, **kwargs)

    def log(self) -> str:
        with open(self.log_file.name, encoding="utf-8") as f:
            return f.read()

    def log_lines(self) -> list[dict]:
        return [json.loads(line) for line in self.log().splitlines() if line.strip()]

    def logged(self, request_id: str, timeout: float = 5) -> dict:
        """The request's log line. The server writes it just after the answer, so a client can read the answer first."""
        deadline = time.monotonic() + timeout
        while True:
            lines = [x for x in self.log_lines() if x.get("event") == "request" and x.get("request_id") == request_id]
            if lines or time.monotonic() > deadline:
                assert lines, f"no log line for request {request_id}"
                return lines[0]
            time.sleep(0.02)

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(15)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()


def run_cli(*args: str, timeout: float = 60, **env: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "ravel.cli", *args], env=clean_env(**env), capture_output=True,
                          text=True, timeout=timeout)


class InProcess:
    """uvicorn serving an app in a thread of this process, on a real socket."""

    def __init__(self, app, wait: bool = True, **config):
        import uvicorn

        self.port = free_port()
        config = {"host": "127.0.0.1", "port": self.port, "log_config": None, "access_log": False, **config}
        self.server = uvicorn.Server(uvicorn.Config(app, **config))
        self.exit_code = None
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        if wait:
            self.wait_started()

    def _run(self) -> None:
        try:
            self.server.run()
        except SystemExit as e:  # uvicorn exits when the app's start-up fails
            self.exit_code = e.code

    def wait_started(self, seconds: float = 30) -> None:
        deadline = time.monotonic() + seconds
        while not self.server.started:
            if not self.thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("the server did not start")
            time.sleep(0.02)

    def request(self, method: str, path: str, body=None, **kwargs) -> Response:
        return request(self.port, method, path, body, **kwargs)

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(15)


class HeldCheck:
    """A check function that waits, inside its pool thread, until the test lets it go (warm-up excepted)."""

    def __init__(self, hold_warm_up: bool = False):
        import ravel

        self.check = ravel.check
        self.go = threading.Event()
        self.warm_go = threading.Event()
        if not hold_warm_up:
            self.warm_go.set()
        self.entered = threading.Semaphore(0)

    def __call__(self, text, direction="input", *, policy=None):
        if text == "warm-up":
            self.warm_go.wait(30)
        else:
            self.entered.release()
            self.go.wait(30)
        return self.check(text, direction, policy=policy)
