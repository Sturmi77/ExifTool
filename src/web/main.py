from contextlib import asynccontextmanager
from collections import Counter
from datetime import timedelta
from pathlib import Path
from typing import Iterable, List, Literal, Optional

from fastapi import Body, FastAPI, Request, Query
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from src.core.change_log import ChangeLog
from src.core.exiftool import ExifToolWrapper
from src.core.gap_index import GapIndex, GapQuery, default_db_path, folder_ancestors
from src.core.gap_scanner import GapScanner
from src.core.face_refresh import FaceRefresher
from src.core.immich import Immich, ImmichError, LibraryRefresher
from src.core.nightly import DailyTask, parse_time
from src.core.orientation import Detector, OrientationCheck, OrientationStore, model_path
from src.core.paths import PathBlocked, is_blocked, resolve_file, resolve_folder, visible_subdirs
from src.core.photo_editor import ROTATABLE, Change, PhotoEditor
from src.core.photo_import import PhotoImport
from src.core.places import Places
from src.core.utils import IMAGE_EXTS, parse_exif_date
from src.core.writable import is_writable_dir
from src.web.auth import Login, install_login
from src.web.gaps import create_gaps_router

import io
import logging
import os
import tempfile
import threading

from PIL import Image, ImageOps

logger = logging.getLogger(__name__)

BASE_PHOTOS_DIR = Path(os.environ.get("PHOTOS_DIR", "/photos")).resolve()

# Anzeigenamen fuer dir1/dir2/dir3: PHOTOS_LABEL_n, sonst letztes Pfadsegment
DIR_LABELS: dict[str, str] = {}
for _i in range(1, 4):
    _label = os.environ.get(f"PHOTOS_LABEL_{_i}", "").strip()
    _val = os.environ.get(f"PHOTOS_DIR_{_i}", "").strip()
    if _label or _val:
        DIR_LABELS[f"dir{_i}"] = _label or Path(_val).name

def _photo_root_labels() -> dict[str, str]:
    """Sichtbare Wurzelordner mit Anzeigenamen (doppelte Mounts nur einmal)."""
    return {
        child.name: DIR_LABELS.get(child.name, child.name)
        for child in visible_subdirs(BASE_PHOTOS_DIR, BASE_PHOTOS_DIR)
    }


exiftool = ExifToolWrapper()
gap_index = GapIndex(default_db_path())
# Eigener ExifTool-Prozess, damit ein Scan den Editor nicht aufhaelt.
scan_exiftool = ExifToolWrapper()
gap_scanner = GapScanner(gap_index, scan_exiftool, BASE_PHOTOS_DIR)
change_log = ChangeLog(default_db_path("changes.sqlite"))
editor = PhotoEditor(exiftool, change_log)
places = Places(default_db_path("places.json"))
login = Login.from_env()

# Alles rund um Immich ist optional und ohne Konfiguration None.
immich = Immich.from_env()
library = LibraryRefresher(immich) if immich and immich.path_map else None
faces = FaceRefresher(default_db_path("faces.sqlite"), immich) if library else None
photo_import = PhotoImport.from_env(
    default_db_path("import.sqlite"), immich, scan_exiftool, BASE_PHOTOS_DIR
)

# Ohne Modell (z. B. lokale Entwicklung) fehlt der Bereich Drehung.
_model = model_path()
orientation = OrientationCheck(
    OrientationStore(default_db_path("orientation.sqlite")),
    lambda: Detector(_model),
    BASE_PHOTOS_DIR,
    lambda folder: is_writable_dir(folder),
) if _model else None


def _daily() -> None:
    if orientation:
        orientation.start_again()
    gap_scanner.start()


_scan_time = parse_time(os.environ.get("SCAN_TIME", ""))
daily_scan = DailyTask(_scan_time, _daily) if _scan_time else None


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    if daily_scan:
        daily_scan.start()
    if orientation:
        orientation.find_copies()
    if faces:
        faces.start()
    if not login.enabled:
        logger.warning("AUTH_PASSWORD_HASH fehlt: Zugriff ohne Anmeldung möglich")
    yield
    if daily_scan:
        daily_scan.stop()
    gap_scanner.cancel()
    if photo_import:
        photo_import.close()
    if orientation:
        orientation.close()
    if faces:
        faces.close()
    if immich:
        immich.close()
    gap_index.close()
    change_log.close()
    exiftool.close()
    scan_exiftool.close()


