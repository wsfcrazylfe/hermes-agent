// Pandora console — Hermes Desktop / Webapp plugin (disk ESM, no build step).
// Contributes the /pandora page + sidebar nav row with four tabs:
//   成本 (cost, dsh Settings→Cost layout) · 时间线 (goal + team task boards) ·
//   会话检查器 (session inspector) · GenUI (renders genui_emit specs)
// Plus the dsh cost surfaces: per-turn cost line (transcript.turnFooter) and
// a composer underside strip with today/month totals.
// Data comes from this plugin's own backend namespace: /api/plugins/pandora-ui/*.
import { ROUTES_AREA, SIDEBAR_NAV_AREA, TRANSCRIPT_DIRECTIVE_AREA, TOOL_VIEW_AREA, TURN_FOOTER_AREA, SandboxedFrame, host } from '@hermes/plugin-sdk'
import { createElement, useEffect, useState } from 'react'

const h = (tag, props, ...children) => createElement(tag, props, ...children)

let REST = null
const rest = (path) => {
  if (!REST) throw new Error('pandora-ui backend not ready')
  return REST(path)
}

function useRest(path, deps) {
  const [state, setState] = useState({ loading: true, data: null, error: null })
  useEffect(() => {
    let alive = true
    setState({ loading: true, data: null, error: null })
    Promise.resolve()
      .then(() => rest(path))
      .then((data) => alive && setState({ loading: false, data, error: null }))
      .catch((err) => alive && setState({ loading: false, data: null, error: String((err && err.message) || err) }))
    return () => {
      alive = false
    }
  }, deps)
  return state
}

const num = (v) => {
  const n = Number(v || 0)
  if (!isFinite(n)) return '0'
  if (Math.abs(n) >= 1e9) return (n / 1e9).toFixed(2) + 'B'
  if (Math.abs(n) >= 1e6) return (n / 1e6).toFixed(2) + 'M'
  if (Math.abs(n) >= 1e3) return (n / 1e3).toFixed(1) + 'K'
  return String(Math.round(n * 1000) / 1000)
}

const fmtTs = (ts) => {
  const n = Number(ts || 0)
  if (!n) return ''
  const d = new Date(n > 1e12 ? n : n * 1000)
  if (isNaN(d.getTime())) return ''
  return d.toLocaleString()
}

const usd = (v) => '$' + Number(v || 0).toFixed(Number(v || 0) >= 1 ? 2 : 4)

// Shared ledger fetch (30s cache): per-turn cost rows and the composer strip
// read the same window, so one request feeds them all.
const ledgerCache = { ts: 0, data: null, inflight: null }
function fetchLedger() {
  const now = Date.now()
  if (ledgerCache.data && now - ledgerCache.ts < 30000) return Promise.resolve(ledgerCache.data)
  if (ledgerCache.inflight) return ledgerCache.inflight
  ledgerCache.inflight = Promise.resolve()
    .then(() => rest('/ledger?days=30&limit=300'))
    .then((d) => {
      ledgerCache.data = d
      ledgerCache.ts = Date.now()
      ledgerCache.inflight = null
      return d
    })
    .catch((err) => {
      ledgerCache.inflight = null
      throw err
    })
  return ledgerCache.inflight
}

// Ledger records grouped per turn (a ReAct turn logs one record per LLM call,
// all sharing turn_id), ordered oldest-first by the group's first timestamp.
function turnGroups(data, sessionId) {
  const recs = (data && data.recent) || []
  const groups = new Map()
  for (const r of recs) {
    if (!r || (sessionId && r.session_id !== sessionId)) continue
    const key = r.turn_id || r.api_request_id || r.ts
    if (!groups.has(key)) groups.set(key, [])
    groups.get(key).push(r)
  }
  return [...groups.entries()]
    .map(([key, rs]) => {
      const t0 = Math.min(...rs.map((r) => Date.parse(r.ts || r.started_at || 0) || 0))
      return { key, recs: rs, t0 }
    })
    .sort((a, b) => a.t0 - b.t0)
}

