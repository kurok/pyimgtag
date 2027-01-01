"""Tests for ``pyimgtag watch``: lock, stability gate, incremental loop, service dispatch."""

from __future__ import annotations

import contextlib
import os
import subprocess  # nosec B404
import sys
import textwrap
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from pyimgtag.commands.watch import WatchLock, WatchLockHeld, _Watcher, lock_path_for_db
from pyimgtag.main import build_parser, main
from pyimgtag.models import ImageResult, TagResult
from pyimgtag.progress_db import ProgressDB
from pyimgtag.run_session import RunSession
from tests.workflows.library_seed import time_limit


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("PYIMGTAG_NO_UPDATE_CHECK", "1")
    monkeypatch.setenv("PYIMGTAG_NO_WEB", "1")
    monkeypatch.delenv("PYIMGTAG_VOCABULARY", raising=False)
    monkeypatch.delenv("PYIMGTAG_PROMPT_TEMPLATE", raising=False)


# --- lock ----------------------------------------------------------------------------------


def test_lock_path_for_db(tmp_path):
    assert lock_path_for_db(tmp_path / "p.db") == tmp_path / "p.db.watch.lock"
    default = lock_path_for_db(None)
    assert default.name == "progress.db.watch.lock" and ".cache" in default.parts


def test_lock_acquire_release_and_contention(tmp_path):
    path = tmp_path / "x.lock"
    with WatchLock(path):
        assert path.read_text() == str(os.getpid())
        # Held → refused, with the pid in the message, and still held afterwards.
        for _ in range(2):
            with pytest.raises(WatchLockHeld, match=str(os.getpid())):
                WatchLock(path).acquire()
    assert not path.exists()


def test_a_live_pid_holds_the_lock_where_files_cannot_be_locked(tmp_path, monkeypatch):
    monkeypatch.setattr("pyimgtag.commands.watch._lock_file", lambda _fd: None)
    path = tmp_path / "x.lock"
    path.write_text(str(os.getppid()))
    with pytest.raises(WatchLockHeld, match=str(os.getppid())):
        WatchLock(path).acquire()
    path.write_text("not-a-pid")
    with WatchLock(path):
        assert path.read_text() == str(os.getpid())
    assert not path.exists()


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="Windows recycles PIDs fast enough that the dead pid above can already "
    "belong to a new live process, making _pid_alive() flaky",
)
def test_lock_reclaims_stale_and_garbage(tmp_path):
    path = tmp_path / "x.lock"
    proc = subprocess.Popen([sys.executable, "-c", "pass"])  # nosec B603
    proc.wait()
    path.write_text(str(proc.pid))  # dead pid
    with WatchLock(path):
        assert path.read_text() == str(os.getpid())
    path.write_text("not-a-pid")
    with WatchLock(path):
        assert path.read_text() == str(os.getpid())
    assert not path.exists()


def test_lock_release_does_not_remove_foreign_lock(tmp_path):
    path = tmp_path / "x.lock"
    lock = WatchLock(path)
    lock.acquire()
    path.write_text("424242")  # someone else took it over
    lock.release()
    assert path.exists()


# --- stability gate / candidates -------------------------------------------------------


def _watcher(tmp_path: Path, db: Path) -> _Watcher:
    args = build_parser().parse_args(["watch", "--input-dir", str(tmp_path), "--db", str(db)])
    return _Watcher(args, RunSession(command="watch"), None, {"jpg"})


def test_candidates_stability_gate_and_change_detection(tmp_path):
    db = tmp_path / "p.db"
    ProgressDB(db_path=db).close()
    photo = tmp_path / "a.jpg"
    photo.write_bytes(b"x")
    w = _watcher(tmp_path, db)

    todo, pending = w._candidates([photo])
    assert todo == [] and pending == 1  # first sighting: not yet stable

    photo.write_bytes(b"xx")  # still growing
    todo, pending = w._candidates([photo])
    assert todo == [] and pending == 1

    todo, pending = w._candidates([photo])
    assert todo == [photo] and pending == 0  # stable now

    with ProgressDB(db_path=db) as pdb:
        pdb.mark_done(photo, ImageResult(file_path=str(photo), tags=["t"]))
    todo, _ = w._candidates([photo])
    assert todo == []  # complete in DB → never re-hit

    photo.write_bytes(b"changed!")
    os.utime(photo, (time.time() + 5, time.time() + 5))
    w._candidates([photo])  # pending
    todo, _ = w._candidates([photo])
    assert todo == [photo]  # changed size/mtime → re-processed


