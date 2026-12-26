"""One job per connection: {"code", "data", "timeout_s"} in, {"ok", "result" | "error", "printed"} out, one JSON line each.

The code finds its input in `data` and leaves its answer in `result`. Every job runs as a user of its own in a folder of its
own, so jobs cannot see or stop each other or this server."""

import json
import os
import resource
import shutil
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading

SOCKET, LIMIT = "/run/sandbox/runner.sock", 200_000
PROGRAM = """
import json, sys
data = json.load(open("in.json"))
space = {"data": data, "__name__": "analysis"}
exec(compile(open("code.py").read(), "analysis", "exec"), space)
json.dump(space.get("result"), open("out.json", "w"), default=str)
"""
slots, count, lock = threading.Semaphore(4), 0, threading.Lock()


def limits() -> None:
    mb = 1024 * 1024
    for what, most in (
        (resource.RLIMIT_AS, 1024 * mb), (resource.RLIMIT_FSIZE, 10 * mb), (resource.RLIMIT_NOFILE, 64),
        (resource.RLIMIT_CORE, 0),
    ):  # fmt: skip
        resource.setrlimit(what, (most, most))


def stop_everything_of(uid: int) -> None:
    """Also what a job started and detached from itself."""
    kill = [sys.executable, "-I", "-S", "-c", "import os; os.kill(-1, 9)"]
    subprocess.run(kill, user=uid, group=uid, extra_groups=[], stderr=subprocess.DEVNULL, check=False)


def run(job: dict) -> dict:
    global count
    with lock:
        count += 1
        uid = 20_000 + count % 40_000
    folder = tempfile.mkdtemp(dir="/work")
    try:
        for name, text in (("code.py", job["code"]), ("in.json", json.dumps(job.get("data")))):
            with open(os.path.join(folder, name), "w") as f:
                f.write(text)
        os.chmod(folder, 0o700)
        os.chown(folder, uid, uid)
        for name in ("code.py", "in.json"):
            os.chown(os.path.join(folder, name), uid, uid)
        cpu = min(int(job.get("timeout_s", 30)), 60)
        with open(os.path.join(folder, "log"), "w+") as log:
            p = subprocess.Popen(
                [sys.executable, "-I", "-c", PROGRAM], cwd=folder, stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                env={"PATH": "/usr/local/bin", "HOME": folder, "OPENBLAS_NUM_THREADS": "1"},
                preexec_fn=limits, start_new_session=True, user=uid, group=uid, extra_groups=[],
            )  # fmt: skip
            try:
                code = p.wait(cpu)
            except subprocess.TimeoutExpired:
                stop_everything_of(uid)
                p.wait()
                return {"ok": False, "error": f"stopped after {cpu} seconds"}
            finally:
                stop_everything_of(uid)
            log.seek(0)
            printed = log.read()[-4000:]
        if code != 0:
            return {"ok": False, "error": (printed.strip().splitlines() or ["the code failed"])[-1][:500]}
        path = os.path.join(folder, "out.json")
        # The job may have replaced its answer with a link to something else.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd) as f:
            text = f.read(LIMIT + 1)
        if len(text) > LIMIT:
            return {"ok": False, "error": "the result is too large"}
        return {"ok": True, "result": json.loads(text), "printed": printed}
    except (OSError, ValueError) as exc:
        return {"ok": False, "error": f"no usable result ({type(exc).__name__})"}
    finally:
        shutil.rmtree(folder, ignore_errors=True)


class Job(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        line = self.rfile.readline(2_000_000)
        try:
            job = json.loads(line)
        except ValueError:
            return
        with slots:
            self.wfile.write(json.dumps(run(job)).encode() + b"\n")


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


def check() -> int:
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(5)
        s.connect(SOCKET)
        s.sendall(b'{"code": "result = data[0] + 1", "data": [1], "timeout_s": 3}\n')
        return 0 if json.loads(s.makefile().readline()).get("result") == 2 else 1


if __name__ == "__main__":
    if sys.argv[1:] == ["check"]:
        sys.exit(check())
    if os.path.exists(SOCKET):
        os.unlink(SOCKET)
    with Server(SOCKET, Job) as server:
        os.chmod(SOCKET, 0o666)
        os.chmod("/run/sandbox", 0o755)
        server.serve_forever()
