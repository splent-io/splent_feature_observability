"""Alerts: what is sent, how often, and by whom.

An alert is a short message to the people who run the site (a Matrix room,
a Telegram chat, a mailbox): an unhandled error, a readiness check that
fails or recovers, a service a feature reported degraded. Three rules keep
them worth reading:

- **The same alert once per window.** ``OBSERVABILITY_ALERT_DEDUP_MINUTES``
  (60) after one went out, the same one (the same error at the same place,
  the same check, the same report) is counted and held back, and the next
  one says how many were. The processes of a container agree on it through
  small files in ``OBSERVABILITY_STATE_DIR``, under a lock, so four gunicorn
  workers do not send four copies.
- **A readiness check alerts once it has failed for a while**
  (``OBSERVABILITY_READINESS_GRACE_SECONDS``, 60), so a deploy that waits a
  few seconds for its database wakes nobody, and its recovery is told
  only when its failure was.
- **Nothing is sent from the request.** Alerts go through a queue drained by
  a thread of the process, with an app context of its own, so a slow
  homeserver delays no page and an error in a request whose database
  session is broken does not reach the mail outbox through that session.
  In the tests (``TASKS_MODE=sync``) they go before the call returns.

The framework's task runner is not used on purpose: a queued task waits for
the commit of the request that enqueued it, and the request of an
unhandled error is rolled back; in ``rq`` mode it waits for Redis, which may
be what is down.
"""

import atexit
import fcntl
import hashlib
import json
import logging
import os
import queue
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

#: The thread that sends the alerts. The error handlers ignore what is
#: logged from it, so a channel that fails cannot alert about itself.
SENDER_THREAD = "splent-observability"

#: Alerts waiting to be sent before new ones are dropped.
QUEUE_SIZE = 200

#: Seconds a process that ends waits for the alerts it queued. A command
#: (a cron job that reports what it found) ends right after its report, and
#: the sender is a daemon thread: without the wait, its alert went with it.
EXIT_WAIT = 15

ERROR = "error"
WARNING = "warning"
INFO = "info"


@dataclass
class Alert:
    """One message for the channels.

    ``key`` is what two alerts share when they are about the same thing, for
    the deduplication. ``held`` is how many like it were held back since the
    last one went out.
    """

    key: str
    title: str
    text: str = ""
    severity: str = ERROR
    held: int = 0
    channels: tuple = field(default=())

    def as_text(self, prefix: str = "") -> str:
        lines = [f"{prefix} {self.title}".strip()]
        if self.text:
            lines.append(self.text)
        if self.held:
            lines.append(f"{self.held} more like it since the last alert.")
        return "\n".join(lines)


class AlertState:
    """What was alerted, shared by the processes of one container.

    One small JSON file per key, under a lock file, in ``directory``. When
    the directory cannot be written, a dictionary of this process is used
    instead and the log says so once.
    """

    def __init__(self, directory: str | None = None):
        self.directory = directory or os.path.join(
            tempfile.gettempdir(), "splent-observability"
        )
        self._memory: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._warned = False

    # ── storage ─────────────────────────────────────────────────────────

    def _file(self, key: str) -> str:
        digest = hashlib.sha256(key.encode()).hexdigest()[:32]
        return os.path.join(self.directory, f"{digest}.json")

    @contextmanager
    def _locked(self):
        with self._lock:
            try:
                os.makedirs(self.directory, mode=0o700, exist_ok=True)
                handle = open(os.path.join(self.directory, ".lock"), "a")
            except OSError:
                if not self._warned:
                    self._warned = True
                    logger.warning(
                        "observability: %s cannot be written, so each process "
                        "deduplicates its own alerts.",
                        self.directory,
                    )
                yield False
                return
            with handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                try:
                    yield True
                finally:
                    fcntl.flock(handle, fcntl.LOCK_UN)

    def _read(self, shared: bool, key: str) -> dict | None:
        if not shared:
            return self._memory.get(key)
        try:
            with open(self._file(key)) as handle:
                return json.load(handle)
        except (OSError, ValueError):
            return None

    def _write(self, shared: bool, key: str, value: dict | None) -> None:
        if not shared:
            if value is None:
                self._memory.pop(key, None)
            else:
                self._memory[key] = value
            return
        path = self._file(key)
        try:
            if value is None:
                if os.path.exists(path):
                    os.remove(path)
                return
            temporary = f"{path}.{os.getpid()}.tmp"
            with open(temporary, "w") as handle:
                json.dump(value, handle)
            os.replace(temporary, path)
        except OSError:
            self._memory[key] = value

    # ── what the alerts ask ─────────────────────────────────────────────

    def throttle(self, key: str, window: float, now: float | None = None):
        """Whether an alert about ``key`` goes out now.

        None when one went out less than ``window`` seconds ago (this one is
        counted); otherwise how many were held back since that one, and this
        one is recorded as sent.
        """
        now = time.time() if now is None else now
        with self._locked() as shared:
            entry = self._read(shared, f"sent:{key}")
            if entry and now - entry.get("at", 0) < window:
                entry["held"] = entry.get("held", 0) + 1
                self._write(shared, f"sent:{key}", entry)
                return None
            held = entry.get("held", 0) if entry else 0
            self._write(shared, f"sent:{key}", {"at": now, "held": 0})
            return held

    def forget(self, key: str) -> None:
        with self._locked() as shared:
            self._write(shared, f"sent:{key}", None)

    def failing(self, name: str, now: float | None = None) -> float:
        """Record that the check ``name`` fails, and return since when."""
        now = time.time() if now is None else now
        with self._locked() as shared:
            entry = self._read(shared, f"down:{name}")
            if entry is None:
                entry = {"name": name, "since": now, "alerted": False}
                self._write(shared, f"down:{name}", entry)
            self._remember_down(shared, name)
            return entry["since"]

    def alerted(self, name: str) -> None:
        """Record that the failure of ``name`` was alerted on."""
        with self._locked() as shared:
            entry = self._read(shared, f"down:{name}")
            if entry is not None:
                entry["alerted"] = True
                self._write(shared, f"down:{name}", entry)

    def recovered(self, failing) -> list[dict]:
        """The checks that were failing and are not in ``failing`` any more,
        forgotten as they are returned, each with ``since`` and ``alerted``."""
        failing = set(failing)
        back = []
        with self._locked() as shared:
            names = self._read(shared, "down-names") or {"names": []}
            for name in list(names["names"]):
                if name in failing:
                    continue
                entry = self._read(shared, f"down:{name}")
                self._write(shared, f"down:{name}", None)
                names["names"].remove(name)
                if entry is not None:
                    back.append(entry)
            self._write(shared, "down-names", names)
        return back

    def _remember_down(self, shared: bool, name: str) -> None:
        names = self._read(shared, "down-names") or {"names": []}
        if name not in names["names"]:
            names["names"].append(name)
            self._write(shared, "down-names", names)


