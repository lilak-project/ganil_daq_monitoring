import { useCallback, useEffect, useRef, useState } from "react"
import { Brand, Choice, Tabs, Hold, NoticeLine, Panel, Readout, Screen, Spacer, StateDot, Tag, ThemeSwitch } from "@neon"
import { RunControl, type Rcc } from "./RunControl"
import { coboBlocked, Cobos, MinicomScreen } from "./Cobos"
import { Settings } from "./Settings"
import { History } from "./History"
import { DaqLogs } from "./DaqLogs"
import { Configure } from "./Configure"
import { Configuration } from "./Configuration"
import { humanDuration, humanSize, localTime, type Attempt, type DataFile } from "./lib"

/* The shapes the backend sends. Kept minimal on purpose: this page renders the
   run status and nothing else, and a field it does not draw is a field that
   cannot go stale on it. */

type ProcessState = {
  label: string
  running: boolean
  pid: number | null
  since: string | null
}



type Status = {
  now: string
  live: Attempt | null
  rate_bytes_per_s: number | null
  attempts: number
  last_poll: string | null
  log_error: string | null
  processes: ProcessState[]
  daq_up: boolean
  acq_root: string
  container: string
  rcc: Rcc | null
}

/** Remembered per browser: a controller who chose to just watch stays watching. */
const MODE_KEY = "ganil.mode"
type Mode = "control" | "monitor"




