# Exporting from Codeviz (D-048)

The **Export** button sits on a conversation (whole codebase, a component, a past conversation, a comparison), on a walkthrough, and on the diagram toolbar. It offers two destinations:

- **Send to Atlas:** the item arrives in the chosen Atlas graph's Inbox, where you keep or discard it.
- **Save file:** a `.md`, `.png` or `.svg` file you can keep or drop into another app.

## What gets exported

| From | Format | Contents |
|---|---|---|
| Conversation | Markdown | Title; a provenance block (codebases @ revision, `Conversation: <first question> → <last answer>` and `Exported from Codeviz: <time>` as ISO 8601 with UTC offset, models, an **Open in Codeviz** `codeviz://` link); each question as a heading followed by its answer. Citations such as `path/to/file.py:120-140` link to those lines on GitHub/GitLab/Bitbucket when the codebase came from there and its revision is known. |
| Comparison conversation | Markdown | Same, with every compared codebase listed; `key:path:line` citations link per codebase. |
| Walkthrough | Markdown | Start, end, assumptions, ordered steps per component with code locations, forks, risks. |
| Diagram level | PNG (2×) or SVG | A light-theme drawing of the level: cards with icons, outside neighbours (dashed), arrows with all their labels, title and revision. |

## Atlas: local app intake contract

Codeviz's Mac backend talks to Atlas; a dev-box backend never does. The contract is a proposal to Atlas.

**Discovery.** The file `~/Library/Application Support/Atlas/intake.json` (path can be overridden with `CODEVIZ_ATLAS_DISCOVERY`) holds:

```json
{"url": "http://127.0.0.1:<port>", "token_file": "<path>", "api": 1}
```

Codeviz re-reads the token file on every request.

**Requests.** Each request carries `Authorization: Bearer <token>`.

- **`GET /v1/health`** returns `{ok, api, graphs: [{id, name, readOnly?}], default_graph?, max_bytes?}`.
- **`POST /v1/items`** takes `{graph?, title, filename, mimeType, text? | contentBase64?, kind, source, eventDate?, documentMetadata?, exportedAt?, idempotencyKey}`:
  - `kind` is `codeviz-conversation`, `codeviz-comparison`, `codeviz-walkthrough` or `codeviz-diagram`.
  - `source` is `{app: "codeviz", kind, codebases: [{name, source, revision}], codeviz_url?, exported_at, …}`.
  - `eventDate` is `{value, basis: "event", evidence}`: when the content came about. For a conversation that's its first question (or its last activity if older messages have no times); for a walkthrough, when it was traced; for a diagram, when it was drawn.
  - `documentMetadata` is `{createdAt, modifiedAt}`, and `exportedAt` is only when it was sent. All times are ISO 8601 with a UTC offset (D-051).
  - `idempotencyKey` is the sha256 of the kind, the source link and the content without its "Exported from Codeviz" line, so the same export sent twice is recognized.
  - It returns `{id, graph, status, duplicate?}`.

**Errors.** Atlas answers errors as `{error}`. Codeviz shows them as follows:

| Atlas response | What Codeviz shows |
|---|---|
| No discovery file | Atlas isn't set up to receive items yet |
| Connection refused | Atlas isn't running |
| 404 | This Atlas version can't receive items |
| 401/403 | Atlas refused the request |
| 413 | Too large |

## Codeviz endpoints (for the UI and other clients)

| Call | Returns |
|---|---|
| `POST /api/export` `{kind: "chat" \| "comparison_chat" \| "walkthrough", repo?, path?, archive?, cid?, wid?, link_backend?}` | `{title, filename, mime, text, meta}` |
| `GET /api/atlas/status` (Mac only) | `{available, graphs, default_graph}` or `{available: false, kind, title, hint}` |
| `POST /api/atlas/send` (Mac only) `{graph?, title, filename, mime, text? \| base64?, kind, meta}` | `{ok, id, graph, status, duplicate?}` |
