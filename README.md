# Plex Mover

Web para mover **películas y temporadas de series** de una biblioteca de Plex a otra. El movimiento lo hace el propio servidor del homelab: los ficheros **no pasan por tu PC**, y puedes cerrar el navegador o apagar el ordenador mientras se mueven.

## Qué hace

- Eliges una biblioteca de **origen** y otra de **destino** del mismo tipo.
- Filtras el origen por estado de visto en Plex (vistas, a medias, sin ver), buscas por título y ordenas por notas, año, fecha de añadido o tamaño.
- Cada título muestra sus notas de **IMDb**, **Rotten Tomatoes** y **TMDb**.
- Seleccionas películas o temporadas sueltas (o una serie entera).
- Al pulsar **Comprobar y mover**, se revisan **todos** los ficheros contra el destino antes de mover nada:
  - **El fichero ya existe** → decides en cada caso: *Saltar*, *Mantener ambos* (se renombra como `nombre (1).mkv`, y sus subtítulos como `nombre (1).es.srt`) o *Sobrescribir*.
  - **Ya está en la biblioteca de destino** (misma película o temporada según Plex, aunque los ficheros se llamen distinto) → *No mover* o *Mover igualmente*.
  - **Errores bloqueantes**, como falta de espacio, rutas que el contenedor no ve o ficheros que han desaparecido → no deja empezar.
  - No se mueve nada hasta que todo está decidido.
- En la pestaña **Destino** puedes ver el contenido de la biblioteca según Plex y explorar el disco carpeta a carpeta.
- Los movimientos van a una **cola persistente** y la pestaña Movimientos muestra el progreso, la velocidad y el tiempo restante.

## Cómo mueve los ficheros

| Caso | Qué hace |
|---|---|
| Mismo disco | Renombrado instantáneo (`link` + `unlink`). Nunca pisa un fichero existente. |
| Discos distintos (NAS ↔ disco de la VM) | Copia a `fichero.plexmover-part`, hace `fsync`, comprueba el tamaño, lo renombra al nombre final y **después** borra el original. |
| Aparece algo en destino después de la comprobación | No lo sobrescribe: ese fichero se marca como error y sus subtítulos y carátulas se quedan con él en origen. |
| Se reinicia el contenedor a mitad | Al arrancar borra la copia a medias y retoma el trabajo donde se quedó. |
| Detienes el trabajo | Lo ya movido se queda en destino y el fichero a medias se descarta. |

Si una temporada o película está sola en su carpeta (`Season 02/`, `Película (2020)/`), se mueve la carpeta entera, con subtítulos, nfo y carátulas (sin `@eaDir`, `.DS_Store` ni `Thumbs.db`). Si comparte carpeta con otros vídeos, solo se mueven sus vídeos y los ficheros con el mismo nombre base (`S01E01.es.srt`…). Las carpetas de origen que quedan vacías se borran.

Al terminar, pide a Plex un **reescaneo parcial** solo de las carpetas afectadas, en las dos bibliotecas.

## Instalación (VM Linux con Docker)

1. **Copia esta carpeta** a la VM de los Docker (por ejemplo, a `~/plex-mover`).
2. **Monta las carpetas de medios en las mismas rutas que tu contenedor de Plex.** Mira los `volumes:` de tu Plex y copia las mismas líneas en `docker-compose.yml`. Si las rutas coinciden, no hace falta `PATH_MAP`.
   - Las bibliotecas del Synology ya las tendrás montadas en la VM (NFS o SMB) para que Plex las lea, así que se usa ese mismo montaje.
   - Si alguna ruta no coincide, usa `PATH_MAP=/ruta/en/plex:/ruta/en/este/contenedor,...`.
3. **Usuario:** en `user:` pon el mismo UID:GID con el que Plex accede a los ficheros (`ls -ln` en la carpeta de medios te lo dice). En Synology, los ficheros suelen ser de `1026:100`. Si los dos discos tienen dueños distintos, usa el del NAS y revisa los permisos del disco local.
4. **Configura `.env`** a partir de `.env.example`:
   - `PLEX_TOKEN`: en Plex Web, abre un elemento, ve a *⋯ → Obtener información → Ver XML* y copia el valor `X-Plex-Token` de la URL.
   - `TMDB_API_KEY`: gratis en themoviedb.org → Ajustes → API. Vale tanto la *API Key* como el *token de lectura*.
   - `OMDB_API_KEY`: gratis en omdbapi.com. Es la que da IMDb y Rotten Tomatoes. El plan gratuito permite 1.000 consultas al día; las notas se guardan en caché 7 días y solo se piden las de los títulos que ves en pantalla.
5. Arranca con `docker compose up -d --build` y abre `http://IP-DE-LA-VM:8585`.

> **Contraseña.** La web puede mover y sobrescribir ficheros. Pon `AUTH_PASSWORD` en `.env` para que el navegador pida usuario y contraseña, o ponla detrás de tu proxy inverso con autenticación. Sin contraseña, úsala solo en tu red local.