app = FastAPI(title="ExifTool GUI (Web)", lifespan=_lifespan)
app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates(directory="templates")


def _nav_items() -> list[tuple[str, str, str]]:
    return [
        ("/", "editor", "Editor"),
        *([("/import", "import", "Import")] if photo_import else []),
        ("/gaps", "gaps", "Lückenfinder"),
        *([("/rotation", "rotation", "Drehung")] if orientation else []),
        ("/history", "history", "Verlauf"),
    ]


def _asset(name: str) -> str:
    """Adresse mit Stand der Datei, damit nach einem Update nichts Altes im Cache gilt."""
    return f"/static/{name}?v={int(Path('static', name).stat().st_mtime)}"


templates.env.globals.update(
    asset=_asset,
    nav_items=_nav_items,
    login_enabled=lambda: login.enabled,
    scan_time=lambda: _scan_time.strftime("%H:%M") if _scan_time else "",
)
install_login(app, templates, lambda: login)
app.include_router(create_gaps_router(lambda: gap_scanner, templates, _photo_root_labels, lambda subdir: _folder_tree(subdir)))


@app.get("/health", include_in_schema=False)
def health() -> dict:
  job = gap_index.latest_job() or {}
  return {
    "status": "ok",
    "exiftool": exiftool.is_available(),
    "scan": job.get("status"),
    "scan_running": gap_scanner.is_running(),
  }


def _refresh_index(paths: list[Path]) -> None:
  """Lueckenfinder nachziehen; die Aenderung selbst ist da schon geschrieben."""
  if photo_import:
    photo_import.store.forget([_rel(path) for path in paths])
  try:
    gap_scanner.refresh(BASE_PHOTOS_DIR, paths, exiftool)
  except Exception:
    logger.exception("Index konnte nicht aktualisiert werden")


def _after_write(paths: list[Path], rotated: bool = False) -> None:
  _refresh_index(paths)
  # Gedrehte Fotos brauchen in Immich auch eine neue Vorschau und neue Gesichter.
  receiver = faces if rotated else library
  if receiver:
    receiver.submit([_rel(path) for path in paths])


def _checked(paths: Iterable[Path]) -> list[Path]:
  """Fotos, die seit der Drehungspruefung unveraendert sind; vor dem Schreiben fragen."""
  return [
    path for path in paths
    if orientation and path.is_file() and orientation.store.matches(_rel(path), path.stat())
  ]


def _still_valid(checked: list[Path]) -> None:
  """Unser Schreiben laesst das Bild gleich: Das Ergebnis der Pruefung gilt weiter."""
  if orientation:
    orientation.store.touch({_rel(path): path.stat() for path in checked if path.exists()})


def _rel(path: Path) -> str:
  try:
    return path.relative_to(BASE_PHOTOS_DIR).as_posix()
  except ValueError:
    return ""


def _list_images(folder: Path) -> list:
  files = []
  if not folder.is_dir():
    return files
  for entry in sorted(folder.iterdir()):
    if entry.is_file() and entry.suffix.lower() in IMAGE_EXTS:
      files.append(entry)
  return files


def _folder_tree(subdir: str) -> list[dict]:
  """Ordner fuer die Seitenleiste, aufgeklappt bis zum aktuellen."""
  nodes = []
  if is_blocked(BASE_PHOTOS_DIR, BASE_PHOTOS_DIR):
    return nodes

  def add(folder: Path, parent: str, depth: int) -> None:
    for child in visible_subdirs(folder, BASE_PHOTOS_DIR):
      path = f"{parent}/{child.name}" if parent else child.name
      label = child.name if parent else DIR_LABELS.get(child.name, child.name)
      nodes.append({"path": path, "label": label, "depth": depth})
      if f"{subdir}/".startswith(f"{path}/"):
        add(child, path, depth + 1)

  add(BASE_PHOTOS_DIR, "", 0)
  return nodes


def _breadcrumb(subdir: str) -> list:
  crumbs = [{"label": "Alle Ordner", "path": ""}]
  parts = [p for p in subdir.split("/") if p]
  labels = _photo_root_labels() if parts else {}
  accumulated = ""
  for part in parts:
    accumulated = f"{accumulated}/{part}" if accumulated else part
    # Echten Anzeigenamen verwenden falls vorhanden (z.B. dir1 -> photo)
    label = labels.get(part, part) if accumulated == part else part
    crumbs.append({"label": label, "path": accumulated})
  return crumbs


