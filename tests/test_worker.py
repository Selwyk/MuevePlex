import json
import os
import shutil
import time
import uuid

import pytest

from app import db, worker
from conftest import write


@pytest.fixture(autouse=True)
def no_plex(monkeypatch, lib):
    src, _ = lib
    class FakeServer:
        id = "1"
        to_local = staticmethod(lambda p: p)
        to_plex = staticmethod(lambda p: p)
        refresh = staticmethod(lambda *a, **k: None)

    monkeypatch.setattr(worker.plexmod, "section", lambda key: {"locations": [str(src)]})
    monkeypatch.setattr(worker.plexmod, "server", lambda key: FakeServer())
    monkeypatch.setattr(worker.plexmod, "split", lambda key: (FakeServer(), key))


def make_job(ops, conflicts=(), status="running"):
    """ops: [(src, dst, same_device, conflict_index | None, op_status)] ; conflicts: [decision]."""
    c = db.conn()
    jid = uuid.uuid4().hex[:12]
    c.execute("INSERT INTO jobs(id, created_at, status, src_section, dst_section, total_bytes, done_bytes) "
              "VALUES (?,?,?,?,?,?,0)", (jid, time.time(), status, "1", "2", 0))
    cids = []
    for dec in conflicts:
        cur = c.execute("INSERT INTO conflicts(job_id, kind, detail_json, decision) VALUES (?,?,?,?)",
                        (jid, "exists", json.dumps({}), dec))
        cids.append(cur.lastrowid)
    for seq, (src, dst, same_dev, ci, st) in enumerate(ops):
        size = os.path.getsize(src) if os.path.exists(src) else 1000
        c.execute("INSERT INTO ops(job_id, seq, src, dst, size, same_device, conflict_id, status) "
                  "VALUES (?,?,?,?,?,?,?,?)",
                  (jid, seq, str(src), str(dst), size, int(same_dev), cids[ci] if ci is not None else None, st))
    c.commit()
    return jid


def run(jid):
    job = dict(db.conn().execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone())
    worker.JobRunner(job).run()
    return {r["src"]: dict(r) for r in db.conn().execute("SELECT * FROM ops WHERE job_id=?", (jid,))}


# ------------------------------------------------------------------ 1. mismo fichero físico

def test_overwrite_of_same_physical_file_is_refused(lib, tmp_path):
    src, _ = lib
    f = write(src / "Peli (2000)" / "Peli.mkv")
    alias = tmp_path / "alias"          # la misma carpeta vista por otra ruta (otro montaje)
    alias.symlink_to(src)
    jid = make_job([(f, alias / "Peli (2000)" / "Peli.mkv", 0, 0, "pending")], conflicts=["overwrite"])
    ops = run(jid)
    assert ops[str(f)]["status"] == "failed"
    assert "mismo fichero" in ops[str(f)]["error"]
    assert f.exists() and f.stat().st_size == 1000


# ------------------------------------------------------------------ 2. fallo al borrar el original

def test_unlink_failure_undoes_hardlink(lib, monkeypatch):
    src, dst = lib
    f = write(src / "Peli" / "Peli.mkv")
    target = dst / "Peli" / "Peli.mkv"
    real_unlink = os.unlink

    def fake_unlink(p, *a, **k):
        if str(p) == str(f):
            raise PermissionError(13, "Permission denied")
        return real_unlink(p, *a, **k)

    monkeypatch.setattr(os, "unlink", fake_unlink)
    ops = run(make_job([(f, target, 1, None, "pending")]))
    assert ops[str(f)]["status"] == "failed"
    assert "borrar el original" in ops[str(f)]["error"]
    assert f.exists() and not target.exists()


def test_remove_failure_after_copy_undoes_copy(lib, monkeypatch):
    src, dst = lib
    f = write(src / "Peli" / "Peli.mkv")
    target = dst / "Peli" / "Peli.mkv"
    real_remove = os.remove

    def fake_remove(p, *a, **k):
        if str(p) == str(f):
            raise PermissionError(13, "Permission denied")
        return real_remove(p, *a, **k)

    monkeypatch.setattr(os, "remove", fake_remove)
    ops = run(make_job([(f, target, 0, None, "pending")]))
    assert ops[str(f)]["status"] == "failed"
    assert "deshecho la copia" in ops[str(f)]["error"]
    assert f.exists() and not target.exists()
    assert not os.path.exists(str(target) + worker.PART_SUFFIX)


# ------------------------------------------------------------------ 3. reanudar tras un reinicio

def _status(jid):
    return db.conn().execute("SELECT status FROM ops WHERE job_id=?", (jid,)).fetchone()[0]


def test_recover_rename_that_finished(lib):
    src, dst = lib
    f = write(src / "A" / "A.mkv")
    target = dst / "A" / "A.mkv"
    jid = make_job([(f, target, 1, None, "running")])
    target.parent.mkdir()
    shutil.move(f, target)              # se movió, pero el reinicio llegó antes de guardar «done»
    worker.recover()
    assert _status(jid) == "done"


