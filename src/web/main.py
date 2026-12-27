from contextlib import asynccontextmanager
from pathlib import Path
from typing import List, Optional
from urllib.parse import urlencode

from fastapi import FastAPI, Request, Form, Query
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from src.core.change_log import ChangeLog
from src.core.exiftool import ExifToolWrapper
from src.core.gap_index import GapIndex, default_db_path
from src.core.gap_scanner import GapScanner
from src.core.paths import PathBlocked, resolve_file, resolve_folder, visible_subdirs
from src.core.photo_editor import ROTATABLE, PhotoEditor
from src.core.utils import IMAGE_EXTS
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


def _editor_url(subdir: str = "", **params) -> str:
  query = {"subdir": subdir, **{k: v for k, v in params.items() if v not in (None, "")}}
  return "/?" + urlencode(query)


def _redirect(url: str) -> RedirectResponse:
  return RedirectResponse(url=url, status_code=303)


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
  msg: str = "",
  batch: Optional[int] = None,
  checked: List[str] = Query(default=[]),
):
  base = BASE_PHOTOS_DIR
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

  preview_meta = None
  if preview_file is not None:
    try:
      preview_meta = exiftool.read_metadata_extended(str(preview_file))
    except Exception as e:
      preview_meta = {"error": str(e)}

  rel_files = [f.name for f in files]
  folder_writable = is_writable_dir(folder)
  checked_names = []
  if folder_writable:
    wanted = set(checked)
    if selected:
      wanted.add(selected)
    checked_names = [name for name in rel_files if name in wanted]

  current_index = 0
  prev_file = None
  next_file = None
  if rel_files and preview_file and preview_file.name in rel_files:
    current_index = rel_files.index(preview_file.name)
    if current_index > 0:
      prev_file = rel_files[current_index - 1]
    if current_index < len(rel_files) - 1:
      next_file = rel_files[current_index + 1]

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
      "preview_file": preview_file.name if preview_file else "",
      "preview_meta": preview_meta or {},
      "prev_file": prev_file,
      "next_file": next_file,
      "message": msg,
      "batch": batch,
      "can_rotate": preview_file is not None and preview_file.suffix.lower() in ROTATABLE,
      "folder_writable": folder_writable,
      "checked_names": checked_names,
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


@app.get("/thumb")
def thumb(subdir: str, file: str):
  """Return a JPEG thumbnail for the given file."""
  base = BASE_PHOTOS_DIR
  try:
    path = resolve_file(resolve_folder(base, subdir), file)
  except ValueError as exc:
    return _path_error(exc)
  if path is None:
    return JSONResponse({"error": "not found"}, status_code=404)

  try:
    img = Image.open(path)
    img = ImageOps.exif_transpose(img)
    img.thumbnail((800, 800))

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    buf.seek(0)
  except Exception as exc:
    return JSONResponse({"error": f"thumb error: {exc}"}, status_code=500)

  return StreamingResponse(buf, media_type="image/jpeg")


@app.post("/rotate", response_class=JSONResponse)
def rotate(
  subdir: str = Form(""),
  file: str = Form(""),
  direction: str = Form("cw"),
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


def _coordinate(value: str, limit: int, label: str) -> Optional[str]:
  """Dezimalgrad pruefen; Komma als Dezimaltrenner ist erlaubt."""
  value = value.strip().replace(",", ".")
  if not value:
    return None
  try:
    number = float(value)
  except ValueError:
    number = float("nan")
  if not abs(number) <= limit:
    raise ValueError(f"{label} ist ungültig.")
  return value


@app.post("/apply", response_class=HTMLResponse)
def apply_metadata(
  subdir: str = Form(""),
  selected_files: List[str] = Form([]),
  exif_datetime: str = Form(""),
  lat: str = Form(""),
  lon: str = Form(""),
):
  base = BASE_PHOTOS_DIR
  try:
    folder = resolve_folder(base, subdir)
  except ValueError as exc:
    return _redirect(_editor_url(msg=str(exc)))

  files = [path for name in selected_files if (path := resolve_file(folder, name))]
  if not files:
    return _redirect(_editor_url(subdir, msg="Keine Dateien ausgewählt."))

  if not is_writable_dir(folder):
    return _redirect(_editor_url(
      subdir,
      msg="Ordner ist nur lesbar – Metadaten können nicht geschrieben werden.",
    ))

  date = exif_datetime.strip() or None
  try:
    lat_val = _coordinate(lat, 90, "Breitengrad")
    lon_val = _coordinate(lon, 180, "Längengrad")
  except ValueError as exc:
    return _redirect(_editor_url(subdir, msg=str(exc)))

  if not any([date, lat_val, lon_val]):
    return _redirect(_editor_url(
      subdir, msg="Keine Änderungen – bitte Datum oder GPS eingeben.",
    ))

  try:
    result = editor.apply(base, files, date=date, lat=lat_val, lon=lon_val)
  except Exception as exc:
    logger.exception("Metadaten konnten nicht geschrieben werden")
    return _redirect(_editor_url(subdir, msg=f"Fehler beim Schreiben der Metadaten: {exc}"))

  _refresh_index(files)
  if result.error:
    msg = f"Fehler: nur {result.changed} von {result.total} Datei(en) geändert. {result.error}"
  else:
    msg = f"{result.total} Datei(en) aktualisiert."
  return _redirect(_editor_url(
    subdir, msg=msg, batch=result.batch_id if result.changed else None,
  ))


HISTORY_PAGE_SIZE = 50


@app.get("/history", response_class=HTMLResponse)
def history(request: Request, page: int = 1, batch: Optional[int] = None, msg: str = ""):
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
      "message": msg,
      "temporary": change_log.db_path.is_relative_to(tempfile.gettempdir()),
    },
  )


@app.post("/history/{batch_id}/undo", response_class=HTMLResponse)
def undo(batch_id: int):
  try:
    result = editor.undo(BASE_PHOTOS_DIR, batch_id)
  except LookupError as exc:
    return _redirect("/history?" + urlencode({"msg": str(exc)}))
  if result.restored:
    _refresh_index(result.restored)
  msg = f"{len(result.restored)} Datei(en) zurückgesetzt."
  if result.skipped:
    name, reason = result.skipped[0]
    msg += f" {len(result.skipped)} übersprungen, z. B. {name}: {reason}."
  return _redirect("/history?" + urlencode({"batch": batch_id, "msg": msg}))