def _folder_label(subdir: str) -> str:
  return " / ".join(c["label"] for c in _breadcrumb(subdir)[1:]) or "Hauptordner"


@app.get("/", response_class=HTMLResponse)
def index(
  request: Request,
  subdir: str = "",
  selected: Optional[str] = None,
  checked: List[str] = Query(default=[]),
  gap: Literal["", "date", "gps"] = "",
):
  base = BASE_PHOTOS_DIR
  msg = ""
  try:
    folder = resolve_folder(base, subdir)
  except ValueError as exc:
    folder = base
    subdir = ""
    msg = str(exc)

  # Auch das Foto-Verzeichnis selbst kann gesperrt sein.
  blocked = is_blocked(folder, base)
  subdirs = [] if blocked else [
    (path.name, path.name if subdir else DIR_LABELS.get(path.name, path.name))
    for path in visible_subdirs(folder, base)
  ]
  files = [] if blocked else _list_images(folder)
  breadcrumb = _breadcrumb(subdir)
  if gap and photo_import:
    names = photo_import.store.gap_names(_rel(folder), gap)
    checked = [path.name for path in files if path.name in names]
    selected = selected or next(iter(checked), None)

  preview_file = None
  if selected and not blocked:
    preview_file = resolve_file(folder, selected)
  if preview_file is None and files:
    preview_file = files[0]

  rel_files = [f.name for f in files]
  folder_writable = not blocked and is_writable_dir(folder)
  checked_names = []
  if folder_writable:
    wanted = set(checked)
    if selected and not gap:
      wanted.add(selected)
    checked_names = [name for name in rel_files if name in wanted]

  start = {}
  if not subdir and not files:
    start = {
      "gaps": gap_index.gap_counts(GapQuery(writable="rw")),
      "turns": orientation.store.open_count() if orientation else None,
      "imports": photo_import.store.open_count() if photo_import else None,
      "batches": change_log.list_batches(5)[0],
      "folder_label": _folder_label,
    }

  return templates.TemplateResponse(
    request=request,
    name="home.html" if start else "index.html",
    context={
      **start,
      "subdir": subdir,
      "subdirs": subdirs,
      "tree": _folder_tree(subdir),
      "breadcrumb": breadcrumb,
      "files": rel_files,
      "selected": preview_file.name if preview_file else "",
      "message": msg,
      "folder_writable": folder_writable,
      "checked_names": set(checked_names),
      "gap": gap,
      "immich": library is not None,
    },
  )


def _path_error(exc: ValueError) -> JSONResponse:
  status = 403 if isinstance(exc, PathBlocked) else 400
  return JSONResponse({"error": str(exc)}, status_code=status)


@app.get("/api/folders")
def folder_gaps(subdir: str = ""):
  """Offene Luecken je Ordner der Seitenleiste, Stand letzter Scan; null = nie gescannt."""
  try:
    resolve_folder(BASE_PHOTOS_DIR, subdir)
  except ValueError as exc:
    return _path_error(exc)
  paths = [node["path"] for node in _folder_tree(subdir)]
  known = gap_index.open_gaps(paths)
  return {"folders": {path: known.get(path) for path in paths}}


@app.get("/api/folders/next")
def next_folder(subdir: str = "", gap: Literal["", "date", "gps"] = ""):
  """Naechster Ordner mit offenen Luecken in der Reihenfolge des Baums, am Ende von vorn."""
  folders = [path for path in gap_index.folders_with_gaps(gap) if path != subdir]
  here = subdir.split("/")
  for path in sorted(folders, key=lambda p: (p.split("/") < here, p.split("/"))):
    try:
      if resolve_folder(BASE_PHOTOS_DIR, path).is_dir():
        return {"folder": path}
    except ValueError:
      continue  # seit dem Scan gesperrt
  return {"folder": None}


@app.get("/api/jobs")
def running_jobs():
  """Laufende Vorgaenge fuer die Navigation, Schluessel wie dort."""
  jobs = {"gaps": gap_scanner, "rotation": orientation, "import": photo_import}
  result = {}
  for key, job in jobs.items():
    if job and job.is_running():
      status = job.status()
      result[key] = {name: status.get(name) for name in ("done", "total", "eta_seconds")}
  return result