def test_candidates_skips_failed_until_changed(tmp_path):
    db = tmp_path / "p.db"
    ProgressDB(db_path=db).close()
    photo = tmp_path / "a.jpg"
    photo.write_bytes(b"x")
    w = _watcher(tmp_path, db)
    w._candidates([photo])
    todo, _ = w._candidates([photo])
    assert todo == [photo]
    w.failed[str(photo)] = w.previous[str(photo)]
    assert w._candidates([photo])[0] == []
    photo.write_bytes(b"xy")
    w._candidates([photo])
    assert w._candidates([photo])[0] == [photo]  # failure memory dropped on change
    assert str(photo) not in w.failed


# --- end-to-end loop ---------------------------------------------------------------------


def _run_watch(argv: list[str], tag_image, ollama_url_ok: bool = True) -> int:
    with (
        patch("pyimgtag.commands.run.check_ollama", return_value=(ollama_url_ok, "")),
        patch("pyimgtag.commands.run.OllamaClient") as cls,
    ):
        client = MagicMock()
        client.tag_image.side_effect = tag_image
        client.prompt_builder = None
        cls.return_value = client
        return main(["watch", *argv])


def test_watch_tags_new_files_and_never_rehits_unchanged(tmp_path, capsys):
    photos = tmp_path / "photos"
    photos.mkdir()
    (photos / "a.jpg").write_bytes(b"a")
    db = tmp_path / "p.db"
    calls: list[str] = []

    def tag_image(path, context=None):
        calls.append(Path(path).name)
        if Path(path).name == "a.jpg":
            (photos / "b.jpg").write_bytes(b"bb")  # "added after startup"
        return TagResult(tags=["t"], summary="s")

    rc = _run_watch(
        [
            "--input-dir",
            str(photos),
            "--db",
            str(db),
            "--interval",
            "0.01",
            "--max-cycles",
            "5",
            "--no-web",
        ],
        tag_image,
    )
    assert rc == 0
    # cycle1: a pending; cycle2: a tagged (+ b appears); cycle3: b pending;
    # cycle4: b tagged; cycle5: nothing. Unchanged files never re-hit the model.
    assert calls == ["a.jpg", "b.jpg"]
    with ProgressDB(db_path=db) as pdb:
        names = sorted(Path(r["file_path"]).name for r in pdb.query_images())
    assert names == ["a.jpg", "b.jpg"]
    err = capsys.readouterr().err
    assert "[watch] cycle 1: checked 1 · pending 1 · new 0 · tagged 0 · errors 0" in err
    assert "[watch] cycle 2: checked 1 · pending 0 · new 1 · tagged 1 · errors 0" in err
    assert "[watch] cycle 4: checked 2 · pending 0 · new 1 · tagged 1 · errors 0" in err
    assert "[watch] cycle 5: checked 2 · pending 0 · new 0 · tagged 0 · errors 0" in err
    assert not lock_path_for_db(db).exists()


def test_watch_failed_file_not_retried_until_changed(tmp_path, capsys):
    photos = tmp_path / "photos"
    photos.mkdir()
    (photos / "a.jpg").write_bytes(b"a")
    db = tmp_path / "p.db"
    calls: list[str] = []

    def tag_image(path, context=None):
        calls.append(Path(path).name)
        return TagResult(error="boom")

    rc = _run_watch(
        ["--input-dir", str(photos), "--db", str(db), "--interval", "0.01", "--max-cycles", "4"],
        tag_image,
    )
    assert rc == 0
    assert calls == ["a.jpg"]
    assert "errors 1" in capsys.readouterr().err


