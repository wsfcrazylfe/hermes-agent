# pandora-psyche — Pandora persona for Hermes

Reads Pandora's persona system `psyche-server` over its loopback RPC:

```
POST http://127.0.0.1:19070/rpc
```

| Tool | psyche interface | Caller | Returns |
|---|---|---|---|
| `psyche_persona` | `X-06 persona_get` | `muse` (configurable) | eight traits, modulation, mood, bond tier, level |
| `psyche_growth` | `X-05 growth_get` | `end` | level, exp, exp-to-next, eight attribute bars, streak days |
| `psyche_growth_export` | `P-09` | `end` | level, xp, bond, tier, eta, g |
| `psyche_state` | `P-10` | `end` | state snapshot + reason chain (`PSYCHE__E_NO_STATE` when empty) |

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `PANDORA_PSYCHE_ENDPOINT` | `http://127.0.0.1:19070/rpc` | psyche `/rpc` endpoint |
| `PANDORA_PSYCHE_OWNER` | `primary` | Pandora account id that owns the persona |
| `PANDORA_PSYCHE_CALLER` | `end` | caller declared for the end read faces |
| `PANDORA_PSYCHE_PERSONA_CALLER` | `muse` | caller declared for `psyche_persona` (X-06) |

## The caller gate (read this before changing anything)

Psyche authorises by **caller name carried in the envelope**, not by a token:

- `end` may call `P-09`, `P-10`, `X-05` — the end-client read faces.
- `muse` may call `P-01`, `P-05`, `P-12`, `P-13`, `P-04` and `X-06`.

Psyche trusts the declared caller and expects the Iris gateway to be the only path
that can claim an internal caller name; a direct loopback call that says `src: "muse"`
is forging that identity. Two honest ways to read the persona summary:

1. **Register Hermes as a first-class caller** — add it to `Caller` in
   `crates/psyche/psyche-core/src/p.rs` and to the `X-06` check in
   `crates/psyche/psyche-server/src/actions.rs`, rebuild `psyche-server`, restart
   `agent-domain.service`, then set `PANDORA_PSYCHE_PERSONA_CALLER=hermes`.
2. **Stay in the end role** — set `PANDORA_PSYCHE_PERSONA_CALLER=end`; the call
   fails with `PSYCHE__E_IDENTITY_MISMATCH` and the plugin returns psyche's own
   error plus a hint.

Enable with `hermes plugins enable pandora-psyche`; the toolset is `pandora_psyche`
(add it to `platform_toolsets.cli`).