@app.get("/browse", response_class=JSONResponse)
def browse(subdir: str = ""):
  base = BASE_PHOTOS_DIR
  try:
    folder = resolve_folder(base, subdir)
  except ValueError as exc:
    return _path_error(exc)
  return {
    "subdir": _rel(folder),
    "subdirs": [path.name for path in visible_subdirs(folder, base)],
    "files": [f.name for f in _list_images(folder)],
  }


@app.get("/api/meta")
def photo_meta(file: str, subdir: str = ""):
  """Metadaten eines Fotos fuer die Vorschau."""
  try:
    path = resolve_file(resolve_folder(BASE_PHOTOS_DIR, subdir), file)
  except ValueError as exc:
    return _path_error(exc)
  if path is None:
    return JSONResponse({"error": "Datei nicht gefunden."}, status_code=404)
  try:
    meta = exiftool.read_metadata_extended(str(path))
  except Exception as exc:
    return JSONResponse({"error": str(exc)}, status_code=500)
  meta.pop("SourceFile", None)
  return {"meta": meta, "can_rotate": path.suffix.lower() in ROTATABLE}


THUMB_SIZES = (240, 800, 2400)


@app.get("/thumb")
def thumb(request: Request, subdir: str, file: str, size: int = 800):
  """Verkleinertes JPEG; der Browser fragt nach, ob es noch aktuell ist."""
  base = BASE_PHOTOS_DIR
  try:
    path = resolve_file(resolve_folder(base, subdir), file)
  except ValueError as exc:
    return _path_error(exc)
  if path is None:
    return JSONResponse({"error": "not found"}, status_code=404)
  if size not in THUMB_SIZES:
    return JSONResponse({"error": "invalid size"}, status_code=400)

  # ctime, weil mtime beim Schreiben von Metadaten absichtlich gleich bleibt.
  stat = path.stat()
  headers = {
    "ETag": f'"{stat.st_ctime_ns:x}-{stat.st_mtime_ns:x}-{stat.st_size:x}-{size}"',
    "Cache-Control": "private, no-cache",
  }
  if request.headers.get("if-none-match") == headers["ETag"]:
    return Response(status_code=304, headers=headers)

  try:
    with Image.open(path) as source:
      source.draft("RGB", (size, size))
      img = ImageOps.exif_transpose(source)
      img.thumbnail((size, size))
      buf = io.BytesIO()
      img.convert("RGB").save(buf, format="JPEG", quality=85)
  except Exception as exc:
    return JSONResponse({"error": f"thumb error: {exc}"}, status_code=500)

  return Response(buf.getvalue(), media_type="image/jpeg", headers=headers)


@app.post("/rotate", response_class=JSONResponse)
def rotate(
  subdir: str = Body(""),
  file: str = Body(""),
  direction: Literal["cw", "ccw"] = Body("cw"),
):
  base = BASE_PHOTOS_DIR
  try:
    folder = resolve_folder(base, subdir)
    path = resolve_file(folder, file)
  except ValueError as exc:
    return _path_error(exc)
  if path is None:
    return JSONResponse({"error": "not found"}, status_code=404)

  if not is_writable_dir(folder):
    return JSONResponse(
      {"error": "Ordner ist nur lesbar – Datei kann nicht gedreht werden."},
      status_code=403,
    )

  suffix = path.suffix.lower()
  if suffix not in ROTATABLE:
    return JSONResponse(
      {"error": f"Drehen wird für {suffix} nicht unterstützt."},
      status_code=400,
    )

  try:
    result = editor.rotate(base, path, direction)
  except Exception as exc:
    return JSONResponse({"error": f"rotate error: {exc}"}, status_code=500)
  if result.error:
    return JSONResponse({"error": result.error}, status_code=500)

  if orientation:
    orientation.store.forget([_rel(path)])
  _after_write([path], rotated=True)
  in_immich = bool(faces and immich.library_path(_rel(path)))
  return {"ok": True, "batch": result.batch_id, "immich": in_immich}


# Obergrenze je Anfrage: Der Browser schickt grosse Auswahlen in Portionen,
# damit kein Proxy-Timeout zuschlaegt.
MAX_FILES = 200
UNDO_PORTION = 25