function groupTotals(recs) {
  let inTok = 0
  let outTok = 0
  let cacheRead = 0
  let cacheWrite = 0
  let cost = 0
  let unpriced = 0
  for (const r of recs) {
    const u = r.usage || {}
    inTok += Number(r.input_tokens ?? u.input_tokens ?? 0)
    outTok += Number(r.output_tokens ?? u.output_tokens ?? 0)
    cacheRead += Number(r.cache_read_tokens ?? u.cache_read_tokens ?? 0)
    cacheWrite += Number(r.cache_write_tokens ?? u.cache_write_tokens ?? 0)
    if (r.cost_usd === null || r.cost_usd === undefined) unpriced++
    else cost += Number(r.cost_usd)
  }
  return { inTok, outTok, cacheRead, cacheWrite, cost, unpriced, calls: recs.length }
}

const S = {
  page: { padding: '12px 16px', fontSize: 13, height: '100%', overflow: 'auto', lineHeight: 1.5 },
  title: { fontSize: 16, fontWeight: 600, marginBottom: 8 },
  tabs: { display: 'flex', gap: 6, marginBottom: 10, flexWrap: 'wrap' },
  tab: (active) => ({
    padding: '3px 10px',
    borderRadius: 6,
    border: '1px solid var(--ui-border, rgba(128,128,128,0.35))',
    background: active ? 'var(--ui-accent, rgba(80,140,255,0.25))' : 'transparent',
    color: 'var(--ui-text, inherit)',
    cursor: 'pointer',
    fontSize: 12,
  }),
  cards: { display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 12 },
  card: { minWidth: 110, padding: '6px 10px', borderRadius: 8, border: '1px solid var(--ui-border, rgba(128,128,128,0.3))' },
  cardLabel: { fontSize: 11, opacity: 0.7 },
  cardValue: { fontSize: 16, fontWeight: 600 },
  table: { width: '100%', borderCollapse: 'collapse', marginBottom: 12, fontSize: 12 },
  th: { textAlign: 'left', padding: '3px 6px', borderBottom: '1px solid rgba(128,128,128,0.3)', opacity: 0.8, fontWeight: 600 },
  td: { padding: '3px 6px', borderBottom: '1px solid rgba(128,128,128,0.12)', verticalAlign: 'top' },
  barWrap: { height: 8, borderRadius: 4, background: 'rgba(128,128,128,0.25)', overflow: 'hidden', flex: 1 },
  barFill: (pct) => ({ height: '100%', width: Math.max(0, Math.min(100, pct)) + '%', background: 'var(--ui-accent, #38bdf8)' }),
  row: { display: 'flex', gap: 8, alignItems: 'center', marginBottom: 4 },
  muted: { opacity: 0.65, fontSize: 11 },
  pre: { whiteSpace: 'pre-wrap', wordBreak: 'break-word', margin: 0, fontFamily: 'ui-monospace, monospace', fontSize: 11 },
  msg: { borderBottom: '1px solid rgba(128,128,128,0.15)', padding: '4px 0' },
  select: { fontSize: 12, padding: 2, marginBottom: 8, maxWidth: '100%' },
  ask: { fontSize: 11, padding: '1px 8px', borderRadius: 6, border: '1px solid var(--ui-border, rgba(128,128,128,0.35))', background: 'transparent', color: 'inherit', cursor: 'pointer' },
}

function Cards({ items }) {
  return h(
    'div',
    { style: S.cards },
    items.map((it, i) =>
      h(
        'div',
        { key: i, style: S.card },
        h('div', { style: S.cardLabel }, it.label),
        h('div', { style: S.cardValue }, it.value),
      ),
    ),
  )
}

function Progress({ pct }) {
  return h('div', { style: S.barWrap }, h('div', { style: S.barFill(pct) }))
}