export default function App() {
  const [status, setStatus] = useState<Status | null>(null)
  const [attempts, setAttempts] = useState<Attempt[]>([])
  /** The panels' height above the logs, dragged on the bar between them; null: their own height. */
  const topRef = useRef<HTMLDivElement>(null)
  const [topH, setTopH] = useState<number | null>(() => Number(localStorage.getItem("ganil-run-top")) || null)
  const keepTop = (h: number | null) => {
    setTopH(h)
    try {
      if (h) localStorage.setItem("ganil-run-top", String(h))
      else localStorage.removeItem("ganil-run-top")
    } catch {
      /* private window: not kept */
    }
  }
  const dragTop = (e: React.PointerEvent<HTMLDivElement>) => {
    const startY = e.clientY
    const startH = topRef.current?.getBoundingClientRect().height ?? 400
    const max = (topRef.current?.parentElement?.clientHeight ?? 900) - 160
    const bar = e.currentTarget
    bar.setPointerCapture(e.pointerId)
    let h = startH
    const move = (ev: PointerEvent) => {
      h = Math.max(120, Math.min(max, startH + ev.clientY - startY))
      setTopH(h)
    }
    const up = () => {
      bar.removeEventListener("pointermove", move)
      bar.removeEventListener("pointerup", up)
      keepTop(h)
    }
    bar.addEventListener("pointermove", move)
    bar.addEventListener("pointerup", up)
  }
  /** The logs enlarged: the panels above keep their keys and a line or two. Remembered per browser. */
  const [logsBig, setLogsBig] = useState(() => {
    try {
      return localStorage.getItem("ganil-logs-big") === "1"
    } catch {
      return false
    }
  })
  const toggleLogs = () =>
    setLogsBig((now) => {
      try {
        localStorage.setItem("ganil-logs-big", now ? "0" : "1")
      } catch {
        /* private window: not remembered */
      }
      return !now
    })
  const [orphans, setOrphans] = useState<DataFile[]>([])
  const [runDir, setRunDir] = useState("")
  const [connected, setConnected] = useState(false)
  const lastRunKey = useRef<string | null>(null)
  // One service, two modes (as minicom): who may control is the server's call
  // (/api/me, enforced on every POST); anyone who may can step down to Monitor.
  const [mayControl, setMayControl] = useState(false)
  // The oscilloscope's page (GANIL_SCOPE_URL); none set: no tab.
  const [scopeUrl, setScopeUrl] = useState("")
  const [chosen, setChosen] = useState<Mode>(() => {
    try {
      return window.localStorage.getItem(MODE_KEY) === "monitor" ? "monitor" : "control"
    } catch {
      return "control"
    }
  })
  const control = mayControl && chosen === "control"
  // The tab is in the address (#configure …), so a reload stays on it.
  const TABS = ["run", "configure", "rcc", "ecc", "cobo", "scope", "history", "settings"]
  // and in this browser's storage too: the portal reloads the frame without the address's #.
  const [tab, setTabState] = useState(() => {
    let h = window.location.hash.slice(1)
    if (!TABS.includes(h)) {
      try {
        h = localStorage.getItem("ganil-tab") ?? ""
      } catch {
        h = ""
      }
    }
    return TABS.includes(h) ? h : "run"
  })
  const setTab = (t: string) => {
    setTabState(t)
    try {
      history.replaceState(null, "", `${window.location.pathname}${window.location.search}#${t}`)
      localStorage.setItem("ganil-tab", t)
    } catch {
      /* not kept: the page stays on it until reloaded */
    }
  }
  const showSettings = control && tab === "settings"
  const showHistory = tab === "history"
  const showConfig = tab === "rcc" || tab === "ecc"
  const showConfigure = tab === "configure"
  useEffect(() => {
    const ask = () =>
      fetch("api/me")
        .then((r) => (r.ok ? r.json() : null))
        .then((me) => {
          setMayControl(!!me?.control)
          if (me) setScopeUrl(me.scope_url ?? "")
        })
        .catch(() => undefined)
    void ask()
    const timer = setInterval(ask, 30000)
    return () => clearInterval(timer)
  }, [])
  const chooseMode = (next: Mode) => {
    setChosen(next)
    try {
      window.localStorage.setItem(MODE_KEY, next)
    } catch {
      /* just not remembered */
    }
  }

  const loadRuns = useCallback(async () => {
    try {
      const answer = await fetch("api/runs?limit=500")
      if (!answer.ok) return
      const data = await answer.json()
      setAttempts(data.attempts ?? [])
      setOrphans(data.orphan_files ?? [])
      setRunDir(data.run_dir ?? "")
    } catch {
      /* The socket already tells the operator the service is unreachable;
         a second banner saying so adds nothing. */
    }
  }, [])

  useEffect(() => {
    void loadRuns()
  }, [loadRuns])

  // The live view arrives on a socket; the catalog is refetched only when the
  // run boundary moves, which is the only thing that can change it.
  useEffect(() => {
    let socket: WebSocket | null = null
    let retry: ReturnType<typeof setTimeout> | null = null
    let closed = false

    const open = () => {
      const scheme = window.location.protocol === "https:" ? "wss" : "ws"
      const base = new URL("ws/status", window.location.href)
      base.protocol = `${scheme}:`
      socket = new WebSocket(base.href)
      socket.onopen = () => setConnected(true)
      socket.onmessage = (event) => {
        const next = JSON.parse(event.data) as Status
        setStatus(next)
        const key = next.live ? `${next.live.run}@${next.live.started}` : "idle"
        if (key !== lastRunKey.current) {
          lastRunKey.current = key
          void loadRuns()
        }
      }
      socket.onclose = () => {
        setConnected(false)
        if (!closed) retry = setTimeout(open, 3000)
      }
      socket.onerror = () => socket?.close()
    }
    open()
    return () => {
      closed = true
      if (retry) clearTimeout(retry)
      socket?.close()
    }
  }, [loadRuns])

  const live = status?.live ?? null
  const rate = status?.rate_bytes_per_s ?? null

  return (
    <Screen
      top={
        <>
          {/* Monitoring is stated, not implied by missing buttons. */}
          <Brand name="GANIL DAQ" readOnly={!control} />
          {/* Settings change what is read and whom is asked: a controller's tab. */}
          <Tabs
            items={[
              { value: "run", label: "Run" },
              { value: "configure", label: "Configure" },
              { value: "rcc", label: "RCC config" },
              { value: "ecc", label: "ECC config" },
              { value: "cobo", label: "CoBo" },
              ...(scopeUrl ? [{ value: "scope", label: "Oscilloscope" }] : []),
              { value: "history", label: "History", state: attempts.length ? `${attempts.length} runs` : undefined },
              ...(control ? [{ value: "settings", label: "Settings" }] : []),
            ]}
            value={(tab === "settings" && !control) || (tab === "scope" && !scopeUrl) ? "run" : tab}
            onChange={setTab}
          />
          {/* The experiment in use, as a fact (a tag, not a tab): its whole path is in the tooltip and in Settings. */}
          <span title={status?.acq_root}>
            <Tag label="EXP">{status?.acq_root ? status.acq_root.replace(/\/acquisition\/?$/, "").split("/").pop() : "…"}</Tag>
          </span>
          <Spacer />
          {/* Every wording reserved, so the bar never shifts (rule 5). */}
          <StateDot tone={status?.daq_up ? "ok" : "alarm"} reserve={["DAQ up", "DAQ down"]}>
            {status?.daq_up ? "DAQ up" : "DAQ down"}
          </StateDot>
          <StateDot tone={connected ? "ok" : "warn"} reserve={["live", "reconnecting"]}>
            {connected ? "live" : "reconnecting"}
          </StateDot>
          {mayControl ? (
            <Choice
              small
              options={[
                { value: "control", label: "Control" },
                { value: "monitor", label: "Monitor" },
              ]}
              value={control ? "control" : "monitor"}
              onChange={chooseMode}
            />
          ) : null}
          <ThemeSwitch />
        </>
      }
    >
      {tab === "scope" && scopeUrl ? <Oscilloscope url={scopeUrl} control={control} /> : tab === "cobo" ? <><Cobos control={control} blocked={coboBlocked(status?.rcc)} /><MinicomScreen /></> : showSettings ? <Settings /> : showConfigure ? <Configure name={status?.rcc?.ecc_config?.configure ?? null} control={control} inUseChanged={!!status?.rcc?.in_use_changed} /> : showHistory ? <History attempts={attempts} orphans={orphans} runDir={runDir} /> : showConfig ? <Configuration key={tab} part={tab === "rcc" ? "rcc" : "ecc"} path={status?.rcc?.config_file ?? null} eccConfig={status?.rcc?.ecc_config ?? null} eccChoices={status?.rcc?.ecc_choices ?? []} control={control} inUseChanged={!!status?.rcc?.in_use_changed} /> : <div className={`gn-run${logsBig ? " gn-logsbig" : ""}`}>
        {/* One screen: the run now and the run control side by side, the
            runs below them taking whatever height is left. */}
        <div className="gn-top" ref={topRef} style={topH ? { height: topH, flex: "none" } : undefined}>
          {/* ── The run going now: the same box whether one is or not ─────── */}
          <Panel
            title={
              // The run's number is a fact, lit while the run is open (rule 4).
              <span className="gn-tags">
                Run now
                <Tag label="RUN" on={!!live}>{live ? live.run : "—"}</Tag>
                <Tag label="STARTED">
                  <Hold reserve={["8888-88-88 오후 88:88:88", "—"]}>{live ? localTime(live.started) : "—"}</Hold>
                </Tag>
                {logsBig ? (
                  <Tag label="ELAPSED" on={!!live}>
                    <Hold reserve={["88h 88m", "—"]}>{live ? humanDuration(live.elapsed_s) : "—"}</Hold>
                  </Tag>
                ) : null}
              </span>
            }
            actions={
              <StateDot tone={live ? "ok" : "idle"} reserve={["running", "no run"]}>
                {live ? "running" : "no run"}
              </StateDot>
            }
          >
            {/* The note is the reason the run exists, and the one part of a
                GANIL run nobody can reconstruct afterwards. */}
            <div className={`gn-note${live?.note ? "" : " faint"}`}>
              {live ? live.note || "started with no run log" : `${status?.attempts ?? 0} attempts logged — the next run's run log shows here.`}
            </div>
            {logsBig ? null : <>
            {/* The four numbers a shifter reads from across the room: big, two by two. */}
            {/* What a shifter reads from across the room: the run and how long it has gone, biggest;
                Elapsed in the accent, the one number that moves every second. */}
            <div className="gn-big">
              <Readout size="hero" label="Run" value={<Hold reserve={["8888"]}>{live ? String(live.run) : "—"}</Hold>} />
              <div className="gn-elapsed">
                <Readout size="hero" label="Elapsed" value={<Hold reserve={["88h 88m"]}>{live ? humanDuration(live.elapsed_s) : "—"}</Hold>} />
              </div>
            </div>
            <div className="gn-mid">
              <Readout label="Written" value={<Hold reserve={["888.8 GB"]}>{live ? humanSize(live.size) : "—"}</Hold>} />
              <Readout
                label="Rate"
                value={<Hold reserve={["888.8 MB/s", "measuring…"]}>{!live ? "—" : rate === null ? "measuring…" : `${humanSize(rate)}/s`}</Hold>}
              />
              <Readout label="Files" value={<Hold reserve={["888"]}>{live ? String(live.files.length) : "—"}</Hold>} />
            </div>
            {/* One line always (rule 5): a log that cannot be read, the files, or why there are none. */}
            {status?.log_error ? (
              <NoticeLine tone="alarm">{status.log_error}</NoticeLine>
            ) : (
              <div className={`gn-files${live && live.files.length === 0 ? " tone-text-warn" : ""}`} title={live?.files.map((f) => f.name).join("\n")}>
                {!live
                  ? "Run-control logs read"
                  : live.files.length > 0
                    ? live.files.map((f) => f.name).join("  ·  ")
                    : "No data file — storage is off for this run, or not written yet."}
              </div>
            )}
            </>}
          </Panel>

          {/* ── The run control and the container's processes ─────────────── */}
          <RunControl
            rcc={status?.rcc ?? null}
            control={control}
            processes={(status?.processes ?? []).map((process) => ({
              label: process.label,
              on: process.running,
              tone: process.running ? ("ok" as const) : ("alarm" as const),
              title: process.running ? `pid ${process.pid}` : "not running",
            }))}
            container={status?.container ?? "the DAQ container"}
            onOpenConfig={(which) => setTab(which)}
            compact={logsBig}
          />
        </div>

        {/* The bar between the panels and the logs: drag to share the height (kept per browser);
            a double click gives the panels their own height again. As in the xcfg tree. */}
        <div className="gn-xc-split" onPointerDown={dragTop} onDoubleClick={() => keepTop(null)} title="Drag to resize; double-click: back to the panels' own height">
          <span />
        </div>

        {/* The DAQ's own logs, a tab each (Recent runs moved to History). */}
        <DaqLogs big={logsBig} onBig={toggleLogs} />

      </div>}
    </Screen>
  )
}

function Oscilloscope({ url, control }: { url: string; control: boolean }) {
  const [session, setSession] = useState(0)
  return (
    <section className="gn-scope" aria-label="오실로스코프">
      <div className="gn-tags">
        <strong>eScope</strong>
        <span className="faint">{control ? "장비 제어 가능" : "보기 전용"} · 장비 네트워크 연결 필요</span>
        <Spacer />
        <button type="button" className="neon-theme" onClick={() => setSession((n) => n + 1)}>다시 연결</button>
        <a href={url} target="_blank" rel="noreferrer">새 탭에서 열기 ↗</a>
      </div>
      <iframe key={session} title="오실로스코프 eScope" src={url} referrerPolicy="no-referrer"
        inert={!control} tabIndex={control ? 0 : -1} />
    </section>
  )
}