class FileSelection(BaseModel):
  subdir: str = ""
  files: List[str] = Field(min_length=1, max_length=MAX_FILES)


class ChangeRequest(FileSelection):
  date_mode: Literal["none", "set", "shift", "filename"] = "none"
  date: str = ""
  shift_seconds: int = Field(default=0, ge=-3_200_000_000, le=3_200_000_000)
  keep_date: bool = False
  lat: Optional[float] = Field(default=None, ge=-90, le=90)
  lon: Optional[float] = Field(default=None, ge=-180, le=180)
  keep_gps: bool = False
  batch: Optional[int] = None

  def to_change(self) -> Change:
    date = None
    if self.date_mode == "set":
      date = parse_exif_date(self.date)
      if date is None:
        raise ValueError("Bitte ein gültiges Datum eingeben.")
    if self.date_mode == "shift" and not self.shift_seconds:
      raise ValueError("Bitte eine Verschiebung eingeben.")
    if (self.lat is None) != (self.lon is None):
      raise ValueError("Bitte Breiten- und Längengrad angeben.")
    gps = None if self.lat is None else (self.lat, self.lon)
    if self.date_mode == "none" and gps is None:
      raise ValueError("Keine Änderungen – bitte Datum oder GPS eingeben.")
    return Change(
      date_mode=self.date_mode,
      date=date,
      shift=timedelta(seconds=self.shift_seconds),
      keep_date=self.keep_date,
      gps=gps,
      keep_gps=self.keep_gps,
    )

  def resolve_files(self) -> list[Path]:
    folder = resolve_folder(BASE_PHOTOS_DIR, self.subdir)
    if not is_writable_dir(folder):
      raise PathBlocked("Ordner ist nur lesbar – Metadaten können nicht geschrieben werden.")
    # dict statt Liste: jede Datei nur einmal
    paths = {name: resolve_file(folder, name) for name in self.files}
    missing = [name for name, path in paths.items() if path is None]
    if missing:
      raise ValueError(f"Datei nicht gefunden: {missing[0]}")
    return list(paths.values())


@app.post("/api/gaps")
def file_gaps(body: FileSelection):
  """Welchen Fotos Datum oder Ort fehlt, auch in nur lesbaren Ordnern."""
  try:
    folder = resolve_folder(BASE_PHOTOS_DIR, body.subdir)
    found = {name: resolve_file(folder, name) for name in body.files}
  except ValueError as exc:
    return _path_error(exc)
  # Geloeschte und nicht lesbare Dateien fehlen in der Antwort.
  paths = {name: path for name, path in found.items() if path}
  try:
    gaps = gap_scanner.gaps(BASE_PHOTOS_DIR, list(paths.values()), exiftool)
  except Exception as exc:
    logger.exception("Luecken konnten nicht gelesen werden")
    return JSONResponse({"error": str(exc)}, status_code=500)
  return {"items": [
    {"name": name, "date": gaps[path][0], "gps": gaps[path][1]}
    for name, path in paths.items() if path in gaps
  ]}


@app.post("/api/preview")
def preview_change(body: ChangeRequest):
  """Alte und neue Werte zeigen, ohne zu schreiben."""
  try:
    change, files = body.to_change(), body.resolve_files()
  except ValueError as exc:
    return _path_error(exc)
  try:
    items = editor.plan(files, change)
  except Exception as exc:
    logger.exception("Vorschau fehlgeschlagen")
    return JSONResponse({"error": str(exc)}, status_code=500)
  return {"items": [
    {
      "name": item.path.name,
      "old_date": item.old_date,
      "new_date": item.new_date,
      "old_gps": item.old_gps,
      "new_gps": item.new_gps,
      "notes": item.notes,
      "changed": item.changed,
    }
    for item in items
  ]}


@app.post("/api/apply")
def apply_change(body: ChangeRequest):
  """Werte schreiben; batch haengt weitere Portionen an dieselbe Aenderung an."""
  try:
    change, files = body.to_change(), body.resolve_files()
    checked = _checked(files)
    result = editor.apply(BASE_PHOTOS_DIR, files, change, body.batch)
  except ValueError as exc:
    return _path_error(exc)
  except Exception as exc:
    logger.exception("Metadaten konnten nicht geschrieben werden")
    return JSONResponse({"error": str(exc)}, status_code=500)
  if result.changed:
    _still_valid(checked)
    _after_write(files)
  return {
    "batch": result.batch_id,
    "changed": result.changed,
    "total": result.total,
    "error": result.error,
  }


