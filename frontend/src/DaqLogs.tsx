import { Fragment, useEffect, useState } from "react"
import { ZoomIn, ZoomOut } from "lucide-react"
import { Choice, Panel } from "@neon"

type Entry = {
  at: number | null
  level: string
  who: string
  text: string
  more: string
  thrown?: string
  props?: Record<string, string>
  thread?: string
  file: string
}
type Log = { key: string; label: string; files: { path: string; exists: boolean; size?: number }[]; entries: Entry[] }

const ZOOM_KEY = "ganil-main-log-zoom"
const DEFAULT_ZOOM = 110
const MIN_ZOOM = 80
const MAX_ZOOM = 180

function savedZoom() {
  try {
    const value = Number(localStorage.getItem(ZOOM_KEY))
    if (value >= MIN_ZOOM && value <= MAX_ZOOM && value % 10 === 0) return value
  } catch { /* Storage may be blocked. */ }
  return DEFAULT_ZOOM
}

const TABS = [
  { value: "main", label: "Main" },
  { value: "status", label: "Status log" },
  { value: "rcc", label: "RC server" },
  { value: "gui", label: "RC GUI" },
  { value: "ecc", label: "ECC server" },
  { value: "narval", label: "NARVAL" },
  { value: "aws", label: "AWS shell" },
  { value: "acq", label: "start_ACQ" },
]

const stamp = (at: number | null) => {
  if (at == null) return ""
  const d = new Date(at * 1000)
  const p = (n: number) => String(n).padStart(2, "0")
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}
const levelTone = (level: string) =>
  /ERROR|FATAL/.test(level) ? "tone-text-alarm" : /WARN/.test(level) ? "tone-text-warn" : level === "DEBUG" ? "faint" : undefined

/**
 * What the DAQ's windows write, one tab each: the status log the run-control
 * GUI shows (rclog.xml), the run-control server, the GUI, the ECC server's
 * tmux pane, NARVAL. One line per entry, newest first; a click opens the rest
 * (further lines, the exception, where it came from).
 */
export function DaqLogs({ big, onBig }: { big: boolean; onBig: () => void }) {
  const [tab, setTab] = useState("main")
  const [find, setFind] = useState("")
  const [zoom, setZoom] = useState(savedZoom)
  const changeZoom = (value: number) => {
    setZoom(value)
    try { localStorage.setItem(ZOOM_KEY, String(value)) } catch { /* Keep this session's setting. */ }
  }
  const main = tab === "main"
  const sources = main ? ["status", "ecc"] : [tab]

  return (
    <Panel
      fill
      title={
        <span className="gn-tags">
          <Choice small options={TABS} value={tab} onChange={setTab} />
        </span>
      }
      actions={
        <span className="gn-tags">
          {main && (
            <span className="gn-logzoom" role="group" aria-label="Main log text size">
              <button type="button" className="neon-theme" title="Zoom out" aria-label="Zoom out" disabled={zoom <= MIN_ZOOM} onClick={() => changeZoom(zoom - 10)}>
                <ZoomOut size={16} />
              </button>
              <button type="button" className="neon-theme tabular" title="Reset text size to 100%" onClick={() => changeZoom(100)}>{zoom}%</button>
              <button type="button" className="neon-theme" title="Zoom in" aria-label="Zoom in" disabled={zoom >= MAX_ZOOM} onClick={() => changeZoom(zoom + 10)}>
                <ZoomIn size={16} />
              </button>
            </span>
          )}
          <input className="neon-input gn-logfind" placeholder="find" value={find} onChange={(e) => setFind(e.currentTarget.value)} />
          <button type="button" className="neon-theme" title={big ? "Show the panels above in full" : "Give the logs most of the screen; the panels above keep their keys"} onClick={onBig}>
            {big ? "Smaller ▾" : "Larger ▴"}
          </button>
        </span>
      }
    >
      <div className={main ? "gn-logpanes split" : "gn-logpanes"}
        style={main ? { fontSize: `calc(var(--neon-fs-small) * ${zoom / 100})` } : undefined}>
        {sources.map((source) => (
          <LogPane key={source} tab={source} find={find} split={main} />
        ))}
      </div>
    </Panel>
  )
}

