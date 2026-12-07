import os
import shutil

import pytest

from app import plex as plexmod
from app import planner, db
from conftest import write


@pytest.fixture
def fake_plex(lib, monkeypatch):
    """Plex de mentira: biblioteca 1 = src, 2 = dst; metadata[key] = lista de ficheros."""
    src, dst = lib
    sections = {"1": {"key": "1", "title": "A", "type": "movie", "locations": [str(src)]},
                "2": {"key": "2", "title": "B", "type": "movie", "locations": [str(dst)]}}
    files: dict[str, list[str]] = {}
    class FakeServer:
        to_local = staticmethod(lambda p: p)
        metadata = staticmethod(lambda k: {
            "title": f"Peli {k}", "Media": [{"Part": [{"file": f} for f in files[str(k)]]}]})

    def section(k):
        s = sections.get(str(k))
        return {**s, "label": s["title"]} if s else None

    monkeypatch.setattr(plexmod, "section", section)
    monkeypatch.setattr(plexmod, "server", lambda k: FakeServer())
    monkeypatch.setattr(plexmod, "catalog", lambda k, force=False: {"items": []})
    return sections, files


def plan(keys):
    jid = planner.build_plan("1", "2", 0, [{"kind": "movie", "key": k} for k in keys])
    job = db.row(db.conn().execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone())
    job["ops"] = [dict(r) for r in db.conn().execute("SELECT * FROM ops WHERE job_id=?", (jid,))]
    return job


def test_plan_blocks_when_source_and_target_are_same_file(lib, tmp_path, fake_plex):
    sections, files = fake_plex
    src, _ = lib
    f = write(src / "Peli (2000)" / "Peli.mkv")
    alias = tmp_path / "alias"
    alias.symlink_to(src)
    sections["2"]["locations"] = [str(alias)]
    files["10"] = [str(f)]
    job = plan(["10"])
    assert job["status"] == "blocked"
    assert any("mismo fichero" in e for e in job["errors"])


def test_whole_folder_skips_synology_junk(lib, fake_plex):
    _, files = fake_plex
    src, _ = lib
    f = write(src / "Peli" / "Peli.mkv")
    write(src / "Peli" / "Peli.es.srt")
    write(src / "Peli" / "poster.jpg")
    write(src / "Peli" / "@eaDir" / "Peli.mkv" / "SYNOVIDEO_VIDEO_SCREENSHOT.jpg")
    write(src / "Peli" / ".DS_Store")
    write(src / "Peli" / "Thumbs.db")
    write(src / "Peli" / "Peli.mkv.plexmover-part")
    files["1"] = [str(f)]
    job = plan(["1"])
    assert job["status"] == "ready"
    assert sorted(os.path.basename(o["src"]) for o in job["ops"]) == ["Peli.es.srt", "Peli.mkv", "poster.jpg"]


def test_two_sources_to_same_target_is_blocked(lib, tmp_path, fake_plex):
    sections, files = fake_plex
    src, _ = lib
    src2 = tmp_path / "src2"
    a = write(src / "Peli" / "Peli.mkv")
    b = write(src2 / "Peli" / "Peli.mkv")
    sections["1"]["locations"] = [str(src), str(src2)]
    files["1"], files["2"] = [str(a)], [str(b)]
    job = plan(["1", "2"])
    assert job["status"] == "blocked"
    assert any("mismo destino" in e for e in job["errors"])


def test_broken_symlink_in_destination_is_a_clear_error(lib, fake_plex):
    _, files = fake_plex
    src, dst = lib
    f = write(src / "Peli" / "Peli.mkv")
    (dst / "Peli").mkdir()
    (dst / "Peli" / "Peli.mkv").symlink_to(dst / "no-existe.mkv")
    files["1"] = [str(f)]
    job = plan(["1"])
    assert job["status"] == "blocked"
    assert any("enlace simbólico roto" in e for e in job["errors"])


def test_space_is_checked_again_counting_queued_jobs(lib, fake_plex, monkeypatch):
    _, files = fake_plex
    src, _ = lib
    files["1"] = [str(write(src / "A" / "A.mkv", b"x" * 600))]
    files["2"] = [str(write(src / "B" / "B.mkv", b"x" * 600))]
    monkeypatch.setattr(planner, "same_device", lambda a, b: False)   # obliga a copiar
    monkeypatch.setattr(planner.settings, "free_space_margin_gb", 0)
    Usage = shutil._ntuple_diskusage
    monkeypatch.setattr(planner.shutil, "disk_usage", lambda p: Usage(10_000, 9_000, 1_000))
    first, second = plan(["1"]), plan(["2"])
    assert first["status"] == second["status"] == "ready"   # cada uno cabe por separado
    assert planner.space_errors(first["id"]) == []
    db.conn().execute("UPDATE jobs SET status='queued' WHERE id=?", (first["id"],))
    db.conn().commit()
    errors = planner.space_errors(second["id"])              # juntos no caben
    assert errors and "en cola" in errors[0]
    db.conn().execute("UPDATE jobs SET status='done' WHERE id=?", (first["id"],))
    db.conn().commit()
