"""Public REST API and static widget delivery."""

from __future__ import annotations

import ipaddress
import re
from importlib import resources

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from .service import Runtime, Settings, message
from .snapshot import current_sha

MAX_BODY_BYTES = 8 * 1024
PROJECT_PATH = re.compile(r"/v1/projects/([a-z0-9-]+)")

# The playground deliberately runs under a strict policy: the widget must work
# on sites that allow nothing but its own script and API origin.
PLAYGROUND_CSP = (
    "default-src 'none'; script-src 'self'; connect-src 'self'; style-src 'self'; "
    "img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


class AskRequest(BaseModel):
    question: str = Field(max_length=4000)
    language: str | None = Field(default=None, max_length=8)


def _static(name: str) -> str:
    return resources.files("rkp").joinpath("static", name).read_text(encoding="utf-8")


def _address(value: str) -> str | None:
    """The client out of "ip", "ip:port" or "[ip]:port"; None if it is none of them.

    An IPv6 client is identified by its /64: the rest of the address is the
    client's to choose, and so is the port, which is tried as a port first
    because an unbracketed IPv6 address with a port can also read as an address.
    """
    value = value.strip()
    for candidate in (value.rpartition(":")[0], value):
        try:
            address = ipaddress.ip_address(candidate.strip("[]"))
        except ValueError:
            continue
        if address.version == 6:
            return str(ipaddress.ip_network((address, 64), strict=False))
        return str(address)
    return None


def client_address(request: Request, forwarded_hops: int = 0, header: str = "") -> str:
    """The address to rate-limit by.

    Behind a proxy the socket address is the proxy's. Two ways to do better,
    both off unless configured:

    ``header`` names a header the proxy sets itself, replacing whatever the
    client sent (CloudFront-Viewer-Address). This is the reliable one.

    ``forwarded_hops`` reads X-Forwarded-For: each trusted proxy appends the
    address it received the request from, so the client is that many entries
    from the end. Entries further left come from the client and are never
    trusted. It only holds if every hop really appends: measured on AWS, a
    Lambda function URL behind CloudFront does not, and the header reaches the
    function with a value the client chose.
    """
    if header:
        address = _address(request.headers.get(header, ""))
        if address:
            return address
    elif forwarded_hops > 0:
        chain = [part.strip() for part in request.headers.get("x-forwarded-for", "").split(",") if part.strip()]
        if len(chain) >= forwarded_hops:
            return chain[-forwarded_hops]
    return request.client.host if request.client else "unknown"


def create_app(runtime: Runtime | None = None) -> FastAPI:
    runtime = runtime or Runtime(Settings.from_env())
    base = runtime.settings.base_path
    app = FastAPI(
        title="Repository Knowledge Platform",
        version="0.1.0",
        docs_url=f"{base}/docs",
        openapi_url=f"{base}/openapi.json",
        redoc_url=None,
    )
    router = APIRouter(prefix=base)

    def allowed_origin(path: str, origin: str | None) -> str | None:
        match = PROJECT_PATH.search(path)
        project = runtime.projects.get(match.group(1)) if match else None
        if project and origin and origin in project.widget.allowed_origins:
            return origin
        return None

    @app.middleware("http")
    async def guard(request: Request, call_next):
        origin = request.headers.get("origin")
        own_origin = f"{request.url.scheme}://{request.headers.get('host', '')}"
        cross_origin = origin is not None and origin != own_origin
        granted = allowed_origin(request.url.path, origin) if cross_origin else None
        cors = {"Vary": "Origin"}
        if granted:
            cors["Access-Control-Allow-Origin"] = granted

        if request.method == "OPTIONS":
            if not granted:
                return Response(status_code=403, headers=cors)
            return Response(
                status_code=204,
                headers={
                    **cors,
                    "Access-Control-Allow-Methods": "GET, POST",
                    "Access-Control-Allow-Headers": "content-type, x-amz-content-sha256",
                    "Access-Control-Max-Age": "600",
                },
            )
        if cross_origin and not granted and PROJECT_PATH.search(request.url.path):
            return JSONResponse({"detail": "origin not allowed for this project"}, 403, headers=cors)
        if int(request.headers.get("content-length") or 0) > MAX_BODY_BYTES:
            return JSONResponse({"detail": "request body too large"}, 413, headers=cors)

        response = await call_next(request)
        for name, value in cors.items():
            response.headers[name] = value
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def project_or_404(project_id: str):
        project = runtime.projects.get(project_id)
        if project is None:
            raise HTTPException(404, "unknown project")
        return project

    @router.get("/healthz")
    def healthz() -> dict:
        return {"status": "ok"}

    @router.get("/v1/projects/{project_id}")
    def project_info(project_id: str) -> JSONResponse:
        project = project_or_404(project_id)
        sha = current_sha(runtime.settings.data_dir, project_id)
        body = {
            "id": project.id,
            "name": project.name,
            "repository": project.repository.slug,
            "languages": project.assistant.languages,
            "welcome": project.assistant.welcome,
            "suggested_questions": project.assistant.suggested_questions,
            "accent": project.widget.accent,
            "max_question_chars": project.limits.max_question_chars,
            "snapshot": {"sha": sha} if sha else None,
            # False while no model credential is configured. The widget stays
            # hidden then, rather than offer something that can only fail.
            "available": bool(sha) and runtime.available(),
        }
        # Short enough that the widget appears soon after a key is configured,
        # long enough that a page view rarely costs an invocation.
        return JSONResponse(body, headers={"Cache-Control": "public, max-age=60"})

    @router.post("/v1/projects/{project_id}/ask")
    def ask(project_id: str, body: AskRequest, request: Request) -> JSONResponse:
        project = project_or_404(project_id)
        language = body.language if body.language in project.assistant.languages else None
        client = client_address(request, runtime.settings.forwarded_hops, runtime.settings.client_address_header)
        no_store = {"Cache-Control": "no-store"}
        if not runtime.state.allow_request(f"{project_id}:{client}", project.limits.requests_per_minute_per_ip):
            fallback = language or project.assistant.languages[0]
            return JSONResponse(
                {"status": "rate_limited", "answer": message("rate_limited", fallback, project),
                 "language": fallback, "citations": [], "snapshot": None, "cached": False},
                status_code=429,
                headers={"Retry-After": "60", **no_store},
            )
        try:
            result = runtime.ask(project_id, body.question, language=language)
        except FileNotFoundError:
            raise HTTPException(503, "project is not indexed yet") from None
        status_code = {"invalid": 400, "error": 502, "unavailable": 503}.get(result.status, 200)
        return JSONResponse(result.public(), status_code=status_code, headers=no_store)

    @router.get("/widget.js")
    def widget() -> Response:
        return Response(
            _static("widget.js"),
            media_type="text/javascript",
            headers={
                "Cache-Control": "no-cache",
                "Cross-Origin-Resource-Policy": "cross-origin",
            },
        )

    @router.get("/playground/{project_id}", response_class=HTMLResponse)
    def playground(project_id: str) -> HTMLResponse:
        project = project_or_404(project_id)
        html = _static("playground.html").replace("{{project_id}}", project.id).replace("{{base}}", base)
        return HTMLResponse(html, headers={"Content-Security-Policy": PLAYGROUND_CSP, "Cache-Control": "no-store"})

    @router.get("/playground.css")
    def playground_css() -> Response:
        return Response(_static("playground.css"), media_type="text/css")

    app.include_router(router)
    return app