def test_recover_cut_between_link_and_unlink(lib):
    src, dst = lib
    f = write(src / "B" / "B.mkv")
    target = dst / "B" / "B.mkv"
    jid = make_job([(f, target, 1, None, "running")])
    target.parent.mkdir()
    os.link(f, target)
    worker.recover()
    assert _status(jid) == "done"
    assert not f.exists() and target.exists()


def test_recover_copy_done_before_deleting_original(lib):
    src, dst = lib
    f = write(src / "C" / "C.mkv")
    target = dst / "C" / "C.mkv"
    jid = make_job([(f, target, 0, None, "running")])
    write(target)
    st = f.stat()
    os.utime(target, (st.st_atime, st.st_mtime))
    worker.recover()
    assert _status(jid) == "done"
    assert not f.exists() and target.exists()


def test_recover_half_copy_goes_back_to_queue(lib):
    src, dst = lib
    f = write(src / "D" / "D.mkv")
    target = dst / "D" / "D.mkv"
    jid = make_job([(f, target, 0, None, "running")])
    write(dst / "D" / ("D.mkv" + worker.PART_SUFFIX), b"x" * 10)
    worker.recover()
    assert _status(jid) == "pending"
    assert f.exists() and not target.exists()
    assert not os.path.exists(str(target) + worker.PART_SUFFIX)


def test_recover_does_not_touch_overwrite_ops(lib):
    src, dst = lib
    f = write(src / "E" / "E.mkv")
    target = write(dst / "E" / "E.mkv")
    st = f.stat()
    os.utime(target, (st.st_atime, st.st_mtime))
    jid = make_job([(f, target, 0, 0, "running")], conflicts=["overwrite"])
    worker.recover()
    assert _status(jid) == "pending"
    assert f.exists()


# ------------------------------------------------------------------ 4. «Mantener ambos»

@pytest.mark.parametrize("same_dev", [1, 0])
def test_keep_both_renames_companions_with_video(lib, same_dev):
    src, dst = lib
    v = write(src / "Peli" / "Peli.mkv")
    s = write(src / "Peli" / "Peli.es.srt", b"sub")
    write(dst / "Peli" / "Peli.mkv", b"old")
    write(dst / "Peli" / "Peli.es.srt", b"oldsub")
    jid = make_job([(v, dst / "Peli" / "Peli.mkv", same_dev, 0, "pending"),
                    (s, dst / "Peli" / "Peli.es.srt", same_dev, 1, "pending")],
                   conflicts=["rename", "rename"])
    ops = run(jid)
    assert ops[str(v)]["final_dst"].endswith("Peli (1).mkv")
    assert ops[str(s)]["final_dst"].endswith("Peli (1).es.srt")
    assert (dst / "Peli" / "Peli (1).es.srt").read_bytes() == b"sub"
    assert (dst / "Peli" / "Peli.es.srt").read_bytes() == b"oldsub"


def test_companion_without_own_conflict_follows_renamed_video(lib):
    src, dst = lib
    v = write(src / "Peli" / "Peli.mkv")
    s = write(src / "Peli" / "Peli.en.srt", b"sub")
    write(dst / "Peli" / "Peli.mkv", b"old")
    jid = make_job([(v, dst / "Peli" / "Peli.mkv", 1, 0, "pending"),
                    (s, dst / "Peli" / "Peli.en.srt", 1, None, "pending")], conflicts=["rename"])
    run(jid)
    assert (dst / "Peli" / "Peli (1).en.srt").exists()
    assert not (dst / "Peli" / "Peli.en.srt").exists()


def test_free_name_skips_stems_used_by_companions(tmp_path):
    write(tmp_path / "Peli.mkv")
    write(tmp_path / "Peli (1).es.srt")
    assert worker._free_name(str(tmp_path / "Peli.mkv")).endswith("Peli (2).mkv")


# ------------------------------------------------------------------ progreso

def test_progress_reaches_total_with_failed_files(lib, monkeypatch):
    src, dst = lib
    ok = write(src / "A" / "A.mkv")
    bad = write(src / "B" / "B.mkv")
    write(dst / "B" / "B.mkv")           # aparece después de la comprobación -> fallo
    jid = make_job([(ok, dst / "A" / "A.mkv", 0, None, "pending"), (bad, dst / "B" / "B.mkv", 0, None, "pending")])
    run(jid)
    done = db.conn().execute("SELECT done_bytes FROM jobs WHERE id=?", (jid,)).fetchone()[0]
    assert done == 2000


def test_cleanup_removes_synology_leftovers(lib):
    src, dst = lib
    v = write(src / "Peli" / "Peli.mkv")
    write(src / "Peli" / "@eaDir" / "x.jpg")
    write(src / "Peli" / ".DS_Store")
    run(make_job([(v, dst / "Peli" / "Peli.mkv", 1, None, "pending")]))
    assert not (src / "Peli").exists()


def test_cleanup_keeps_folder_with_recycle_bin(lib):
    src, dst = lib
    v = write(src / "Peli" / "Peli.mkv")
    write(src / "Peli" / "#recycle" / "algo.mkv")
    run(make_job([(v, dst / "Peli" / "Peli.mkv", 1, None, "pending")]))
    assert (src / "Peli" / "#recycle" / "algo.mkv").exists()
