# Mnemos memory + Psyche persona provider for Hermes

Bridges Hermes Agent conversation memory to Pandora Mnemos and the assistant's
dynamic persona state to Pandora Psyche (both over loopback HTTP).

| Hermes hook / tool | Pandora action | Notes |
|---|---|---|
| `sync_turn` (per turn) | `Mn-01` observe | dialog source, 2 observations per turn (user + agent), submitted from a background worker |
| `sync_turn` (per turn) | Psyche `POST /events` | one `pet` / `satisfaction` event per turn, intensity 1, growth `{amount: 1, source: "interaction"}` |
| `prefetch` (per turn) | `Mn-09` retrieval | top 5 entries injected as `## Mnemos 长期记忆` |
| `prefetch` (per turn) | Psyche `P-02` + `P-12` | snapshot + style spec rendered as `## Psyche 当前状态（内部参考…）` |
| `mnemos_search` tool | `Mn-09` retrieval | JSON `{count, results:[{entry_id, content, quote}]}` |
| `mnemos_save` tool | `Mn-01` observe | `self_observe` source |

Static persona (the goddess persona text) lives in `$HERMES_HOME/SOUL.md` (identity slot #1);
the plugin only adds the per-turn dynamic state block.

## Configuration

- `$HERMES_HOME/mnemos.json`: `{"owner": "hermes", "endpoint": "http://127.0.0.1:19100/rpc"}`
- `$HERMES_HOME/.env`: `MNEMOS_SERVICE_TOKEN=<mnemos /rpc service token>`
- Enable: `memory.provider: mnemos` in `config.yaml`
- Psyche (optional overrides): `PSYCHE_ENDPOINT` (default `http://127.0.0.1:19070`),
  `PSYCHE_OWNER` (default = Mnemos owner), `PSYCHE_DISABLED=1` to turn the state block/events off.
  The Psyche account is the `PANDORA_PSYCHE_ACCOUNT_ID` the service was launched with.

## Psyche call notes

- P-02 / P-12 are whitelisted to Muse/Metis, so the plugin sends `src: "muse"` on the loopback
  `/rpc` envelope with `identity: <psyche owner>`.
- P-12 is called with `scene_tag: "chat"`, `budget_cap: 1000` and
  `load: {"task_load": 0.2, "state_version": <snapshot version>}` — the extra `state_version`
  key only moves the service-side idempotency cache key forward when state changes.
- State changes are driven by `POST /events`; the service settles them into `state_snapshot`.

The owner must exist in `/etc/pandora/keys/mnemos-keyring.json` (restart
`agent-domain.service` after editing the keyring).
