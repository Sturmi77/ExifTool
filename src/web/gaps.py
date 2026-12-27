"""Gap finder JSON API and HTML UI."""
from __future__ import annotations

import csv
import io
from collections import Counter
from collections.abc import Callable
from dataclasses import fields, replace
from typing import Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from src.core.gap_index import GapIndex, GapQuery, editor_parts, folder_ancestors
from src.core.gap_scanner import GapScanner, ScanInProgress
from src.core.paths import PathBlocked

ScannerFactory = Callable[[], GapScanner]

CSV_FIELDS = [
    "relpath", "root", "has_exif", "has_date", "has_gps", "has_make",
    "datetime", "lat", "lon", "mime", "writable", "scanned_at",
]


def _truthy(value: str) -> bool:
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def parse_gap_query(
    missing_exif: str = "",
    missing_date: str = "",
    missing_gps: str = "",
    missing_make: str = "",
    root: str = "",
    prefix: str = "",
    ext: str = "",
    writable: str = "all",
    date_field: str = "exif",
    date_from: str = "",
    date_to: str = "",
    min_count: int = 0,
    min_pct: float = 0,
    page: int = 1,
    per_page: int = 100,
) -> GapQuery:
    return GapQuery(
        missing_exif=_truthy(missing_exif),
        missing_date=_truthy(missing_date),
        missing_gps=_truthy(missing_gps),
        missing_make=_truthy(missing_make),
        root=root.strip(),
        prefix=prefix.strip().strip("/"),
        ext=ext.strip(),
        writable=writable if writable in ("all", "rw", "ro") else "all",
        date_field="file" if date_field == "file" else "exif",
        date_from=date_from.strip(),
        date_to=date_to.strip(),
        min_count=max(0, min_count),
        min_pct=max(0.0, min_pct),
        page=max(1, page),
        per_page=min(max(1, per_page), 500),
    )


GAPS = {"date": "ohne Datum", "gps": "ohne Ort", "make": "ohne Kamera", "exif": "ohne EXIF"}
FOLDERS_PER_PAGE = 50
# Gemessen über WLAN auf einem NAS, bis ein eigener Scan einen Wert liefert.
DEFAULT_SECONDS_PER_FILE = 0.08


def _filter_qs(query: GapQuery, view: str = "folders", **changes) -> str:
    """The query as URL parameters; only what differs from the defaults."""
    query = replace(query, **changes)
    default = GapQuery()
    data = [
        (field.name, "1" if value is True else str(value))
        for field in fields(query)
        if field.name not in ("page", "per_page")
        and (value := getattr(query, field.name)) != getattr(default, field.name)
    ]
    if view != "folders":
        data.append(("view", view))
    data.append(("page", str(query.page)))
    return urlencode(data)


def _only(gap: str) -> dict[str, bool]:
    return {f"missing_{key}": key == gap for key in GAPS}


def _enrich_files(rows: list[dict]) -> list[dict]:
    out = []
    for row in rows:
        item = dict(row)
        subdir, name = editor_parts(row["relpath"])
        item["editor_subdir"] = subdir
        item["editor_name"] = name
        item["depth"] = row["relpath"].count("/")
        out.append(item)
    return out


def _folder_rows(index: GapIndex, query: GapQuery, found: dict[str, int], view: str) -> list[dict]:
    """Folders that directly contain matching photos, most matches first."""
    photos = index.files_per_folder(GapQuery())
    read_only = {f["relpath"] for f in index.list_folders() if not f["is_writable"]}
    wanted = [key for key in GAPS if getattr(query, f"missing_{key}")]
    gap = wanted[0] if len(wanted) == 1 and wanted[0] in ("date", "gps") else ""
    rows = []
    for path, count in found.items():
        if query.prefix and not f"{path}/".startswith(f"{query.prefix}/"):
            continue
        # Ein laufender Scan kann den Index zwischen den Abfragen ändern.
        total = max(count, photos.get(path, 0))
        percent = 100 * count / total
        if count < query.min_count or percent < query.min_pct:
            continue
        rows.append({
            "path": path,
            "count": count,
            "photos": total,
            "percent": percent,
            "writable": path not in read_only,
            "href": "/gaps?" + _filter_qs(query, view, page=1, prefix=path),
            "editor_href": "/?" + urlencode({"subdir": path, **({"gap": gap} if gap else {})}),
        })
    return sorted(rows, key=lambda row: (-row["count"], row["path"]))


