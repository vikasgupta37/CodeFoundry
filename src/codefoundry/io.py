import contextlib
import contextvars
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

RUN_DEADLINE = contextvars.ContextVar("run_deadline", default=None)


class Blocked(RuntimeError):
    """An external prerequisite or limit prevents further work."""


class Invalid(ValueError):
    """A candidate or validation result failed a deterministic check."""


def dump(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, indent=2, ensure_ascii=True, allow_nan=False)
        f.write("\n")
    os.replace(f.name, path)


def read(path: Path):
    return json.loads(path.read_text("utf-8"))


def write(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def digest(data: bytes | str) -> str:
    return hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()


def verifier_revision():
    import importlib.metadata
    root = Path(__file__).parent
    files = ["package.py", "repository.py", "validation.py", "scoring.py", "assets/pytest_driver.py", "assets/verify.py",
             "assets/Dockerfile", "assets/requirements.lock", "assets/solve.sh", "assets/test.sh"]
    return digest(json.dumps([importlib.metadata.version("harbor"), *[digest((root / p).read_bytes()) for p in files]]))


def fingerprint(root: Path) -> str:
    parts = []
    for p in sorted(root.rglob("*")):
        if p.is_symlink() or p.is_junction():
            raise Invalid("Linked package assets are forbidden")
        if p.is_file():
            parts.append((p.relative_to(root).as_posix(), digest(p.read_bytes())))
    return digest(json.dumps(parts))


def remaining(deadline: float, maximum: float) -> float:
    left = deadline - time.time()
    if left <= 0:
        raise Blocked("Run duration limit reached")
    return min(maximum, left)


def safe_env():
    names = ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP",
             "HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "DOCKER_HOST", "DOCKER_CONTEXT",
             "DOCKER_CONFIG", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH", "LANG", "LC_ALL")
    return {**{k: os.environ[k] for k in names if k in os.environ}, "GIT_TERMINAL_PROMPT": "0",
            "GIT_OPTIONAL_LOCKS": "0", "PYTHONUTF8": "1", "LITELLM_LOCAL_MODEL_COST_MAP": "True"}


def executable(name: str) -> str:
    sibling = Path(sys.executable).parent / (name + (".exe" if os.name == "nt" else ""))
    return str(sibling) if sibling.is_file() else shutil.which(name) or name


def cmd(args: list[str], *, cwd=None, timeout=120, data=None, check=True):
    if RUN_DEADLINE.get() is not None:
        timeout = remaining(RUN_DEADLINE.get(), timeout)
    try:
        p = subprocess.run(args, cwd=cwd, input=data, capture_output=True, env=safe_env(), timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        error = Blocked(f"{Path(args[0]).name} timed out after {timeout:.1f} seconds")
        error.stdout, error.stderr = exc.stdout or b"", exc.stderr or b""
        raise error from exc
    except OSError as exc:
        raise Blocked(f"{Path(args[0]).name} unavailable or timed out: {exc}") from exc
    if check and p.returncode:
        raise Invalid(p.stderr.decode("utf-8", "replace")[-2400:] or f"{args[0]} exited {p.returncode}")
    return p


@contextlib.contextmanager
def run_lock(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".lock").open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise Blocked("Another process owns this run") from exc
        yield
