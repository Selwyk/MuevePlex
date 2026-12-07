import os
import sys
import tempfile

# La configuración se lee al importar: la base de datos de los tests va a una carpeta temporal
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="plexmover-tests-")
os.environ.setdefault("PLEX_URL", "http://127.0.0.1:9")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

from app import db  # noqa: E402

db.init()


@pytest.fixture
def lib(tmp_path):
    """Dos bibliotecas vacías en el mismo disco."""
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    return src, dst


def write(path, data=b"x" * 1000):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path
