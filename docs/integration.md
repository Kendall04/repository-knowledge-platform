# Integrating a repository

Adding the assistant to a project takes three steps: describe the repository
in a YAML file, index it, and put two tags on the project's website. Nothing in
the platform's code changes, and nothing is added to the repository itself.

## 1. Register the repository

Create `projects/<id>.yaml`. The file name is free; `id` is what the widget and
the API use.

```yaml
id: my-project                    # lowercase letters, digits and dashes
name: My Project                  # shown in the widget header
description: >                    # one or two sentences; tells the model what is on-topic
  A payments API written in Go, deployed on Kubernetes with Argo CD.

repository:
  slug: owner/my-project          # must be a public GitHub repository
  ref: main                       # branch, tag or commit SHA

knowledge:
  include:                        # repo-relative globs; ** crosses directories
    - README.md
    - docs/**/*.md
  exclude:                        # optional
    - docs/archive/**
  language: en                    # language the documents are written in (default en)

assistant:
  languages: [en, es]             # the first one is the default
  welcome:
    en: Ask me how this project works.
    es: Pregúntame cómo funciona este proyecto.
  suggested_questions:
    en:
      - How do I run it locally?
    es:
      - ¿Cómo lo ejecuto en local?
  allowed_link_hosts:             # hosts an answer may mention, besides github.com and loopback
    - my-project.example.com

widget:
  allowed_origins:                # sites allowed to embed the widget (exact origins)
    - https://my-project.example.com
    - http://127.0.0.1:3000
  accent: "#2f6feb"               # button and link color

limits:                           # all optional; these are the defaults
  max_question_chars: 400
  requests_per_minute_per_ip: 6
  daily_requests: 300
  daily_budget_usd: 1.0
```

Unknown keys are rejected, so a typo fails loudly instead of being ignored.

What to index:

- Start with the documents a newcomer would read: the README and the guides.
  Long changelogs, generated files and planning notes add noise and make
  retrieval worse.
- Only `.md`, `.markdown`, `.txt`, `.json`, `.yaml` and `.yml` files are
  indexed, whatever the globs match.
- `.env*`, `*.tfstate*`, `*.tfvars`, key files, `secrets/` directories and lock
  files are never indexed, even if a glob includes them.
- Set `knowledge.language` to the language the documents are written in.
  Questions asked in any other language listed under `assistant.languages` are
  translated to it before searching and answered in the visitor's language.