function ContextTab() {
  const { loading, data, error } = useRest('/context', [])
  if (loading) return h('div', { style: S.muted }, '加载中…')
  if (error || !data || data.available === false) {
    return h('div', { style: S.muted }, '无法读取 state.db：' + (error || (data && data.error) || 'unknown'))
  }
  const t = data.totals || {}
  return h(
    'div',
    null,
    h(Cards, {
      items: [
        { label: '会话', value: num(t.sessions) },
        { label: 'API 调用', value: num(t.api_calls) },
        { label: '输入 tokens', value: num(t.input_tokens) },
        { label: '输出 tokens', value: num(t.output_tokens) },
        { label: '缓存读 tokens', value: num(t.cache_read_tokens) },
        { label: '成本 USD', value: '$' + Number(t.cost_usd || 0).toFixed(4) },
      ],
    }),
    h('div', { style: S.tabs }, h('span', { style: S.muted }, '按模型')),
    h(
      'table',
      { style: S.table },
      h(
        'thead',
        null,
        h('tr', null, ['模型', '会话', '调用', '输入', '输出', '缓存读', '成本'].map((c, i) => h('th', { key: i, style: S.th }, c))),
      ),
      h(
        'tbody',
        null,
        (data.by_model || []).map((m, i) =>
          h(
            'tr',
            { key: i },
            h('td', { style: S.td }, m.model),
            h('td', { style: S.td }, num(m.sessions)),
            h('td', { style: S.td }, num(m.api_calls)),
            h('td', { style: S.td }, num(m.input_tokens)),
            h('td', { style: S.td }, num(m.output_tokens)),
            h('td', { style: S.td }, num(m.cache_read_tokens)),
            h('td', { style: S.td }, '$' + Number(m.cost_usd || 0).toFixed(4)),
          ),
        ),
      ),
    ),
    h('div', { style: S.tabs }, h('span', { style: S.muted }, '最近会话')),
    h(
      'table',
      { style: S.table },
      h('thead', null, h('tr', null, ['标题', '模型', '消息', 'tokens', '成本', '最后活动'].map((c, i) => h('th', { key: i, style: S.th }, c)))),
      h(
        'tbody',
        null,
        (data.sessions || []).slice(0, 20).map((s, i) =>
          h(
            'tr',
            { key: i },
            h('td', { style: S.td }, s.title || s.session_id.slice(0, 18)),
            h('td', { style: S.td }, s.model),
            h('td', { style: S.td }, num(s.messages)),
            h('td', { style: S.td }, num(s.input_tokens + s.output_tokens)),
            h('td', { style: S.td }, '$' + Number(s.cost_usd || 0).toFixed(4)),
            h('td', { style: S.td }, fmtTs(s.last_activity_at)),
          ),
        ),
      ),
    ),
  )
}

function TimelineTab() {
  const { loading, data, error } = useRest('/timeline', [])
  if (loading) return h('div', { style: S.muted }, '加载中…')
  if (error) return h('div', { style: S.muted }, '加载失败：' + error)
  const goals = (data && data.goals) || []
  const boards = (data && data.boards) || []
  return h(
    'div',
    null,
    h('div', { style: S.title }, '目标（goal + ralph）'),
    goals.length === 0 ? h('div', { style: S.muted }, '暂无目标') : null,
    goals.map((g, i) => {
      const pct = g.max_rounds ? (g.round / g.max_rounds) * 100 : 0
      return h(
        'div',
        { key: i, style: { marginBottom: 10 } },
        h(
          'div',
          { style: S.row },
          h('strong', null, g.title || g.id),
          h('span', { style: S.muted }, `[${g.status}] round ${g.round}/${g.max_rounds}`),
        ),
        h(Progress, { pct }),
        h('div', { style: S.muted }, '判据：' + (g.success_criteria || '')),
        (g.notes || []).slice(-2).map((n, j) => h('div', { key: j, style: S.muted }, n)),
      )
    }),
    h('div', { style: S.title }, '共享任务板（team_task_*）'),
    boards.length === 0 ? h('div', { style: S.muted }, '暂无任务板') : null,
    boards.map((b, i) => {
      const pct = b.total ? (b.completed / b.total) * 100 : 0
      return h(
        'div',
        { key: i, style: { marginBottom: 12 } },
        h('div', { style: S.row }, h('strong', null, b.board), h('span', { style: S.muted }, `${b.completed}/${b.total}`)),
        h(Progress, { pct }),
        (b.tasks || []).map((t, j) =>
          h(
            'div',
            { key: j, style: S.row },
            h('span', { style: S.muted }, t.id),
            h('span', null, t.subject),
            h('span', { style: S.muted }, `[${t.status}]`),
            t.owner ? h('span', { style: S.muted }, 'owner=' + t.owner) : null,
            (t.blocked_by || []).length ? h('span', { style: S.muted }, 'blocked_by=' + t.blocked_by.join(',')) : null,
          ),
        ),
      )
    }),
  )
}