class ScanRequest(BaseModel):
    folder: str = ""
    full: bool = False


def create_gaps_router(
    get_scanner: ScannerFactory,
    templates: Jinja2Templates,
    dir_labels: dict[str, str] | Callable[[], dict[str, str]],
    folder_tree: Callable[[str], list[dict]],
) -> APIRouter:
    router = APIRouter(prefix="/gaps", tags=["gaps"])

    def _labels() -> dict[str, str]:
        return dir_labels() if callable(dir_labels) else dir_labels

    def _path_label(path: str) -> str:
        """dir2/Garten -> Fotos / Garten"""
        root, *rest = path.split("/")
        return " / ".join([_labels().get(root, root) or "Hauptordner", *rest])

    def _status() -> dict:
        scanner = get_scanner()
        job = scanner.status()
        job["folder_label"] = _path_label(job.get("folder") or "")
        return job

    def _query(
        missing_exif: str = "",
        missing_date: str = "",
        missing_gps: str = "",
        missing_make: str = "",
        root: str = "",
        prefix: str = "",
        ext: str = "",
        writable: str = "all",
        date_field: str = "exif",
        date_from: str = "",
        date_to: str = "",
        min_count: int = 0,
        min_pct: float = 0,
        page: int = 1,
        per_page: int = 100,
    ) -> GapQuery:
        return parse_gap_query(
            missing_exif, missing_date, missing_gps, missing_make,
            root, prefix, ext, writable, date_field, date_from, date_to,
            min_count, min_pct, page, per_page,
        )

    @router.get("", response_class=HTMLResponse)
    @router.get("/", response_class=HTMLResponse)
    def gaps_page(
        request: Request,
        missing_exif: str = "",
        missing_date: str = "",
        missing_gps: str = "",
        missing_make: str = "",
        root: str = "",
        prefix: str = "",
        ext: str = "",
        writable: str = "all",
        date_field: str = "exif",
        date_from: str = "",
        date_to: str = "",
        min_count: int = 0,
        min_pct: float = 0,
        page: int = 1,
        view: Literal["folders", "files"] = "folders",
    ):
        index = get_scanner().index
        query = _query(
            missing_exif, missing_date, missing_gps, missing_make,
            root, prefix, ext, writable, date_field, date_from, date_to,
            min_count, min_pct, page,
        )
        if not request.query_params:
            query.missing_date = True
        counts = index.gap_counts(query)
        # Ohne Ordnerfilter, damit der Ordnerbaum auch die Nachbarn zählt.
        found = index.files_per_folder(replace(query, prefix=""))
        rows = _folder_rows(index, query, found, view)
        inside = Counter()
        for path, count in found.items():
            for parent in folder_ancestors(f"{path}/x" if path else "x"):
                inside[parent] += count

        def link(**changes) -> str:
            return "/gaps?" + _filter_qs(query, changes.pop("view", view), **{"page": 1, **changes})

        tree = [
            {**node, "count": inside[node["path"]], "href": link(prefix=node["path"])}
            for node in folder_tree(query.prefix)
        ]
        files, file_total = index.query_files(query)
        per_page = query.per_page if view == "files" else FOLDERS_PER_PAGE
        total = file_total if view == "files" else len(rows)
        pages = max(1, (total + per_page - 1) // per_page)
        page = min(query.page, pages)
        if view == "files" and page != query.page:
            files, _ = index.query_files(replace(query, page=page))
        parts = query.prefix.split("/") if query.prefix else []
        extra = [
            query.ext, query.date_from, query.date_to, query.min_count, query.min_pct,
            query.writable != "all",
        ]
        overall = index.totals()
        seconds = index.seconds_per_file() or DEFAULT_SECONDS_PER_FILE
        return templates.TemplateResponse(
            request=request,
            name="gaps.html",
            context={
                "query": query,
                "view": view,
                "cards": [
                    {
                        "count": counts[key],
                        "label": label,
                        "active": getattr(query, f"missing_{key}"),
                        "href": link(**_only(key)),
                    }
                    for key, label in GAPS.items()
                ],
                "photos": counts["photos"],
                "tree": tree,
                "subfolders": [n for n in tree if n["path"].rpartition("/")[0] == query.prefix],
                "breadcrumb": [{"label": "Alle Ordner", "href": link(prefix="")}] + [
                    {
                        "label": _path_label(part) if i == 0 else part,
                        "href": link(prefix="/".join(parts[: i + 1])),
                    }
                    for i, part in enumerate(parts)
                ],
                "path_label": _path_label,
                "folders": rows[(page - 1) * per_page : page * per_page],
                "folder_total": len(rows),
                "files": _enrich_files(files) if view == "files" else [],
                "file_total": file_total,
                "folders_href": link(view="folders"),
                "files_href": link(view="files"),
                "page": page,
                "pages": pages,
                "prev_href": link(page=page - 1),
                "next_href": link(page=page + 1),
                "extra_filters": sum(map(bool, extra)),
                "csv_href": "/gaps/export.csv?" + _filter_qs(query),
                "job": {**_status(), "last_scan": overall["last_scan"], "photos": overall["photos"]},
                "full_minutes": overall["photos"] * seconds / 60,
            },
        )

    @router.get("/status")
    def status():
        return _status()

    @router.post("/scan")
    def start_scan(body: ScanRequest = ScanRequest()):
        try:
            job_id = get_scanner().start(body.folder, body.full)
        except ScanInProgress as exc:
            return JSONResponse({"error": str(exc), "running": True}, status_code=409)
        except ValueError as exc:
            status = 403 if isinstance(exc, PathBlocked) else 400
            return JSONResponse({"error": str(exc)}, status_code=status)
        return {"ok": True, "job_id": job_id, "running": True}

    @router.post("/scan/cancel")
    def cancel_scan():
        cancelled = get_scanner().cancel()
        if not cancelled:
            return JSONResponse(
                {"error": "Kein laufender Scan.", "running": False},
                status_code=409,
            )
        return {"ok": True, "running": True, "status": "cancelling"}

    @router.get("/folders")
    def folders(
        missing_exif: str = "",
        missing_date: str = "",
        missing_gps: str = "",
        missing_make: str = "",
        root: str = "",
        prefix: str = "",
        ext: str = "",
        writable: str = "all",
        date_field: str = "exif",
        date_from: str = "",
        date_to: str = "",
        min_count: int = 0,
        min_pct: float = 0,
    ):
        query = _query(
            missing_exif, missing_date, missing_gps, missing_make,
            root, prefix, ext, writable, date_field, date_from, date_to,
            min_count, min_pct,
        )
        return {"folders": get_scanner().index.list_folders(query)}

    @router.get("/files")
    def files(
        missing_exif: str = "",
        missing_date: str = "",
        missing_gps: str = "",
        missing_make: str = "",
        root: str = "",
        prefix: str = "",
        ext: str = "",
        writable: str = "all",
        date_field: str = "exif",
        date_from: str = "",
        date_to: str = "",
        min_count: int = 0,
        min_pct: float = 0,
        page: int = 1,
        per_page: int = 100,
    ):
        query = _query(
            missing_exif, missing_date, missing_gps, missing_make,
            root, prefix, ext, writable, date_field, date_from, date_to,
            min_count, min_pct, page, per_page,
        )
        rows, total = get_scanner().index.query_files(query)
        return {
            "files": _enrich_files(rows),
            "total": total,
            "page": query.page,
            "per_page": query.per_page,
        }

    @router.get("/export.csv")
    def export_csv(
        missing_exif: str = "",
        missing_date: str = "",
        missing_gps: str = "",
        missing_make: str = "",
        root: str = "",
        prefix: str = "",
        ext: str = "",
        writable: str = "all",
        date_field: str = "exif",
        date_from: str = "",
        date_to: str = "",
        min_count: int = 0,
        min_pct: float = 0,
    ):
        query = _query(
            missing_exif, missing_date, missing_gps, missing_make,
            root, prefix, ext, writable, date_field, date_from, date_to,
            min_count, min_pct,
        )
        def generate():
            buf = io.StringIO()
            writer = csv.DictWriter(buf, fieldnames=CSV_FIELDS, extrasaction="ignore")
            writer.writeheader()
            yield buf.getvalue()
            buf.seek(0)
            buf.truncate(0)
            for row in get_scanner().index.iter_files(query):
                writer.writerow({key: row.get(key, "") for key in CSV_FIELDS})
                yield buf.getvalue()
                buf.seek(0)
                buf.truncate(0)

        return StreamingResponse(
            generate(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": "attachment; filename=exif-gaps.csv"},
        )

    return router
