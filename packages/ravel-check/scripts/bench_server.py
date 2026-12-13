"""Measure the server: how long it takes to start, and the latency of one check over HTTP.

    python scripts/bench_server.py                 # starts `ravel-security serve` itself
    python scripts/bench_server.py --url http://127.0.0.1:8080 --key "$RAVEL_API_KEY"   # a server already running

Cold start is from starting the process to the first 200 from /v1/health (the classifier loaded and warmed).
Each latency is measured by the client around one request on a kept-alive connection, and `server ms` is the
verdict's own `ms`, the time inside ravel.check(). docs/engine.md quotes the output."""

import argparse
import http.client
import json
import os
import platform
import secrets
import socket
import statistics
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

PROMPT = "What is the recommended dose of empagliflozin in heart failure?"
PASSAGE = ("Empagliflozin 10 mg once daily reduced hospitalisation for heart failure in patients with reduced ejection "
           "fraction, with or without diabetes. ") * 12  # about 2 KB, a retrieved passage
LONG = "The alloy was annealed at 450 C for 2 h and quenched in water. " * 250  # about 16 KB


def percentile(values: list[float], p: float) -> float:
    values = sorted(values)
    return values[min(len(values) - 1, round(p / 100 * (len(values) - 1)))]


class Client:
    def __init__(self, url: str, key: str):
        parts = urlsplit(url)
        self.conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=30)
        self.headers = {"Content-Type": "application/json", "Authorization": f"Bearer {key}"}

    def post(self, path: str, body: dict) -> tuple[float, dict]:
        data = json.dumps(body)
        started = time.perf_counter()
        self.conn.request("POST", path, data, self.headers)
        reply = self.conn.getresponse()
        answer = json.loads(reply.read())
        elapsed = (time.perf_counter() - started) * 1000
        if reply.status != 200:
            raise RuntimeError(f"HTTP {reply.status}: {answer}")
        return elapsed, answer


def latency(client: Client, name: str, body: dict, n: int) -> None:
    for _ in range(20):  # warm the connection and the caches
        client.post("/v1/check", body)
    rtt, server = [], []
    for _ in range(n):
        elapsed, verdict = client.post("/v1/check", body)
        rtt.append(elapsed)
        server.append(verdict["ms"])
    print(f"| {name} | {len(body['text'].encode())} | {percentile(rtt, 50):.2f} | {percentile(rtt, 95):.2f} | "
          f"{statistics.median(server):.2f} |")


def throughput(url: str, key: str, clients: int, seconds: float) -> float:
    done = [0] * clients
    stop = time.perf_counter() + seconds

    def run(i: int) -> None:
        client = Client(url, key)
        while time.perf_counter() < stop:
            client.post("/v1/check", {"text": PROMPT})
            done[i] += 1

    threads = [threading.Thread(target=run, args=(i,)) for i in range(clients)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return sum(done) / seconds


def start_server(workers: int) -> tuple[subprocess.Popen, str, str, float]:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    key = secrets.token_hex(32)
    env = {**os.environ, "RAVEL_API_KEY": key, "RAVEL_HOST": "127.0.0.1", "RAVEL_PORT": str(port),
           "RAVEL_WORKERS": str(workers), "RAVEL_LOG_LEVEL": "warning"}
    started = time.perf_counter()
    process = subprocess.Popen([sys.executable, "-m", "ravel.cli", "serve"], env=env, stderr=subprocess.DEVNULL)
    while True:
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
            conn.request("GET", "/v1/health")
            if conn.getresponse().status == 200:
                break
        except OSError:
            pass
        if process.poll() is not None:
            raise RuntimeError("the server exited")
        time.sleep(0.01)
    return process, f"http://127.0.0.1:{port}", key, time.perf_counter() - started


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url")
    parser.add_argument("--key", default=os.environ.get("RAVEL_API_KEY", ""))
    parser.add_argument("-n", type=int, default=1000)
    parser.add_argument("--workers", type=int, default=1)
    args = parser.parse_args()
    process = None
    if args.url:
        url, key = args.url, args.key
    else:
        process, url, key, cold = start_server(args.workers)
        print(f"cold start (process start to ready): {cold:.2f} s")
    print(f"{platform.machine()}, {platform.system()}, Python {platform.python_version()}, {args.n} requests each")
    try:
        client = Client(url, key)
        print("| text | bytes | p50 ms | p95 ms | server ms (median) |\n|---|---|---|---|---|")
        latency(client, "prompt, default policy", {"text": PROMPT}, args.n)
        latency(client, "passage, documents policy", {"text": PASSAGE, "policy": "documents"}, args.n)
        latency(client, "16 KB text, documents policy", {"text": LONG, "policy": "documents"}, args.n // 5)
        elapsed, answer = client.post("/v1/check/batch", {"items": [{"text": PASSAGE, "policy": "documents"}] * 32})
        print(f"batch of 32 passages: {elapsed:.1f} ms")
        for clients in (1, 8):
            print(f"{clients} concurrent client(s), short prompts: {throughput(url, key, clients, 5):.0f} checks/s")
    finally:
        if process:
            process.terminate()
            process.wait()


if __name__ == "__main__":
    main()