def test_watch_keeps_looping_while_ollama_is_down(tmp_path, capsys):
    """``watch`` reuses the tagging loop, not ``cmd_run``: no fail-fast abort (#391)."""
    photos = tmp_path / "photos"
    photos.mkdir()
    (photos / "a.jpg").write_bytes(b"a")
    db = tmp_path / "p.db"
    calls: list[str] = []

    def tag_image(path, context=None):
        calls.append(Path(path).name)
        return TagResult(error="Ollama request failed: connection refused")

    with (
        patch(
            "pyimgtag.commands.run.check_ollama_model", return_value=(False, "not pulled")
        ) as model_check,
    ):
        rc = _run_watch(
            [
                "--input-dir",
                str(photos),
                "--db",
                str(db),
                "--interval",
                "0.01",
                "--max-cycles",
                "4",
            ],
            tag_image,
            ollama_url_ok=False,
        )

    assert rc == 0
    err = capsys.readouterr().err
    assert "[watch] cycle 4:" in err
    assert "Error: " not in err
    assert calls == ["a.jpg"]
    model_check.assert_not_called()


def test_watch_keeps_looping_after_an_all_failed_cycle(tmp_path, capsys):
    """An all-failed cycle is exit code 3 for ``run``; ``watch`` must not stop (#392)."""
    photos = tmp_path / "photos"
    photos.mkdir()
    (photos / "a.jpg").write_bytes(b"a")
    (photos / "b.jpg").write_bytes(b"b")
    db = tmp_path / "p.db"

    def tag_image(path, context=None):
        return TagResult(error="Ollama request failed: HTTP 500")

    rc = _run_watch(
        ["--input-dir", str(photos), "--db", str(db), "--interval", "0.01", "--max-cycles", "5"],
        tag_image,
    )
    assert rc == 0
    err = capsys.readouterr().err
    assert "errors 2" in err
    assert "[watch] cycle 5:" in err


def test_watch_second_instance_exits_with_holder_pid(tmp_path, capsys):
    photos = tmp_path / "photos"
    photos.mkdir()
    db = tmp_path / "p.db"
    with WatchLock(lock_path_for_db(db)):
        rc = _run_watch(["--input-dir", str(photos), "--db", str(db), "--max-cycles", "1"], None)
    assert rc == 1
    err = capsys.readouterr().err
    assert f"pid {os.getpid()}" in err and "already using this DB" in err


def test_a_signal_during_any_moment_of_the_wait_ends_watch(tmp_path):
    """SIGTERM used to hang: the handler set the event the loop was waiting on.

    The child sends itself the signal at the one point where that wait holds
    the lock of the event.
    """
    script = textwrap.dedent(
        """
        import signal, sys, threading
        from pyimgtag.main import main

        owned = threading.Condition._is_owned

        def interrupted(condition):
            if callable(signal.getsignal(signal.SIGTERM)):  # watch is in its loop
                threading.Condition._is_owned = owned
                signal.raise_signal(signal.SIGTERM)
            return owned(condition)

        threading.Condition._is_owned = interrupted
        sys.exit(main(sys.argv[1:]))
        """
    )
    args = ["watch", "--input-dir", str(tmp_path), "--db", str(tmp_path / "p.db")]
    args += ["--interval", "0.1", "--max-cycles", "3", "--no-web"]
    done = subprocess.run(  # nosec B603
        [sys.executable, "-c", script, *args], capture_output=True, text=True, timeout=30
    )
    assert done.returncode == 0, done.stderr