function LogPane({ tab, find, split }: { tab: string; find: string; split: boolean }) {
  const label = TABS.find((t) => t.value === tab)?.label
  const [log, setLog] = useState<Log | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [openIds, setOpenIds] = useState<Set<string>>(new Set())

  useEffect(() => {
    let alive = true
    const controller = new AbortController()
    const load = async () => {
      try {
        const answer = await fetch(`api/logs/${tab}?limit=500`, { signal: controller.signal })
        const data = await answer.json()
        if (!alive) return
        if (answer.ok) {
          setLog(data)
          setError(null)
        } else setError(data.detail ?? answer.statusText)
      } catch (err) {
        if (alive) setError(String(err))
      }
      // The next read waits for this one, so slow answers do not pile up.
      if (alive) id = window.setTimeout(load, 1000)
    }
    let id = 0
    void load()
    return () => {
      alive = false
      controller.abort()
      window.clearTimeout(id)
    }
  }, [tab])

  const q = find.trim().toLowerCase()
  // An entry is known by its time and text, so an open one stays open as new lines arrive. The ECC
  // writes the same line several times a second: those are numbered, oldest first (new ones come on
  // top) -- two rows with one key and React leaves old rows standing among the new.
  const times = new Map<string, number>()
  const keyed = [...(log?.entries ?? [])].reverse().map((e) => {
    const same = `${e.file}|${e.at}|${e.who}|${e.text}`
    const n = (times.get(same) ?? 0) + 1
    times.set(same, n)
    return { ...e, k: `${same}|${n}` }
  }).reverse()
  const rows = keyed
    .filter((e) => !q || `${e.level} ${e.who} ${e.text} ${e.more}`.toLowerCase().includes(q))
  const missing = (log?.files ?? []).filter((f) => !f.exists)
  const toggle = (k: string) => {
    const next = new Set(openIds)
    if (next.has(k)) next.delete(k)
    else next.add(k)
    setOpenIds(next)
  }

  return (
    <section className="gn-logpane" aria-label={label}>
      <div className="gn-logfiles faint" title={(log?.files ?? []).map((f) => f.path).join("\n")}>
        {split && <strong>{label}</strong>}
        {error ? <span className="tone-text-alarm">{error}</span> : log ? log.files.map((f) => f.path).join(" · ") : "reading…"}
        {missing.length ? <span className="tone-text-warn"> · not found: {missing.map((f) => f.path.split("/").pop()).join(", ")}</span> : null}
      </div>
      <div className="gn-runs">
        <table className="gn-recent gn-log">
          <tbody>
            {rows.map((e) => {
              const k = e.k
              const has = !!(e.more || e.thrown || (e.props && Object.keys(e.props).length))
              const isOpen = openIds.has(k)
              return (
                <Fragment key={k}>
                  <tr className={has ? "gn-click" : undefined} onClick={() => has && toggle(k)}>
                    <td className="tabular faint">{stamp(e.at)}</td>
                    <td className={levelTone(e.level)}>{e.level}</td>
                    <td className="faint gn-logwho" title={e.who}>{e.who}</td>
                    <td className="gn-recent-note" title={e.text}>
                      <span className="faint gn-caret">{has ? (isOpen ? "▾ " : "▸ ") : "  "}</span>
                      {e.text}
                    </td>
                  </tr>
                  {isOpen ? (
                    <tr className="gn-detail">
                      <td colSpan={4}>
                        <pre className="gn-logmore">
                          {[e.text, e.more, e.thrown ? `\n${e.thrown}` : "",
                            e.props ? Object.entries(e.props).map(([n, v]) => `${n} = ${v}`).join("\n") : "",
                            e.thread ? `thread = ${e.thread}` : "", `file = ${e.file}`]
                            .filter(Boolean)
                            .join("\n")}
                        </pre>
                      </td>
                    </tr>
                  ) : null}
                </Fragment>
              )
            })}
          </tbody>
        </table>
        {log && !rows.length ? <div className="faint">{q ? "nothing matches" : "no entries"}</div> : null}
      </div>
    </section>
  )
}