- List under `assistant.allowed_link_hosts` the sites your documentation
  legitimately sends readers to (the project's own site, a status page). Every
  other URL or domain is removed from answers, whatever the documents say. If
  an answer shows `[link removed]` where a real link belongs, that host is
  missing from the list.
- The repository must be public, because every answer links to it. Do not point
  a project at a private repository: visitors would get broken links and its
  content would reach the public through the answers.

## 2. Index it

```sh
rkp index my-project
```

This resolves `ref` to a commit SHA, downloads that commit, and writes a
snapshot under `data/snapshots/my-project/<sha>/`. The snapshot becomes the one
served immediately; a running server picks it up on the next question.

Re-run the command whenever the documentation changes. Answers always cite the
commit they were built from, so links stay valid after the branch moves on, and
cached answers from the previous commit are no longer served.

Indexing is an administrator action. The public API cannot register or
re-index a repository.

Check the result before publishing:

```sh
rkp ask my-project "How do I run it locally?" --provider claude-cli
```

## 3. Embed the widget

Add the script once and the element where the page's body ends:

```html
<script src="https://YOUR-API-ORIGIN/widget.js" defer></script>
<repo-assistant project="my-project"></repo-assistant>
```

It is a standard custom element, so it works in plain HTML and in any
framework. In a single-page app, put it in the HTML shell outside the
framework's root element so it stays on every route.

| Attribute | Values | Default |
| --- | --- | --- |
| `project` | The project `id` | required |
| `api` | API origin, if different from where `widget.js` was loaded | script origin |
| `lang` | `auto`, `en`, `es` | `auto` (page language, then browser language) |
| `theme` | `auto`, `light`, `dark` | `auto` (follows the system setting) |
| `position` | `right`, `left` | `right` |

The site's origin must be listed in `widget.allowed_origins`, exactly as the
browser sends it (scheme, host and port, no trailing slash). Restart the server
after editing a project file.

The widget shows itself only once the project endpoint reports the assistant
as available, so the tags can be on a page before the service behind them has
a model key. To serve the API from the site's own domain, as a path of its
CloudFront distribution, see [deployment-aws.md](deployment-aws.md).

### Sites with a Content-Security-Policy

The widget needs two allowances and nothing else:

```
script-src  'self' https://YOUR-API-ORIGIN;
connect-src 'self' https://YOUR-API-ORIGIN;
```

It does not need `'unsafe-inline'` for scripts or styles, `style-src` changes,
`frame-src`, or `img-src`. Styles are applied through constructable
stylesheets inside a shadow root, and answers are rendered as DOM nodes. The
playground page (`/playground/<id>`) is served under
`default-src 'none'; script-src 'self'; connect-src 'self'; style-src 'self'`
to keep this true.

If the site's policy is published as evidence or asserted by tests, adding the
assistant is a real change to its security posture ("this page makes no network
requests" stops being true). Decide that deliberately and update those tests
and documents with it.

### Trying it on a site before changing the site

Both reference integrations add the widget only to their local development
server, behind two environment variables, so the committed HTML, the production
build and the hosted policy stay untouched:

```sh
REPO_ASSISTANT_ORIGIN=http://127.0.0.1:8787
REPO_ASSISTANT_PROJECT=my-project
```

- A hand-written Node server injects the two tags into the HTML shell and
  extends its CSP header with the origin when the variables are set.
- A Vite app uses a `transformIndexHtml` plugin with `apply: "serve"`, which
  runs in `vite dev` only.

Either way the origin is validated as a loopback address, so the switch cannot
point a development server at a remote host.

## Using the API directly

The widget is a thin client over two endpoints. OpenAPI is served at `/docs`.

```
GET  /v1/projects/{id}
POST /v1/projects/{id}/ask      {"question": "...", "language": "en"}
```

```json
{
  "status": "answered",
  "answer": "Each zone's NAT instance is replaced by its Auto Scaling group [1].",
  "language": "en",
  "citations": [
    {
      "n": 1,
      "path": "docs/recovery.md",
      "start_line": 7,
      "end_line": 7,
      "url": "https://github.com/owner/repo/blob/<sha>/docs/recovery.md?plain=1#L7",
      "section": "Network and database recovery > Automatic NAT Recovery",
      "snippet": "Each Availability Zone uses a NAT instance managed by..."
    }
  ],
  "snapshot": {"sha": "<sha>"},
  "cached": false
}
```

`status` is one of:

| Status | HTTP | Meaning |
| --- | --- | --- |
| `answered` | 200 | `answer` is Markdown with `[n]` markers that match `citations`. |
| `no_evidence` | 200 | The documentation does not cover the question. |
| `off_topic` | 200 | The question is not about the project, or tried to redirect the assistant. |
| `paused` | 200 | The project's daily budget is used up. No model call was made. |
| `invalid` | 400 | The question is empty, too short or too long. |
| `rate_limited` | 429 | Too many requests from this client in the last minute. |
| `error` | 502 | The model provider failed. |

For every status except `answered`, `answer` is a fixed localized message.

## Checking quality for a new repository

Copy an existing file in `evals/datasets/`, write questions whose answers you
know, and list for each the files that contain the answer and the terms a
correct answer must mention. Include a few questions the documentation does not
answer; those are the ones that catch a model filling gaps from memory.

```sh
rkp eval my-project --retrieval-only                           # no model calls
rkp eval my-project --provider claude-cli --models haiku sonnet
```
