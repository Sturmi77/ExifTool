from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import List, Literal, Optional

from fastapi import Body, FastAPI, Request, Query
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from src.core.change_log import ChangeLog
from src.core.exiftool import ExifToolWrapper
from src.core.gap_index import GapIndex, default_db_path
from src.core.gap_scanner import GapScanner
from src.core.paths import PathBlocked, resolve_file, resolve_folder, visible_subdirs
from src.core.photo_editor import ROTATABLE, Change, PhotoEditor
from src.core.places import Places
from src.core.utils import IMAGE_EXTS, parse_exif_date
from src.core.writable import is_writable_dir
from src.web.gaps import create_gaps_router

import io
import logging
import os
import tempfile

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


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    yield
    gap_scanner.cancel()
    gap_index.close()
    change_log.close()
    exiftool.close()
    scan_exiftool.close()


app = FastAPI(title="ExifTool GUI (Web)", lifespan=_lifespan)
app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates(directory="templates")
app.include_router(create_gaps_router(lambda: gap_scanner, templates, _photo_root_labels))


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
  try:
    gap_scanner.refresh(BASE_PHOTOS_DIR, paths, exiftool)
  except Exception:
    logger.exception("Index konnte nicht aktualisiert werden")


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


def _breadcrumb(subdir: str) -> list:
  crumbs = [{"label": "Basis", "path": ""}]
  parts = [p for p in subdir.split("/") if p]
  labels = _photo_root_labels() if parts else {}
  accumulated = ""
  for part in parts:
    accumulated = f"{accumulated}/{part}" if accumulated else part
    # Echten Anzeigenamen verwenden falls vorhanden (z.B. dir1 -> photo)
    label = labels.get(part, part) if accumulated == part else part
    crumbs.append({"label": label, "path": accumulated})
  return crumbs


@app.get("/", response_class=HTMLResponse)
def index(
  request: Request,
  subdir: str = "",
  selected: Optional[str] = None,
  checked: List[str] = Query(default=[]),
):
  base = BASE_PHOTOS_DIR
  msg = ""
  try:
    folder = resolve_folder(base, subdir)
  except ValueError as exc:
    folder = base
    subdir = ""
    msg = str(exc)

  subdirs = [path.name for path in visible_subdirs(folder, base)]
  files = _list_images(folder)
  breadcrumb = _breadcrumb(subdir)

  parent_subdir = None
  if subdir:
    parent_subdir = "/".join([p for p in subdir.split("/") if p][:-1])

  preview_file = None
  if selected:
    preview_file = resolve_file(folder, selected)
  if preview_file is None and files:
    preview_file = files[0]

  rel_files = [f.name for f in files]
  folder_writable = is_writable_dir(folder)
  checked_names = []
  if folder_writable:
    wanted = set(checked)
    if selected:
      wanted.add(selected)
    checked_names = [name for name in rel_files if name in wanted]

  return templates.TemplateResponse(
    request=request,
    name="index.html",
    context={
      "base_dir": str(base),
      "subdir": subdir,
      "folder": str(folder),
      "subdirs": subdirs,
      "dir_labels": _photo_root_labels(),
      "breadcrumb": breadcrumb,
      "parent_subdir": parent_subdir,
      "files": rel_files,
      "selected": preview_file.name if preview_file else "",
      "message": msg,
      "folder_writable": folder_writable,
      "checked_names": set(checked_names),
    },
  )


def _path_error(exc: ValueError) -> JSONResponse:
  status = 403 if isinstance(exc, PathBlocked) else 400
  return JSONResponse({"error": str(exc)}, status_code=status)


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

  _refresh_index([path])
  return {"ok": True, "batch": result.batch_id}


# Obergrenze je Anfrage: Der Browser schickt grosse Auswahlen in Portionen,
# damit kein Proxy-Timeout zuschlaegt.
MAX_FILES = 200
UNDO_PORTION = 25


class ChangeRequest(BaseModel):
  subdir: str = ""
  files: List[str] = Field(min_length=1, max_length=MAX_FILES)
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
    result = editor.apply(BASE_PHOTOS_DIR, files, change, body.batch)
  except ValueError as exc:
    return _path_error(exc)
  except Exception as exc:
    logger.exception("Metadaten konnten nicht geschrieben werden")
    return JSONResponse({"error": str(exc)}, status_code=500)
  if result.changed:
    _refresh_index(files)
  return {
    "batch": result.batch_id,
    "changed": result.changed,
    "total": result.total,
    "error": result.error,
  }


@app.post("/api/undo/{batch_id}")
def undo_change(batch_id: int, after: int = 0):
  try:
    result = editor.undo(BASE_PHOTOS_DIR, batch_id, after, UNDO_PORTION)
  except LookupError as exc:
    return JSONResponse({"error": str(exc)}, status_code=404)
  if result.restored:
    _refresh_index(result.restored)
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


HISTORY_PAGE_SIZE = 50


@app.get("/history", response_class=HTMLResponse)
def history(request: Request, page: int = 1, batch: Optional[int] = None):
  page = max(1, page)
  batches, total = change_log.list_batches(
    HISTORY_PAGE_SIZE, (page - 1) * HISTORY_PAGE_SIZE
  )
  return templates.TemplateResponse(
    request=request,
    name="history.html",
    context={
      "batches": batches,
      "detail": change_log.get_batch(batch) if batch else None,
      "page": page,
      "pages": max(1, -(-total // HISTORY_PAGE_SIZE)),
      "temporary": change_log.db_path.is_relative_to(tempfile.gettempdir()),
    },
  )