@app.post("/api/undo/{batch_id}")
def undo_change(batch_id: int, after: int = 0):
  batch = change_log.get_batch(batch_id) or {"entries": [], "tags": []}
  todo = [e["relpath"] for e in batch["entries"] if not e["undone_at"] and e["id"] > after]
  checked = _checked(BASE_PHOTOS_DIR / rel for rel in todo[:UNDO_PORTION])
  try:
    result = editor.undo(BASE_PHOTOS_DIR, batch_id, after, UNDO_PORTION)
  except LookupError as exc:
    return JSONResponse({"error": str(exc)}, status_code=404)
  if result.restored:
    rotated = "Orientation" in batch["tags"]
    if rotated and orientation:
      orientation.store.reopen(map(_rel, result.restored))
    _still_valid(checked)
    _after_write(result.restored, rotated=rotated)
  return {
    "restored": len(result.restored),
    "skipped": [{"name": name, "reason": reason} for name, reason in result.skipped],
    "next": result.next_entry,
  }


class Place(BaseModel):
  name: str = Field(min_length=1, max_length=80)
  lat: float = Field(ge=-90, le=90)
  lon: float = Field(ge=-180, le=180)


@app.get("/api/places")
def list_places():
  return places.all()


@app.post("/api/places")
def save_place(place: Place):
  places.save(place.name.strip() or place.name, place.lat, place.lon)
  return places.all()


@app.delete("/api/places")
def delete_place(name: str):
  places.delete(name)
  return places.all()


@app.get("/api/immich")
def immich_status():
  """Verbindung und Rechte pruefen."""
  if immich is None:
    return {"configured": False, "error": None}
  try:
    missing = immich.missing_permissions()
    error = f"Dem Immich-API-Key fehlen Rechte: {', '.join(missing)}" if missing else None
  except ImmichError as exc:
    error = str(exc)
  return {"configured": True, "error": error}


@app.get("/api/immich/refresh")
def immich_refresh_status():
  return library.status() if library else {"pending": 0, "updated": 0, "missing": 0, "error": None}


FACES_OFF = JSONResponse({"error": "Immich ist nicht eingerichtet."}, status_code=404)


@app.get("/api/immich/faces")
def faces_status():
  """Gedrehte Fotos, deren Gesichter Immich neu sucht; todo: noch nie gemeldet."""
  if faces is None:
    return FACES_OFF
  return {**faces.status(), "todo": len(faces.unreported(change_log.turned()))}


@app.post("/api/immich/faces")
def report_turned_photos():
  """Frueher gedrehte und bisher nicht gefundene Fotos melden."""
  if faces is None:
    return FACES_OFF
  faces.submit({*faces.unreported(change_log.turned()), *faces.missing()})
  return faces_status()


class ImportRequest(BaseModel):
  upload: bool = False
  include_undated: bool = False
  include_changed: bool = False


IMPORT_OFF = JSONResponse({"error": "Der Import ist nicht eingerichtet."}, status_code=404)


@app.get("/import", response_class=HTMLResponse)
def import_page(request: Request):
  if photo_import is None:
    return IMPORT_OFF
  folders = photo_import.store.folders()
  for folder in folders:
    folder["label"] = _folder_label(folder["subdir"])
  return templates.TemplateResponse(
    request=request,
    name="import.html",
    context={
      "folders": folders,
      "totals": {
        key: sum(folder[key] for folder in folders) for key in ("open", "sent", "no_date", "no_gps")
      },
      "problems": photo_import.store.problems(),
      **photo_import.store.ready(),
    },
  )


@app.get("/api/import")
def import_status():
  return photo_import.status() if photo_import else IMPORT_OFF


@app.post("/api/import")
def start_import(body: ImportRequest):
  if photo_import is None:
    return IMPORT_OFF
  if not photo_import.start(body.upload, body.include_undated, body.include_changed):
    return JSONResponse({"error": "Es läuft bereits ein Import."}, status_code=409)
  return photo_import.status()


