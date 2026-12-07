"""Configuración leída de variables de entorno."""
import os


def _parse_path_map(raw: str) -> list[tuple[str, str]]:
    """PATH_MAP="/ruta/en/plex:/ruta/en/contenedor,/otra:/otra" (como los volúmenes de Docker)."""
    pairs = []
    for chunk in (raw or "").replace(";", ",").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        plex, sep, local = chunk.partition(":")
        if not sep:
            continue
        pairs.append((plex.rstrip("/") or "/", local.rstrip("/") or "/"))
    # Prefijos más largos primero
    pairs.sort(key=lambda p: len(p[0]), reverse=True)
    return pairs


class Server:
    """Un servidor Plex: dirección, token y traducción de rutas Plex <-> contenedor."""

    def __init__(self, sid: str, name: str, url: str, token: str, path_map: str) -> None:
        self.id = sid
        self.name = name
        self.url = url.rstrip("/")
        self.token = token
        self.path_map = _parse_path_map(path_map)

    def to_local(self, plex_path: str) -> str:
        for plex, local in self.path_map:
            if plex_path == plex or plex_path.startswith(plex + "/"):
                return local + plex_path[len(plex):]
        return plex_path

    def to_plex(self, local_path: str) -> str:
        for plex, local in sorted(self.path_map, key=lambda p: len(p[1]), reverse=True):
            if local_path == local or local_path.startswith(local + "/"):
                return plex + local_path[len(local):]
        return local_path


MAX_SERVERS = 9


def _parse_servers() -> list[Server]:
    """Servidor 1: PLEX_URL, PLEX_TOKEN, PATH_MAP, PLEX_NAME.
    Servidores 2 a 9: las mismas variables con sufijo _2, _3... (PLEX_URL_2, PLEX_TOKEN_2, PATH_MAP_2, PLEX_NAME_2).
    Un servidor extra solo cuenta si tiene PLEX_URL_N."""
    env = os.environ
    out = [Server("1", env.get("PLEX_NAME", "").strip(), env.get("PLEX_URL", "http://localhost:32400"),
                  env.get("PLEX_TOKEN", ""), env.get("PATH_MAP", ""))]
    for i in range(2, MAX_SERVERS + 1):
        url = env.get(f"PLEX_URL_{i}", "").strip()
        if url:
            out.append(Server(str(i), env.get(f"PLEX_NAME_{i}", "").strip(), url,
                              env.get(f"PLEX_TOKEN_{i}", ""), env.get(f"PATH_MAP_{i}", "")))
    return out


def _parse_dest_folders(raw: str) -> list[tuple[str, str]]:
    """DEST_FOLDERS="Pelis NAS=/data/nas/peliculas,Series NAS=/data/nas/series": destinos que no son
    bibliotecas de Plex (el Plex que las tenga las verá en su próximo escaneo). Sin nombre, se usa la ruta."""
    out = []
    for chunk in (raw or "").replace(";", ",").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        name, sep, path = chunk.rpartition("=")
        path = path.strip().rstrip("/") or "/"
        if not path.startswith("/"):
            continue
        out.append(((name.strip() if sep else "") or path, path))
    return out


class Settings:
    def __init__(self) -> None:
        self.servers = _parse_servers()
        self.dest_folders = _parse_dest_folders(os.environ.get("DEST_FOLDERS", ""))
        self.tmdb_key = os.environ.get("TMDB_API_KEY", "").strip()
        self.omdb_key = os.environ.get("OMDB_API_KEY", "").strip()
        self.data_dir = os.environ.get("DATA_DIR", "/config")
        self.puid = int(os.environ["PUID"]) if os.environ.get("PUID") else None
        self.pgid = int(os.environ["PGID"]) if os.environ.get("PGID") else None
        self.chunk_mb = int(os.environ.get("COPY_CHUNK_MB", "8"))
        self.free_space_margin_gb = float(os.environ.get("FREE_SPACE_MARGIN_GB", "5"))
        self.ratings_ttl_days = int(os.environ.get("RATINGS_TTL_DAYS", "7"))
        # Contraseña opcional para la web (autenticación básica del navegador)
        self.auth_user = os.environ.get("AUTH_USER", "admin")
        self.auth_password = os.environ.get("AUTH_PASSWORD", "")
        self.jobs_keep_days = int(os.environ.get("JOBS_KEEP_DAYS", "90"))
        self.plex_verify_tls = os.environ.get("PLEX_VERIFY_TLS", "false").lower() == "true"


settings = Settings()
