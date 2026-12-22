"""The ticket board: one folder per stage, one Markdown file per ticket.

    <board>/TODO/      waiting to be picked up
    <board>/Testing/   tests being written (test-driven: before the implementation)
    <board>/Doing/     being implemented
    <board>/Done/      finished
    <board>/Failed/    gave up after the retry limit
    <board>/.locks/    one lock file per ticket being worked on, and .pull (see in_use)

A ticket's stage is the folder it is in. A ticket is being worked on exactly
when its lock file is locked (flock). The lock belongs to the runner process,
so if a runner dies or is stopped its locks are released at once, and the
ticket stays in its stage folder for the next runner to resume. Several
runners on one machine can share a board; flock does not work across
machines on most network filesystems.
"""
import contextlib
import fcntl
import os
import time

STAGES = ("TODO", "Testing", "Doing", "Done", "Failed")
PICK_ORDER = ("Doing", "Testing", "TODO")   # finish work in progress before starting new


class Ticket:
    def __init__(self, board, name, stage, lock_fd):
        self.board, self.name, self.stage, self._lock = board, name, stage, lock_fd

    @property
    def path(self):
        return os.path.join(self.board.root, self.stage, self.name)

    def read(self):
        with open(self.path, encoding="utf-8", errors="replace") as f:
            return f.read()

    def append(self, text):
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(text)

    def move(self, stage):
        os.rename(self.path, os.path.join(self.board.root, stage, self.name))
        self.stage = stage

    def release(self):
        if self._lock is not None:
            fcntl.flock(self._lock, fcntl.LOCK_UN)
            os.close(self._lock)
            self._lock = None


class Board:
    def __init__(self, root):
        self.root = os.path.realpath(root)
        self.locks = os.path.join(self.root, ".locks")
        self.make_folders()
        ignore = os.path.join(self.locks, ".gitignore")   # locks never belong in a commit
        if not os.path.exists(ignore):
            with open(ignore, "w") as f:
                f.write("*\n")

    def make_folders(self):
        """Also needed after a pull: git removes folders it has emptied."""
        for d in (*STAGES, ".locks"):
            os.makedirs(os.path.join(self.root, d), exist_ok=True)

    @contextlib.contextmanager
    def in_use(self):
        """Held while looking for and working on a ticket; waits for a pull to finish."""
        fd = os.open(os.path.join(self.locks, ".pull"), os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_SH)
            yield
        finally:
            os.close(fd)

    @contextlib.contextmanager
    def idle(self):
        """For pulling: yields True if no runner is using the folder, and keeps them out meanwhile."""
        fd = os.open(os.path.join(self.locks, ".pull"), os.O_RDWR | os.O_CREAT, 0o644)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                free = True
            except BlockingIOError:
                free = False
            yield free
        finally:
            os.close(fd)

    def tickets(self, stage):
        folder = os.path.join(self.root, stage)
        return sorted(n for n in os.listdir(folder)
                      if n.endswith(".md") and os.path.isfile(os.path.join(folder, n)))

    def claim(self, runner_id):
        """Lock and return the next ticket to work on, or None.
        Doing comes first, then Testing, then TODO; by file name within a stage."""
        for stage in PICK_ORDER:
            for name in self.tickets(stage):
                fd = self._try_lock(name)
                if fd is None:
                    continue                  # another runner has it
                if not os.path.exists(os.path.join(self.root, stage, name)):
                    self._unlock(fd)          # it moved on before we got the lock
                    continue
                os.ftruncate(fd, 0)
                os.write(fd, f"{runner_id} pid {os.getpid()} since {time.strftime('%Y-%m-%d %H:%M:%S')}\n".encode())
                return Ticket(self, name, stage, fd)
        return None

    def holder(self, name):
        """Who is working on a ticket, or None if nobody is."""
        fd = self._try_lock(name)
        if fd is not None:
            self._unlock(fd)
            return None
        try:
            with open(self._lock_path(name)) as f:
                return f.read().strip() or "unknown runner"
        except OSError:
            return "unknown runner"

    def status(self):
        lines = []
        for stage in STAGES:
            names = self.tickets(stage)
            lines.append(f"{stage} ({len(names)})")
            for n in names:
                who = self.holder(n) if stage in PICK_ORDER else None
                lines.append(f"  {n}" + (f"   <- {who}" if who else ""))
        return "\n".join(lines)

    def _lock_path(self, name):
        return os.path.join(self.locks, name + ".lock")

    def _try_lock(self, name):
        fd = os.open(self._lock_path(name), os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            os.close(fd)
            return None

    @staticmethod
    def _unlock(fd):
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
