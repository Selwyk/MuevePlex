"""Varios servidores Plex como origen y carpetas sin Plex (DEST_FOLDERS) como destino."""
import pytest

from app import config, db, planner
from app import plex as plexmod
from conftest import write


def test_servers_from_env(monkeypatch):
    monkeypatch.setenv("PLEX_URL", "http://a:32400")
    monkeypatch.setenv("PLEX_TOKEN", "t1")
    monkeypatch.setenv("PLEX_URL_2", "http://b:32400/")
    monkeypatch.setenv("PLEX_TOKEN_2", "t2")
    monkeypatch.setenv("PLEX_NAME_2", "NAS")
    monkeypatch.setenv("PATH_MAP_2", "/media:/data/nas")
    monkeypatch.delenv("PLEX_URL_3", raising=False)
    srvs = config._parse_servers()
    assert [(s.id, s.url, s.token) for s in srvs] == [("1", "http://a:32400", "t1"), ("2", "http://b:32400", "t2")]
    assert srvs[1].name == "NAS"
    assert srvs[1].to_local("/media/pelis/x.mkv") == "/data/nas/pelis/x.mkv"
    assert srvs[1].to_plex("/data/nas/pelis") == "/media/pelis"
    assert srvs[0].to_local("/media/x") == "/media/x"


def test_dest_folders_parsing():
    assert config._parse_dest_folders("Pelis NAS=/data/nas/pelis/, /data/otra ;mal=relativa") == [
        ("Pelis NAS", "/data/nas/pelis"), ("/data/otra", "/data/otra")]
    assert config._parse_dest_folders("") == []


def test_section_ids(monkeypatch):
    srv1 = plexmod.servers["1"]
    assert plexmod.split("5") == (srv1, "5")  # trabajos antiguos sin servidor
    assert plexmod.split("1:5") == (srv1, "5")
    assert plexmod.norm("5") == "1:5"
    with pytest.raises(KeyError):
        plexmod.split("7:5")
    monkeypatch.setattr(config.settings, "dest_folders", [("NAS", "/data/nas")])
    assert plexmod.is_folder("dir:1") and not plexmod.is_folder("1:5")
    f = plexmod.section("dir:1")
    assert f["folder"] and f["locations"] == ["/data/nas"]
    assert plexmod.server("dir:1").to_local("/x") == "/x"
    assert plexmod.section("dir:2") is None


def test_plan_into_plain_folder(lib, tmp_path, monkeypatch):
    src, _ = lib
    other = tmp_path / "otro-plex"
    other.mkdir()
    f = write(src / "Peli (2000)" / "Peli.mkv")
    write(other / "Peli (2000)" / "Peli.mkv")  # ya existe con el mismo nombre
    monkeypatch.setattr(config.settings, "dest_folders", [("Otro", str(other))])

    class FakeServer:
        to_local = staticmethod(lambda p: p)
        metadata = staticmethod(lambda k: {"title": "Peli", "Media": [{"Part": [{"file": str(f)}]}]})

    real_section, real_server = plexmod.section, plexmod.server
    src_sec = {"key": "1:1", "title": "A", "label": "A", "type": "movie", "locations": [str(src)]}
    monkeypatch.setattr(plexmod, "section", lambda k: src_sec if k == "1:1" else real_section(k))
    monkeypatch.setattr(plexmod, "server", lambda k: FakeServer() if k == "1:1" else real_server(k))

    def no_dest_catalog(k, force=False):
        assert k == "1:1", "no se pide catálogo a una carpeta sin Plex"
        return {"items": []}
    monkeypatch.setattr(plexmod, "catalog", no_dest_catalog)

    jid = planner.build_plan("1:1", "dir:1", 0, [{"kind": "movie", "key": "10"}])
    job = db.row(db.conn().execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone())
    assert job["status"] == "needs_decision"  # conflicto "ya existe", no de contenido
    assert job["dst_root"] == str(other) and job["dst_title"] == "Carpeta · Otro"
    kinds = [r["kind"] for r in db.conn().execute("SELECT kind FROM conflicts WHERE job_id=?", (jid,))]
    assert kinds == ["exists"]

    with pytest.raises(planner.PlanError):
        planner.build_plan("dir:1", "1:1", 0, [{"kind": "movie", "key": "10"}])