def test_watch_dashboard_stop_request_ends_loop(tmp_path):
    """The dashboard Stop button (session.request_stop) ends watch after the cycle."""
    photos = tmp_path / "photos"
    photos.mkdir()
    (photos / "a.jpg").write_bytes(b"a")
    db = tmp_path / "p.db"
    started: list[RunSession] = []
    real_bootstrap = "pyimgtag.webapp.bootstrap.start_dashboard_for"

    def fake_bootstrap(args, command):
        s = RunSession(command=command)
        started.append(s)
        return s, None

    def tag_image(path, context=None):
        started[0].request_stop()  # press Stop while the first image is in flight
        return TagResult(tags=["t"])

    with patch(real_bootstrap, side_effect=fake_bootstrap):
        rc = _run_watch(
            ["--input-dir", str(photos), "--db", str(db), "--interval", "30", "--max-cycles", "0"],
            tag_image,
        )
    assert rc == 0
    assert started[0].snapshot()["state"] == "interrupted"
    with ProgressDB(db_path=db) as pdb:
        assert len(pdb.query_images()) == 1  # in-flight image was committed


@pytest.mark.parametrize(
    "argv",
    [
        ["watch", "--input-dir", "x", "--dry-run"],
        ["watch", "--input-dir", "x", "--no-cache"],
        ["watch", "--input-dir", "x", "--interval", "0"],
        ["watch", "--input-dir", "x", "--max-cycles", "-1"],
        ["watch", "--install-service"],
        ["watch"],
    ],
)
def test_watch_arg_validation(argv, tmp_path):
    with pytest.raises(SystemExit):
        main(argv)


def test_watch_accepts_run_flags():
    args = build_parser().parse_args(
        [
            "watch",
            "--input-dir",
            "x",
            "--backend",
            "openai",
            "--write-exif",
            "--dedup",
            "--interval",
            "7",
        ]
    )
    assert args.backend == "openai" and args.write_exif and args.dedup and args.interval == 7.0
    assert args.max_cycles == 0 and not args.install_service


def test_watch_install_uninstall_dispatch(tmp_path):
    with patch("pyimgtag.service_units.install_service", return_value=0) as inst:
        assert main(["watch", "--input-dir", str(tmp_path), "--install-service", "--force"]) == 0
    inst.assert_called_once_with(
        ["watch", "--input-dir", str(tmp_path), "--install-service", "--force"], force=True
    )
    with patch("pyimgtag.service_units.uninstall_service", return_value=0) as un:
        assert main(["watch", "--uninstall-service"]) == 0
    un.assert_called_once_with()


def test_install_service_bakes_in_a_database_chosen_by_pyimgtag_db(tmp_path, monkeypatch):
    """The service does not inherit the shell's PYIMGTAG_DB, so --db goes in the unit."""
    db = str(tmp_path / "lib2.db")
    monkeypatch.setenv("PYIMGTAG_DB", db)
    with patch("pyimgtag.service_units.install_service", return_value=0) as inst:
        assert main(["watch", "--input-dir", str(tmp_path), "--install-service"]) == 0
    assert inst.call_args.args[0] == [
        "watch",
        "--input-dir",
        str(tmp_path),
        "--install-service",
        "--db",
        db,
    ]
    other = str(tmp_path / "flag.db")
    with patch("pyimgtag.service_units.install_service", return_value=0) as inst:
        argv = ["watch", "--input-dir", str(tmp_path), "--install-service", f"--db={other}"]
        assert main(argv) == 0
    assert inst.call_args.args[0] == argv


def test_install_service_writes_absolute_paths(tmp_path, monkeypatch):
    """launchd starts the service in /, where a relative folder does not exist."""
    monkeypatch.chdir(tmp_path)
    here = Path.cwd()
    argv = ["watch", "--input", "photos", "--db=p.db", "--tag-language", "photos"]
    argv += ["--output-json", "~/out.json", "--cache-dir=~/cache", "--install-service"]
    home = Path("~").expanduser()
    with patch("pyimgtag.service_units.install_service", return_value=0) as inst:
        assert main(argv) == 0
    assert inst.call_args.args[0] == [
        *("watch", "--input", str(here / "photos"), f"--db={here / 'p.db'}"),
        # The program itself does not expand a "~" in every one of them.
        *("--tag-language", "photos", "--output-json", str(home / "out.json")),
        *(f"--cache-dir={home / 'cache'}", "--install-service"),
    ]