function InspectorTab() {
  const list = useRest('/sessions', [])
  const [sid, setSid] = useState('')
  const insp = useRest(sid ? '/inspector?session_id=' + encodeURIComponent(sid) + '&limit=200' : '/inspector?limit=200', [sid])
  const sessions = (list.data && list.data.sessions) || []
  return h(
    'div',
    null,
    h(
      'select',
      { style: S.select, value: sid, onChange: (e) => setSid(e.target.value) },
      h('option', { value: '' }, '（最近一个会话）'),
      sessions.map((s, i) => h('option', { key: i, value: s.session_id }, (s.title || s.session_id).slice(0, 60))),
    ),
    insp.loading ? h('div', { style: S.muted }, '加载中…') : null,
    insp.error ? h('div', { style: S.muted }, '失败：' + insp.error) : null,
    insp.data
      ? h(
          'div',
          null,
          h('div', { style: S.muted }, `共 ${insp.data.total || 0} 条消息` + (insp.data.session_id ? ' · ' + insp.data.session_id.slice(0, 24) : '')),
          (insp.data.messages || []).map((m, i) =>
            h(
              'div',
              { key: i, style: S.msg },
              h(
                'div',
                { style: S.muted },
                `#${m.index} ${m.role}` + (m.tool_name ? ' · ' + m.tool_name : '') + (m.tokens ? ' · ' + m.tokens + ' tok' : '') + ' · ' + fmtTs(m.ts),
              ),
              h('pre', { style: S.pre }, m.content || ''),
            ),
          ),
        )
      : null,
  )
}

function AskButton({ ask, sessionId }) {
  if (!ask) return null
  return h(
    'button',
    {
      style: S.ask,
      onClick: (ev) => {
        if (ev && ev.stopPropagation) ev.stopPropagation()
        const sent = host.composer.submit(sessionId ?? null, String(ask))
        if (!sent) host.notify({ kind: 'warning', message: '请在对话中打开该会话的输入框再点' })
      },
    },
    '追问 →',
  )
}

function SpecView({ spec, sessionId }) {
  if (!spec || typeof spec !== 'object') return null
  const title = spec.title ? h('div', { style: { fontWeight: 600, marginBottom: 4 } }, spec.title) : null
  if (spec.type === 'table') {
    return h(
      'div',
      { style: { marginBottom: 12 } },
      title,
      h(
        'table',
        { style: S.table },
        h('thead', null, h('tr', null, (spec.columns || []).map((c, i) => h('th', { key: i, style: S.th }, String(c))))),
        h('tbody', null, (spec.rows || []).map((r, i) => h('tr', { key: i }, (r || []).map((cell, j) => h('td', { key: j, style: S.td }, String(cell)))))),
      ),
    )
  }
  if (spec.type === 'bars') {
    const items = spec.items || []
    const max = Math.max(1, ...items.map((it) => Number(it.value || 0)))
    return h(
      'div',
      { style: { marginBottom: 12 } },
      title,
      items.map((it, i) =>
        h(
          'div',
          { key: i, style: S.row },
          h('span', { style: { minWidth: 90, fontSize: 12 } }, String(it.label || '')),
          h(Progress, { pct: (Number(it.value || 0) / max) * 100 }),
          h('span', { style: S.muted }, num(it.value)),
          h(AskButton, { ask: it.ask, sessionId }),
        ),
      ),
    )
  }
  if (spec.type === 'cards') {
    return h(
      'div',
      { style: { marginBottom: 12 } },
      title,
      h(
        'div',
        { style: S.cards },
        (spec.cards || []).map((c, i) =>
          h('div', { key: i, style: S.card }, h('div', { style: S.cardLabel }, String(c.title || '')), h('div', { style: S.cardValue }, String(c.value || '')), c.hint ? h('div', { style: S.muted }, String(c.hint)) : null, h(AskButton, { ask: c.ask, sessionId })),
        ),
      ),
    )
  }
  return h('div', { style: { marginBottom: 12 } }, title, h('div', { style: S.pre }, String(spec.body || '')))
}