class Dispatcher:
    """Sends alerts to the channels, from a thread of the process.

    ``channels`` maps a channel's name to the object that sends to it
    (channels.py). An alert goes to the channels it names, or to every one.
    """

    def __init__(self, app, channels: dict, *, prefix: str = "", sync: bool = False):
        self.app = app
        self.channels = dict(channels)
        self.prefix = prefix
        self.sync = sync
        self._queue = None
        self._pid = None
        self._start_lock = threading.Lock()

    def submit(self, alert: Alert) -> None:
        """Send ``alert`` soon, or now in sync mode. Never raises."""
        if not self._targets(alert):
            return
        if self.sync:
            self.deliver(alert)
            return
        try:
            self._ensure_thread().put_nowait(alert)
        except queue.Full:
            logger.warning(
                "observability: %s alerts are waiting, so %r was dropped.",
                QUEUE_SIZE,
                alert.title,
            )

    def deliver(self, alert: Alert) -> dict:
        """Send ``alert`` now, from this thread. Returns, for each channel
        tried, None when it went or the reason it did not."""
        results = {}
        text = alert.as_text(self.prefix)
        for name, channel in self._targets(alert):
            try:
                with self.app.app_context():
                    channel.send(alert, text)
            except Exception as exc:
                # A warning, never an error: an error would be reported,
                # and could alert about the channel through the channel.
                logger.warning("observability: the %s alert did not go: %s", name, exc)
                results[name] = str(exc) or type(exc).__name__
            else:
                results[name] = None
        return results

    def _targets(self, alert: Alert) -> list:
        names = alert.channels or tuple(self.channels)
        return [(name, self.channels[name]) for name in names if name in self.channels]

    def _ensure_thread(self):
        with self._start_lock:
            # A process forked after the first alert (gunicorn's workers of
            # a preloaded app) has the queue but not the thread.
            if self._queue is None or self._pid != os.getpid():
                self._queue = queue.Queue(maxsize=QUEUE_SIZE)
                self._pid = os.getpid()
                thread = threading.Thread(
                    target=self._drain,
                    args=(self._queue,),
                    name=SENDER_THREAD,
                    daemon=True,
                )
                thread.start()
                atexit.register(self.wait, EXIT_WAIT)
            return self._queue

    def wait(self, timeout: float) -> bool:
        """Wait up to ``timeout`` seconds for the queued alerts to be sent.
        True when none is left. What a process runs as it ends."""
        alerts, deadline = self._queue, time.monotonic() + timeout
        if alerts is None or self._pid != os.getpid():
            return True
        while alerts.unfinished_tasks:
            if time.monotonic() >= deadline:
                logger.warning(
                    "observability: %s alerts were not sent before the end.",
                    alerts.unfinished_tasks,
                )
                return False
            time.sleep(0.05)
        return True

    def _drain(self, alerts) -> None:
        while True:
            alert = alerts.get()
            try:
                self.deliver(alert)
            finally:
                alerts.task_done()