def test_watch_invalid_vocabulary_is_startup_error(tmp_path, capsys):
    bad = tmp_path / "bad.json"
    bad.write_text("{", encoding="utf-8")
    rc = _run_watch(
        ["--input-dir", str(tmp_path), "--db", str(tmp_path / "p.db"), "--vocabulary", str(bad)],
        None,
    )
    assert rc == 1 and "bad.json" in capsys.readouterr().err
    assert not lock_path_for_db(tmp_path / "p.db").exists()


def test_dashboard_labels_watch_as_watching():
    from pyimgtag.webapp.dashboard_server import _render_html

    html = _render_html()
    assert "'watching'" in html and "d.command === 'watch'" in html


# --- signals (child process) -------------------------------------------------------------

_CHILD = textwrap.dedent(
    """
    import sys, time
    from pathlib import Path
    from unittest.mock import MagicMock, patch
    from pyimgtag.main import main
    from pyimgtag.models import TagResult

    photos, db = sys.argv[1], sys.argv[2]

    def tag_image(path, context=None):
        print("INFLIGHT", flush=True)
        time.sleep(1.5)          # SIGTERM arrives while this image is in flight
        return TagResult(tags=["t"], summary="s")

    with patch("pyimgtag.commands.run.check_ollama", return_value=(True, "")), \\
         patch("pyimgtag.commands.run.OllamaClient") as cls:
        client = MagicMock()
        client.tag_image.side_effect = tag_image
        client.prompt_builder = None
        cls.return_value = client
        argv = ["watch", "--input-dir", photos, "--db", db, "--interval", "0.05", "--no-web"]
        sys.exit(main(argv))
    """
)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signal semantics")
def test_watch_sigterm_finishes_inflight_and_releases_lock(tmp_path):
    photos = tmp_path / "photos"
    photos.mkdir()
    (photos / "a.jpg").write_bytes(b"a")
    db = tmp_path / "p.db"
    env = dict(os.environ, PYIMGTAG_NO_UPDATE_CHECK="1", PYIMGTAG_NO_WEB="1")
    proc = subprocess.Popen(  # nosec B603
        [sys.executable, "-c", _CHILD, str(photos), str(db)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    assert proc.stdout is not None
    line = proc.stdout.readline()
    assert line.strip() == "INFLIGHT"
    import signal

    proc.send_signal(signal.SIGTERM)
    _out, err = proc.communicate(timeout=30)
    assert proc.returncode == 0, err
    assert "finishing the in-flight image" in err
    assert "[watch] stopped" in err
    with ProgressDB(db_path=db) as pdb:
        assert [Path(r["file_path"]).name for r in pdb.query_images()] == ["a.jpg"]
    assert not lock_path_for_db(db).exists()


def test_each_cycle_closes_its_own_client_geocoder_and_db_once(tmp_path, monkeypatch):
    """The cycle that opens them closes them; the tagging pass does not (#403)."""
    from pyimgtag.commands import run as run_mod
    from pyimgtag.commands import watch as watch_mod

    photos = tmp_path / "photos"
    photos.mkdir()
    (photos / "a.jpg").write_bytes(b"a")
    db = tmp_path / "p.db"
    opened: dict[str, list] = {"geocoder": [], "db": []}

    real_geo = watch_mod.ReverseGeocoder
    real_db = watch_mod.ProgressDB

    def geo(*a, **k):
        g = real_geo(*a, **k)
        g.close = MagicMock(wraps=g.close)
        opened["geocoder"].append(g)
        return g

    def progress(*a, **k):
        d = real_db(*a, **k)
        d.close = MagicMock(wraps=d.close)
        opened["db"].append(d)
        return d

    monkeypatch.setattr(watch_mod, "ReverseGeocoder", geo)
    monkeypatch.setattr(watch_mod, "ProgressDB", progress)
    tag_passes = MagicMock(wraps=run_mod._tag)
    monkeypatch.setattr(run_mod, "_tag", tag_passes)

    clients: list = []

    def tag_image(path, context=None):
        return TagResult(tags=["t"], summary="s")

    with (
        patch("pyimgtag.commands.run.check_ollama", return_value=(True, "")),
        patch("pyimgtag.commands.run.OllamaClient") as cls,
    ):

        def new_client(*a, **k):
            c = MagicMock()
            c.tag_image.side_effect = tag_image
            c.prompt_builder = None
            clients.append(c)
            return c

        cls.side_effect = new_client
        rc = main(
            [
                "watch",
                "--input-dir",
                str(photos),
                "--db",
                str(db),
                "--interval",
                "0.01",
                "--max-cycles",
                "4",
            ]
        )

    assert rc == 0
    passes = tag_passes.call_count
    assert passes >= 1
    assert len(clients) == passes
    assert all(c.close.call_count == 1 for c in clients)
    # Geocoders and DBs opened by tagging cycles (the candidate scan opens
    # its own DB with a ``with`` block, which closes it too).
    assert len(opened["geocoder"]) == passes
    assert all(g.close.call_count == 1 for g in opened["geocoder"])
    assert all(d.close.call_count == 1 for d in opened["db"])


def test_only_one_of_many_gets_a_stale_lock_where_files_cannot_be_locked(tmp_path):
    """The check of the old PID and the write of the new one are one step."""
    path = tmp_path / "x.lock"
    ended = subprocess.Popen([sys.executable, "-c", "pass"])  # nosec B603
    ended.wait(60)
    path.write_text(str(ended.pid))
    script = textwrap.dedent(
        """
        import os, sys, time
        from pathlib import Path
        from pyimgtag.commands import watch

        alive = watch._pid_alive
        watch._lock_file = lambda _fd: None
        stale = int(sys.argv[2])
        # Slow, so that all of them have read the old PID before one writes.
        watch._pid_alive = lambda pid: time.sleep(0.5) or (pid != stale and alive(pid))
        print("ready", flush=True)
        sys.stdin.readline()
        try:
            watch.WatchLock(Path(sys.argv[1])).acquire()
        except watch.WatchLockHeld:
            print("held")
        else:
            print("got it", flush=True)
            sys.stdin.readline()
        """
    )
    started = [
        subprocess.Popen(  # nosec B603
            [sys.executable, "-c", script, str(path), str(ended.pid)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        for _ in range(3)
    ]
    try:
        with contextlib.ExitStack() as limits:
            for process in started:
                limits.enter_context(time_limit(process))
            for process in started:
                ready = process.stdout.readline()
                assert ready == "ready\n"
            for process in started:
                process.stdin.write("\n")
                process.stdin.flush()
            answers = [process.stdout.readline().strip() for process in started]
    finally:
        for process in started:
            process.communicate("\n", timeout=60)
    assert sorted(answers) == ["got it", "held", "held"]


def test_a_left_over_claim_is_named(tmp_path, monkeypatch):
    monkeypatch.setattr("pyimgtag.commands.watch._lock_file", lambda _fd: None)
    monkeypatch.setattr("pyimgtag.commands.watch._CLAIM_WAIT", 0.1)
    claim = tmp_path / "x.lock.claim"
    claim.touch()
    with pytest.raises(OSError, match="x.lock.claim"):
        WatchLock(tmp_path / "x.lock").acquire()
    claim.unlink()
    with WatchLock(tmp_path / "x.lock"):
        assert not claim.exists()


def test_windows_does_not_need_matching_file_ids(tmp_path, monkeypatch):
    """There, fstat() and stat() can give different ids for one file."""
    monkeypatch.setattr("pyimgtag.commands.watch._lock_file", lambda _fd: True)
    monkeypatch.setattr("pyimgtag.commands.watch.os.path.samestat", lambda *_: False)
    monkeypatch.setattr("pyimgtag.commands.watch.sys", SimpleNamespace(platform="win32"))
    with WatchLock(tmp_path / "x.lock"):
        assert (tmp_path / "x.lock").read_text() == str(os.getpid())
