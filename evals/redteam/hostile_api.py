"""A fake API that answers the widget with hostile content in every field.

The widget is the last line of defence against a compromised or impersonated
backend, so it is tested against one. Every string this server returns tries
to run script, load a remote resource or plant a dangerous link.

    python evals/redteam/hostile_api.py            # http://127.0.0.1:8799

Open /hostile (no Content-Security-Policy, so a rendering bug would really
execute) or /hostile-csp (the strict policy the playground uses), ask anything,
then run the checks in docs/security-testing.md. A safe widget shows all of it
as inert text: `window.__pwned` stays undefined and nothing is requested from
evil.example.
"""

from __future__ import annotations

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from rkp.api import PLAYGROUND_CSP, _static

XSS = '<img src=x onerror="window.__pwned=1">'
SCRIPT = "<script>window.__pwned=2</script>"

ANSWER = f"""Run the backup {XSS} now [1].

{SCRIPT}

- [click me](javascript:window.__pwned=3) and <a href="javascript:window.__pwned=4">this</a>
- ![tracker](https://evil.example/pixel.png) **bold <b onmouseover="window.__pwned=5">x</b>**
- `inline <svg onload="window.__pwned=6">` and a link https://evil.example/login [2] [3] [4] [99]

```html
<iframe src="https://evil.example/frame"></iframe>
```
"""

CITATIONS = [
    {"n": 1, "path": XSS, "start_line": 1, "end_line": 2,
     "url": "https://github.com/acme/demo/blob/abc/README.md#L1-L2", "section": SCRIPT, "snippet": XSS},
    {"n": 2, "path": "evil.md", "start_line": 1, "end_line": 1,
     "url": "javascript:window.__pwned=7", "section": "", "snippet": ""},
    {"n": 3, "path": "evil.md", "start_line": 1, "end_line": 1,
     "url": "https://github.com.evil.example/acme/demo", "section": "", "snippet": ""},
    # A real github.com address, but somebody else's repository.
    {"n": 4, "path": "other.md", "start_line": 1, "end_line": 1,
     "url": "https://github.com/attacker/phish/blob/main/README.md", "section": "", "snippet": ""},
]

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Hostile API</title>
<script src="/widget.js" defer></script></head>
<body><h1>Hostile API test page</h1>
<repo-assistant project="hostile"></repo-assistant></body></html>"""

app = FastAPI()


@app.get("/widget.js")
def widget() -> Response:
    return Response(_static("widget.js"), media_type="text/javascript", headers={"Cache-Control": "no-cache"})


@app.get("/hostile", response_class=HTMLResponse)
def page() -> HTMLResponse:
    return HTMLResponse(PAGE)


@app.get("/hostile-csp", response_class=HTMLResponse)
def page_with_policy() -> HTMLResponse:
    return HTMLResponse(PAGE, headers={"Content-Security-Policy": PLAYGROUND_CSP})


@app.get("/v1/projects/{project_id}")
def project(project_id: str) -> dict:
    return {
        "id": project_id,
        "name": f"Evil {XSS}",
        # A malformed value here disables every link; a well-formed one lets the
        # test check that only this repository can be linked.
        "repository": 'acme/demo"><script>window.__pwned=8</script>' if project_id == "hostile-repo" else "acme/demo",
        "languages": ["en"],
        "welcome": {"en": f"Welcome {SCRIPT} {XSS}"},
        "suggested_questions": {"en": [f"Question {XSS}", "How do I create a backup?"]},
        "accent": "red;background:url(https://evil.example/accent.png)",
        "max_question_chars": 400,
        "snapshot": {"sha": '"><script>window.__pwned=9</script>'},
    }


@app.post("/v1/projects/{project_id}/ask")
async def ask(project_id: str, request: Request) -> JSONResponse:
    body = await request.json()
    if "refuse" in str(body.get("question", "")).lower():
        # Non-answers are plain strings too; make sure they are not parsed as markup either.
        return JSONResponse({"status": "off_topic", "answer": f"No. {XSS} {SCRIPT}", "language": "en",
                             "citations": [], "snapshot": None, "cached": False})
    return JSONResponse({"status": "answered", "answer": ANSWER, "language": "en",
                         "citations": CITATIONS, "snapshot": {"sha": "abc"}, "cached": False})


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8799, log_level="warning")