## Instalación con Dockge (imagen publicada)

Cada push a `main` publica la imagen en GitHub Container Registry, así que no hace falta copiar el código ni compilar en la VM:

```
docker pull ghcr.io/selwyk/mueveplex:latest
```

Etiquetas: `latest` (último `main`), `sha-xxxxxxx` (cada commit) y `1.2.3` / `1.2` si creas un tag `v1.2.3`.

1. En Dockge, pulsa **+ Compose**, llámalo `plex-mover` y pega [`deploy/dockge/compose.yaml`](deploy/dockge/compose.yaml).
2. Ajusta los `volumes:` de medios igual que en tu Plex (ver paso 2 de arriba).
3. En el editor de `.env` de Dockge pega [`deploy/dockge/.env.example`](deploy/dockge/.env.example) y rellénalo (`PLEX_TOKEN`, `AUTH_PASSWORD`, `PUID_GID`…).
4. **Deploy**. Para actualizar, pulsa **Update** en Dockge (hace `pull` de la imagen nueva y recrea el contenedor).

La base de datos se guarda en el volumen `plexmover-config` (se usa un volumen y no una carpeta para evitar problemas de permisos con `user:`).

## Varios servidores Plex y carpetas de destino

El **origen** siempre es una biblioteca de Plex: de ahí salen el estado de visto, las notas, las carátulas y la lista exacta de ficheros. El **destino** puede ser otra biblioteca de Plex o una carpeta cualquiera.

- **Otro servidor Plex.** Añade `PLEX_URL_2` y `PLEX_TOKEN_2` (y `PATH_MAP_2` si ese Plex ve los ficheros con otras rutas). Sus bibliotecas salen agrupadas por servidor en los desplegables. Monta en el contenedor las carpetas de medios de los dos Plex.
- **Carpeta sin Plex.** Con `DEST_FOLDERS=Pelis NAS=/data/nas/peliculas,Series NAS=/data/nas/series` aparecen como destino aunque no tengas el token de ese Plex. Solo se avisa de ficheros con el mismo nombre (no de duplicados por contenido) y no se pide reescaneo: el Plex que tenga esa carpeta la verá en su próximo escaneo.

## Variables

| Variable | Por defecto | Para qué |
|---|---|---|
| `PLEX_URL` | `http://localhost:32400` | Dirección de Plex vista desde el contenedor |
| `PLEX_TOKEN` | — | Token de Plex (obligatorio) |
| `TMDB_API_KEY` / `OMDB_API_KEY` | — | Notas externas (opcionales; sin ellas solo se ven las que tenga Plex) |
| `PATH_MAP` | — | `plex:contenedor,plex2:contenedor2` cuando las rutas no coinciden |
| `PLEX_URL_2`, `PLEX_TOKEN_2`, `PATH_MAP_2`, `PLEX_NAME_2` | — | Otro servidor Plex (hasta `_9`). Sus bibliotecas aparecen como origen y destino |
| `PLEX_NAME` | nombre del servidor | Nombre con el que se muestra el servidor 1 |
| `DEST_FOLDERS` | — | Destinos que no son bibliotecas de Plex: `Nombre=/ruta,Otro=/ruta2` (rutas dentro del contenedor) |
| `FREE_SPACE_MARGIN_GB` | `5` | Espacio que siempre debe quedar libre en destino |
| `COPY_CHUNK_MB` | `8` | Tamaño de bloque al copiar entre discos |
| `PUID` / `PGID` | — | Solo si el contenedor corre como root: dueño de lo que se crea |
| `RATINGS_TTL_DAYS` | `7` | Días que se guardan en caché las notas externas (si una consulta falla, se reintenta en 1 h) |
| `AUTH_USER` / `AUTH_PASSWORD` | `admin` / — | Si pones contraseña, la web la pide (autenticación básica) |
| `JOBS_KEEP_DAYS` | `90` | Días que se guarda el historial de movimientos terminados |

## Cosas a saber de Plex

- El estado de visto es el del usuario dueño del token.
- Si en Plex tienes desactivado *Vaciar la papelera automáticamente tras cada escaneo*, en la biblioteca de origen quedarán entradas «no disponibles» hasta que vacíes la papelera.
- Al cambiar de biblioteca, Plex crea un elemento nuevo. El estado de visto suele conservarse, pero las portadas personalizadas o las colecciones de la biblioteca antigua no.

## Estructura

```
app/
  main.py      API (FastAPI)
  plex.py      cliente de Plex y catálogo (películas / series → temporadas)
  ratings.py   TMDb + OMDb con caché en SQLite
  planner.py   plan de movimiento y detección de conflictos
  worker.py    cola persistente y motor de copia/movimiento
  static/      web (HTML + CSS + JS, sin compilación)
tests/         pruebas del planificador y del motor de movimiento
```

## Tests

```
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest tests
```

Los tests trabajan en carpetas temporales y no necesitan Plex.
