# pandora-notes — Pandora noted notes for Hermes

Calls Pandora's loopback notes service `POST http://127.0.0.1:19110/rpc`
(`{"action","input"}`; `input.identity.owner_id = hermes`).

| Tool | noted action | Notes |
|---|---|---|
| `note_search(query?, tag?, limit=20)` | `note.query.run` | empty args lists all notes of the owner; filters: `note.title` keyword, `tag.path` |
| `note_read(note_id)` | `note.present` (editor) | returns title + flattened text + note_version |
| `note_create(title, content)` | `note.block.sync` (base_version 0) | paragraph blocks, order keys `000001…`, collection `personal` |
| `note_append(note_id, content)` | `note.present` + `note.block.sync` | full-list write-back (existing blocks re-sent, then new paragraphs) |
| `note_delete(note_id)` | `note.note.delete` | soft delete into recycle bin |

Environment overrides: `PANDORA_NOTE_ENDPOINT` (default `http://127.0.0.1:19110/rpc`),
`PANDORA_NOTE_OWNER` (default `hermes`).

Enable with `hermes plugins enable pandora-notes` (listed in `config.yaml` `plugins.enabled`).
