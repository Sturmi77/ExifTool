"""In-memory Immich answering the API calls the app makes (3.4 schema)."""
import hashlib
import json
import re
import uuid

import httpx


class FakeImmich:
    def __init__(self):
        self.permissions = ["asset.read", "asset.upload", "job.create"]
        self.assets: dict[str, dict] = {}  # sha1 -> asset
        self.library: dict[str, str] = {}  # originalPath -> id
        self.second: dict[str, str] = {}  # dieselbe Datei in einer weiteren Bibliothek
        self.previews: dict[str, str] = {}  # id -> thumbhash
        self.jobs: list[tuple[str, list[str]]] = []
        self.uploads: list[dict] = []
        self.fail_names: set[str] = set()
        self.down = False
        self.transport = httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("down", request=request)
        if request.headers.get("x-api-key") != "key":
            return httpx.Response(401, json={"message": "Invalid API key"})
        raw = request.read()
        route = f"{request.method} {request.url.path}"
        if route == "GET /api/api-keys/me":
            return httpx.Response(200, json={"permissions": self.permissions})
        if route == "POST /api/assets":
            return self.upload(request, raw)
        body = json.loads(raw)
        if route == "POST /api/assets/bulk-upload-check":
            return httpx.Response(200, json={"results": [self.check(a) for a in body["assets"]]})
        if route == "POST /api/search/metadata":
            wanted = body["filter"]["originalPath"]["in"]
            items = [{"id": library[p], "originalPath": p,
                      "thumbhash": self.previews.get(library[p], "alt")} for library in (self.library, self.second) for p in wanted if p in library]
            return httpx.Response(200, json={"assets": {"items": items, "nextPage": None}})
        if route == "POST /api/assets/jobs":
            self.jobs.append((body["name"], body["assetIds"]))
            return httpx.Response(204)
        return httpx.Response(404, json={"message": "Not found"})

    def check(self, item):
        asset = self.assets.get(item["checksum"])
        if not asset:
            return {"id": item["id"], "action": "accept"}
        return {"id": item["id"], "action": "reject", "reason": "duplicate",
                "assetId": asset["id"], "isTrashed": asset["trashed"]}

    def upload(self, request, raw):
        boundary = request.headers["content-type"].split("boundary=")[1].encode()
        fields = {}
        for part in raw.split(b"--" + boundary)[1:-1]:
            head, _, value = part[2:].partition(b"\r\n\r\n")
            fields[re.search(rb'name="(\w+)"', head).group(1).decode()] = value[:-2]
        name = fields["filename"].decode()
        if name in self.fail_names:
            return httpx.Response(500, json={"message": "kaputt"})
        sha1 = hashlib.sha1(fields["assetData"]).hexdigest()
        assert request.headers["x-immich-checksum"] == sha1
        known = sha1 in self.assets
        asset = self.assets.setdefault(sha1, {"id": str(uuid.uuid4()), "trashed": False})
        self.uploads.append({"name": name, "created": fields["fileCreatedAt"].decode()})
        return httpx.Response(200 if known else 201, json={
            "id": asset["id"], "status": "duplicate" if known else "created",
        })