function GenuiTab() {
  const { loading, data, error } = useRest('/genui?limit=20', [])
  if (loading) return h('div', { style: S.muted }, '加载中…')
  if (error) return h('div', { style: S.muted }, '加载失败：' + error)
  const specs = (data && data.specs) || []
  if (!specs.length) return h('div', { style: S.muted }, '暂无 GenUI 规格。让 agent 调 genui_emit 生成一个。')
  return h(
    'div',
    null,
    specs.map((rec, i) =>
      h('div', { key: i, style: { marginBottom: 16 } }, h(SpecView, { spec: rec.spec }), h('div', { style: S.muted }, rec.ts + (rec.session_id ? ' · ' + rec.session_id.slice(0, 16) : ''))),
    ),
  )
}

function GenuiDirective({ id, sessionId }) {
  const { data } = useRest('/genui?limit=50', [])
  if (!id) return null
  const rec = ((data && data.specs) || []).find((r) => r && r.id === id)
  if (!rec) return h('div', { style: S.muted }, 'GenUI 组件：' + String(id) + '（未找到，可能已过期）')
  return h('div', { style: { padding: '6px 0' } }, h(SpecView, { spec: rec.spec, sessionId }))
}

function specFromArgs(args) {
  let a = args
  if (typeof a === 'string') {
    try {
      a = JSON.parse(a)
    } catch (e) {
      return null
    }
  }
  if (!a || typeof a !== 'object') return null
  if (a.spec && typeof a.spec === 'object') return a.spec
  if (a.type) return a
  return null
}

/** Draws the genui_emit tool call in place of the built-in tool row (area
 *  transcript.toolView): the widget sits in the chat where the call was made. */
function GenuiToolView({ args, result, sessionId }) {
  const spec = specFromArgs(args)
  if (!spec) {
    if (result === undefined || result === null) return h('div', { style: S.muted }, 'GenUI 组件生成中…')
    return h('div', { style: S.muted }, 'genui_emit（无可用 spec）')
  }
  return h('div', { style: { padding: '4px 0' } }, h(SpecView, { spec, sessionId }))
}

/** The per-turn cost line (area `transcript.turnFooter`) — dsh puts a cost
 *  entry on every turn; this draws it under the response's tail row. */
function TurnCostFooter({ sessionId, turnOrdinal }) {
  const [g, setG] = useState(null)
  useEffect(() => {
    let alive = true
    fetchLedger()
      .then((d) => {
        if (!alive) return
        const groups = turnGroups(d, sessionId || null)
        setG(groups[turnOrdinal - 1] || null)
      })
      .catch(() => alive && setG(false))
    return () => {
      alive = false
    }
  }, [sessionId, turnOrdinal])
  if (!g) return null
  const t = groupTotals(g.recs)
  const hitDen = t.inTok + t.cacheRead + t.cacheWrite
  return h(
    'div',
    {
      style: {
        padding: '1px 0 2px',
        paddingLeft: 'var(--message-text-indent, 16px)',
        fontSize: 11,
        opacity: 0.6,
        display: 'flex',
        gap: 10,
        flexWrap: 'wrap',
      },
      'data-slot': 'pandora-turn-cost',
    },
    h('span', null, `本轮 ${t.calls} 次调用`),
    h('span', null, `in ${num(t.inTok)}`),
    h('span', null, `out ${num(t.outTok)}`),
    hitDen > 0 ? h('span', null, `缓存命中 ${((t.cacheRead / hitDen) * 100).toFixed(1)}%`) : null,
    h('span', null, t.unpriced > 0 ? '成本未定价' : usd(t.cost)),
  )
}

/** The composer underside strip (dsh's composer cost entry): today + month
 *  totals at a glance, refreshed on a minute. */
function ComposerCostStrip() {
  const [d, setD] = useState(null)
  useEffect(() => {
    let alive = true
    const tick = () =>
      fetchLedger()
        .then((x) => alive && setD(x))
        .catch(() => {})
    tick()
    const timer = setInterval(tick, 60000)
    return () => {
      alive = false
      clearInterval(timer)
    }
  }, [])
  const today = (d && d.today) || {}
  const month = (d && d.month) || {}
  const unpricedToday = Number(today.requests || 0) > 0 && !Number(today.cost_usd || 0)
  return h(
    'div',
    {
      style: {
        display: 'flex',
        gap: 14,
        fontSize: 11,
        opacity: 0.65,
        padding: '2px 10px',
      },
      'data-slot': 'pandora-composer-cost',
    },
    h('span', null, `今日 ${unpricedToday ? '未定价' : usd(today.cost_usd)} · ${num(today.requests)} 次 · ${num(today.total_tokens)} tok`),
    h('span', null, `本月 ${usd(month.cost_usd)}`),
  )
}

