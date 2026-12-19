# ima-kb — ima knowledge base tools for Hermes

Read-only tools that call ima's official OpenAPI directly:
`POST {IMA_BASE_URL}/openapi/wiki/v1/<action>` with `ima-openapi-clientid` /
`ima-openapi-apikey` headers.

| Tool | ima action | Notes |
|---|---|---|
| `ima_kb_search(query, limit=8)` | `search_knowledge` | returns `media_id`, `title`, `media_type`, `kind` (folder/doc), `snippet` |
| `ima_kb_read(media_id, max_chars=6000)` | `get_media_info` + GET url | markdown/text only; binary pdf/doc/xlsx/pptx report `text_available: false` |
| `ima_kb_list(folder_id?, cursor?, limit=20)` | `get_knowledge_list` | browse root or a folder |

Environment (`$HERMES_HOME/.env`): `IMA_BASE_URL`, `IMA_CLIENT_ID`, `IMA_API_KEY`,
`IMA_KNOWLEDGE_BASE_ID`.

Enable in `config.yaml` (`plugins.enabled`) or with `hermes plugins enable ima-kb`.