@app.post("/api/import/cancel")
def cancel_import():
  if photo_import is None:
    return IMPORT_OFF
  photo_import.cancel()
  return photo_import.status()


ROTATION_OFF = JSONResponse({"error": "Die Drehungsprüfung ist nicht eingerichtet."}, status_code=404)
ROTATION_PAGE_SIZE = 60
# Zwei gleiche Anfragen zugleich dürfen ein Foto nicht doppelt drehen.
_turn_lock = threading.Lock()


class RotationFolder(BaseModel):
  folder: str = ""


class RotationFiles(RotationFolder):
  files: List[str] = Field(min_length=1, max_length=MAX_FILES)


class RotationTurn(RotationFiles):
  batch: Optional[int] = None


class RotationKeep(RotationFiles):
  keep: bool = True


@app.get("/rotation", response_class=HTMLResponse)
def rotation_page(request: Request, folder: str = "", page: int = 1):
  if orientation is None:
    return ROTATION_OFF
  folder = folder.strip("/")
  found = orientation.store.candidates()
  inside = Counter(parent for photo in found for parent in folder_ancestors(photo["relpath"]))
  photos = orientation.store.suggestions(folder)
  pages = max(1, -(-len(photos) // ROTATION_PAGE_SIZE))
  page = min(max(1, page), pages)
  shown = photos[(page - 1) * ROTATION_PAGE_SIZE : page * ROTATION_PAGE_SIZE]
  for photo in shown:
    photo["subdir"], _, photo["name"] = photo["relpath"].rpartition("/")
    photo["folder_label"] = _folder_label(photo["subdir"])
    photo["copy_labels"] = [_copy_label(rel, photo["name"]) for rel in photo["copies"]]
    photo["done_labels"] = [
      ("Kopie schon gedreht: " if copy["state"] == "turned" else "Kopie passt so: ")
      + _copy_label(copy["relpath"], photo["name"])
      for copy in photo["done"]
    ]
  tree = [{**node, "count": inside[node["path"]]} for node in _folder_tree(folder)]
  return templates.TemplateResponse(
    request=request,
    name="rotation.html",
    context={
      "folder": folder,
      "breadcrumb": _breadcrumb(folder),
      "tree": tree,
      "subfolders": [n for n in tree if n["path"].rpartition("/")[0] == folder],
      "photos": shown,
      "total": len(photos),
      "checked": orientation.store.checked(),
      "page": page,
      "pages": pages,
      "job": _rotation_status(),
      "faces": faces is not None,
    },
  )


def _copy_label(rel: str, known: str) -> str:
  """Ordner der Kopie, der Dateiname nur, wenn er anders lautet."""
  subdir, _, name = rel.rpartition("/")
  return _folder_label(subdir) if name == known else f"{_folder_label(subdir)} / {name}"


def _rotation_status() -> dict:
  status = orientation.status()
  return {
    **status,
    "open": orientation.store.open_count(),  # "found" zaehlt auch die schon erledigten
    "folder_label": _folder_label(status["folder"]) if status.get("folder") else "",
  }


@app.get("/api/rotation")
def rotation_status():
  return _rotation_status() if orientation else ROTATION_OFF


@app.post("/api/rotation/check")
def start_rotation_check(body: RotationFolder):
  if orientation is None:
    return ROTATION_OFF
  try:
    if not orientation.start(body.folder):
      return JSONResponse({"error": "Es läuft bereits eine Prüfung."}, status_code=409)
  except ValueError as exc:
    return _path_error(exc)
  return _rotation_status()


@app.post("/api/rotation/cancel")
def cancel_rotation_check():
  if orientation is None:
    return ROTATION_OFF
  orientation.cancel()
  return _rotation_status()


@app.post("/api/rotation/keep")
def keep_rotation(body: RotationKeep):
  """Die Fotos stehen richtig und werden nicht mehr vorgeschlagen."""
  if orientation is None:
    return ROTATION_OFF
  orientation.store.set_state(body.files, "kept" if body.keep else "")
  return {"ok": True}


@app.post("/api/rotation/turn")
def turn_photos(body: RotationTurn):
  """Vorschlaege umsetzen; batch haengt weitere Portionen an dieselbe Aenderung an."""
  if orientation is None:
    return ROTATION_OFF
  with _turn_lock:
    return _turn_suggested(body)


def _turn_suggested(body: RotationTurn):
  turns: dict[Path, int] = {}
  skipped = []
  try:
    resolve_folder(BASE_PHOTOS_DIR, body.folder)
    for rel in dict.fromkeys(body.files):
      photo = orientation.store.get(rel)
      parent, _, name = rel.rpartition("/")
      path = resolve_file(resolve_folder(BASE_PHOTOS_DIR, parent), name)
      if path is None:
        skipped.append({"file": rel, "reason": "nicht mehr vorhanden"})
      elif not photo or not photo["turns"] or photo["state"]:
        skipped.append({"file": rel, "reason": "schon erledigt"})
      elif not _checked([path]):
        skipped.append({"file": rel, "reason": "seit der Prüfung geändert"})
      elif not is_writable_dir(path.parent):
        skipped.append({"file": rel, "reason": "Ordner ist nur lesbar"})
      else:
        turns[path] = photo["turns"]
  except ValueError as exc:
    return _path_error(exc)
  if not turns:
    return {"batch": body.batch, "changed": 0, "skipped": skipped, "error": None}
  try:
    result = editor.turn(BASE_PHOTOS_DIR, turns, body.folder, body.batch)
  except Exception as exc:
    logger.exception("Fotos konnten nicht gedreht werden")
    return JSONResponse({"error": str(exc)}, status_code=500)
  rels = [_rel(path) for path in turns]
  if result.error:
    # Unklar, welche Fotos gedreht sind: Die nächste Prüfung sieht sie neu an.
    orientation.store.forget(rels)
  else:
    orientation.store.set_state(rels, "turned")
    _still_valid(list(turns))
  _after_write(result.files, rotated=True)
  return {
    "batch": result.batch_id,
    "changed": result.changed,
    "skipped": skipped,
    "error": result.error,
  }


@app.get("/api/summary")
def summary():
  """Zaehler fuer ein Dashboard, auch mit API_TOKEN abrufbar."""
  result = gap_index.totals()
  if photo_import:
    result["import_open"] = photo_import.store.open_count()
  return result


HISTORY_PAGE_SIZE = 50
HISTORY_DETAIL_SIZE = 200
FIELD_LABELS = {
  "DateTimeOriginal": "Aufnahmedatum",
  "CreateDate": "Erstelldatum",
  "ModifyDate": "Änderungsdatum",
  "GPSLatitude": "Breite",
  "GPSLongitude": "Länge",
  "Orientation": "Drehung",
}
ROTATIONS = {"1": "keine", "3": "180°", "6": "90° rechts", "8": "90° links"}


def _change_rows(entry: dict) -> list[dict]:
  """Alte und neue Werte je Feld; N/S und O/W stehen bei der Koordinate."""
  sides = {"before": entry["before"], "after": entry["after"] or {}}
  keys = sorted({*sides["before"], *sides["after"]})
  rows = []
  for key in keys:
    if key.endswith("Ref") and key.removesuffix("Ref") in keys:
      continue
    group, _, tag = key.rpartition(":")
    row = {"key": key, "label": FIELD_LABELS.get(tag, tag)}
    if group.startswith("XMP"):
      row["label"] += " (XMP)"
    for side, values in sides.items():
      value = str(values.get(key, "—"))
      if tag == "Orientation":
        value = ROTATIONS.get(value, value)
      row[side] = f"{value} {values.get(key + 'Ref', '')}".strip()
    rows.append(row)
  return rows


@app.get("/history", response_class=HTMLResponse)
def history(request: Request, page: int = 1, batch: Optional[int] = None):
  page = max(1, page)
  batches, total = change_log.list_batches(
    HISTORY_PAGE_SIZE, (page - 1) * HISTORY_PAGE_SIZE
  )
  detail = change_log.get_batch(batch, HISTORY_DETAIL_SIZE) if batch else None
  for entry in detail["entries"] if detail else []:
    entry.update(name=entry["relpath"].rpartition("/")[2], rows=_change_rows(entry))
  return templates.TemplateResponse(
    request=request,
    name="history.html",
    context={
      "batches": batches,
      "detail": detail,
      "folder_label": _folder_label,
      "page": page,
      "pages": max(1, -(-total // HISTORY_PAGE_SIZE)),
      "temporary": change_log.db_path.is_relative_to(tempfile.gettempdir()),
    },
  )