const TABS = [
  ['context', '成本', ContextTab],
  ['timeline', '时间线', TimelineTab],
  ['inspector', '会话检查器', InspectorTab],
  ['genui', 'GenUI', GenuiTab],
]

function PandoraPage() {
  const [tab, setTab] = useState('context')
  const Active = (TABS.find((t) => t[0] === tab) || TABS[0])[2]
  return h(
    'div',
    { style: S.page },
    h('div', { style: S.title }, 'Pandora 控制台'),
    h(
      'div',
      { style: S.tabs },
      TABS.map((t) =>
        h('button', { key: t[0], type: 'button', style: S.tab(t[0] === tab), onClick: () => setTab(t[0]) }, t[1]),
      ),
    ),
    h(Active, null),
  )
}

/** The console in a sandboxed iframe (opaque origin): the page HTML is built
 *  server-side and carries its own data, so the frame needs no app storage,
 *  cookies or bridge. Falls back to the in-app React tabs if /console is down. */
function PandoraConsole() {
  const [gen, setGen] = useState(0)
  const { loading, data, error } = useRest('/console', [gen])
  // The console HTML runs in an opaque-origin frame: its price form posts the
  // payload here (window.parent.postMessage) and we save through the host's
  // authenticated rest, then re-pull the page.
  useEffect(() => {
    const onMsg = (ev) => {
      const msg = ev && ev.data
      if (!msg || msg.type !== 'pandora-prices-save' || !msg.payload) return
      Promise.resolve()
        .then(() => rest('/prices', { method: 'POST', body: JSON.stringify(msg.payload) }))
        .then(() => {
          host.notify({ kind: 'success', message: '定价已保存' })
          setGen((g) => g + 1)
        })
        .catch((err) => host.notify({ kind: 'error', message: '保存失败：' + String((err && err.message) || err) }))
    }
    window.addEventListener('message', onMsg)
    return () => window.removeEventListener('message', onMsg)
  }, [])
  if (loading) return h('div', { style: S.page }, h('div', { style: S.muted }, '加载中…'))
  if (error || !data || !data.html) return h(PandoraPage, null)
  const src = 'data:text/html;charset=utf-8,' + encodeURIComponent(data.html)
  return h(SandboxedFrame, {
    src,
    title: 'Pandora 控制台',
    style: { width: '100%', height: 'calc(100vh - 96px)', border: 'none' },
  })
}

export default {
  id: 'pandora-ui',
  name: 'Pandora Console',
  register(ctx) {
    REST = (path, opts) => ctx.rest(path, opts)
    ctx.registerMany([
      { id: 'page', area: ROUTES_AREA, data: { path: '/pandora' }, render: () => h(PandoraConsole, null) },
      { id: 'nav', area: SIDEBAR_NAV_AREA, data: { path: '/pandora', label: 'Pandora', codicon: 'dashboard' } },
      {
        id: 'genui-toolview',
        area: TOOL_VIEW_AREA,
        data: {
          tools: ['genui_emit'],
          render: (props) => h(GenuiToolView, props),
        },
      },
      {
        id: 'turn-cost',
        area: TURN_FOOTER_AREA,
        data: {
          render: (props) => h(TurnCostFooter, props),
        },
      },
      {
        id: 'composer-cost',
        area: 'composer.underside',
        render: () => h(ComposerCostStrip, null),
        data: {
          render: () => h(ComposerCostStrip, null),
        },
      },
      {
        id: 'genui-directive',
        area: TRANSCRIPT_DIRECTIVE_AREA,
        data: {
          name: 'pandora-genui',
          render: ({ attrs, sessionId }) => h(GenuiDirective, { id: attrs && attrs.id, sessionId }),
        },
      },
    ])
  },
}
