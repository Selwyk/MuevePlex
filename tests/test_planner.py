from app import plex as plexmod
from app import planner, db
from conftest import write


def test_plan_blocks_when_source_and_target_are_same_file(lib, tmp_path, monkeypatch):
    src, _ = lib
    f = write(src / "Peli (2000)" / "Peli.mkv")
    alias = tmp_path / "alias"
    alias.symlink_to(src)
    sections = {"1": {"key": "1", "title": "A", "type": "movie", "locations": [str(src)]},
                "2": {"key": "2", "title": "B", "type": "movie", "locations": [str(alias)]}}
    monkeypatch.setattr(planner.plex, "section", lambda k: sections.get(str(k)))
    monkeypatch.setattr(planner.plex, "metadata",
                        lambda k: {"title": "Peli", "year": 2000, "Media": [{"Part": [{"file": str(f)}]}]})
    monkeypatch.setattr(plexmod, "catalog", lambda k, force=False: {"items": []})
    jid = planner.build_plan("1", "2", 0, [{"kind": "movie", "key": "10"}])
    job = db.row(db.conn().execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone())
    assert job["status"] == "blocked"
    assert any("mismo fichero" in e for e in job["errors"])
