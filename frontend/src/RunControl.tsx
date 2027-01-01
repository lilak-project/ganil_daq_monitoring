import { useEffect, useState } from "react"
import { Command, Flags, Hold, NoticeLine, Panel, StateDot, Tag, type Tone } from "@neon"
import { humanSize } from "./lib"

/* What /api/status carries under `rcc`: the run control's state, asked over SOAP. */
export type RccState = { code: number; name: string; transition: number; error: number }
export type Rcc = {
  ecc_reboot?: string
  reachable: boolean
  error: string | null
  at: number | null
  experiment?: string
  config_file?: string
  /** The ECC configuration selected: {describe, prepare, configure}. */
  ecc_config?: Record<string, string>
  /** The ECC configuration sets on offer. */
  ecc_choices?: Record<string, string>[]
  state?: RccState
  monitoring?: boolean
  run_number?: number | null
  storage?: "on" | "off" | "mixed" | null
  /** Where the storages write: this machine's disk or the NAS (null: not known, or no NAS is set). */
  storage_place?: "local" | "nas" | "mixed" | null
  /** The NAS folder set in Settings, and whether it can be written to now. Null: none is set. */
  nas?: { dir: string; ok: boolean; error: string | null; free: number | null } | null
  /** Why the storages cannot be moved there now (null: they can). */
  place_blocked?: Record<"local" | "nas", string | null> | null
  equipment?: { name: string; type: string; state: RccState; storage_on?: boolean }[]
  /** For every command, why it cannot be sent now (null: it can) -- the server's
   *  interlock (rcc.gates), which refuses the same commands with 409. */
  blocked?: Record<string, string | null>
  /** Why a CoBo may not be switched off or rebooted now (null: it may -- the ECC is broken up). */
  cobo_blocked?: string | null
  /** The note waiting for the next run, however that run is started. */
  next_note?: { note: string; who: string; at: number } | null
  /** Files of the ECC set in use saved while it is initialized: not applied until the next Init. */
  in_use_changed?: { files: Record<string, { backup: string }>; at: number; who: string } | null
  /** The latest run's note (GUI or this page), for "Previous note". */
  last_note?: string
  /** A timed run: seconds left; next_in when the next run starts on its own (API only for now). */
  timed?: { seconds: number; remaining?: number; next_in?: number; repeat?: { gap: number; count: number | null } | null } | null
}

const clock = (s: number) => {
  const t = Math.max(0, Math.round(s))
  const h = Math.floor(t / 3600)
  const mm = String(Math.floor((t % 3600) / 60)).padStart(2, "0")
  const ss = String(t % 60).padStart(2, "0")
  return h ? `${h}:${mm}:${ss}` : `${mm}:${ss}`
}

const READY = 2
const RUNNING = 3

function tone(state?: RccState): Tone {
  if (!state) return "idle"
  if (state.error || state.code === 5) return "alarm"
  if (state.transition || state.code === 7 || state.code === 6) return "warn"
  return state.code === RUNNING || state.code === READY ? "ok" : "idle"
}

/**
 * The run control's state, and -- for a controller -- its commands. Which
 * ones can be pressed is the server's interlock (rcc.gates: broken up → Init
 * only; the ECC or NARVAL alone broken up → that one's init; initialized → Breakup, ECC
 * breakup, storage, Start; a run going → Stop only); a key it refuses is
 * drawn but off, its reason on the tooltip and, for the run's own key, in the
 * line under the keys. The server refuses the same commands (409), so the
 * interlock holds for a stale page too.
 */
export function RunControl({
  rcc,
  control,
  processes,
  container,
  onOpenConfig,
  compact,
}: {
  rcc: Rcc | null
  control: boolean
  /** The DAQ's processes as the host sees them, drawn under the equipment. */
  processes: { label: string; on: boolean; tone: Tone; title: string }[]
  container: string
  /** Opens a configuration tab: the RCC's (.rcc.xml) or the ECC's (.xcfg). */
  onOpenConfig: (which: "rcc" | "ecc") => void
  /** Logs enlarged: the keys, the note and one line of answer only. */
  compact?: boolean
}) {
  const [pending, setPending] = useState<string | null>(null)
  /** The whole Init / Breakup locked by default (this browser remembers); the ECC keys never are. */
  const [wholeLocked, setLocked] = useState(() => localStorage.getItem("ganil-whole-unlocked") !== "1")
  const setWholeLocked = (locked: boolean) => {
    localStorage.setItem("ganil-whole-unlocked", locked ? "0" : "1")
    setLocked(locked)
  }
  const [said, setSaid] = useState<{ ok: boolean; text: string } | null>(null)
  /** The note being typed: sent with the next Start pressed here, then cleared. */
  const [note, setNote] = useState("")
  /** Run length in minutes: empty is a run with no end. */
  const [minutes, setMinutes] = useState("")
  const state = rcc?.reachable ? rcc.state : undefined
  // The time left, counted down here between status updates.
  const remaining = rcc?.timed?.remaining
  const [left, setLeft] = useState<number | null>(null)
  useEffect(() => {
    if (remaining == null) return setLeft(null)
    const from = Date.now()
    setLeft(remaining)
    const id = window.setInterval(() => setLeft(remaining - (Date.now() - from) / 1000), 1000)
    return () => window.clearInterval(id)
  }, [remaining])
  const call = async (what: string, url: string, method: string, body?: object) => {
    setPending(what)
    try {
      const answer = await fetch(url, { method, headers: { "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined })
      const data = await answer.json().catch(() => ({}))
      if (!answer.ok) setSaid({ ok: false, text: `${what}: ${data.detail ?? answer.statusText}` })
      return answer.ok ? data : null
    } catch (err) {
      setSaid({ ok: false, text: `${what}: ${String(err)}` })
      return null
    } finally {
      setPending(null)
    }
  }
  const mins = Number(minutes)
  const timedOk = minutes.trim() !== "" && Number.isFinite(mins) && mins > 0
  const startTimed = async () => {
    const data = await call("start", "api/timed", "POST", { seconds: mins * 60, note: note.trim() })
    if (data) {
      if (data.ok) setNote("")
      setSaid({ ok: !!data.ok, text: `start: ${data.reply} · stops in ${clock(mins * 60)}` })
    }
  }
  const setLeftTo = async (seconds: number) => {
    if (await call("timer", "api/timed", "PUT", { seconds })) setSaid({ ok: true, text: seconds > 0 ? `timer: stops in ${clock(seconds)}` : "timer: stopping now" })
  }
  const saveNote = async (text: string) => {
    setPending("note")
    try {
      const answer = await fetch("api/rcc/next-note", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ note: text }),
      })
      const data = await answer.json().catch(() => ({}))
      setSaid(answer.ok ? { ok: true, text: text ? "run log saved for the next run" : "run log withdrawn" } : { ok: false, text: `run log: ${data.detail ?? answer.statusText}` })
    } catch (err) {
      setSaid({ ok: false, text: `run log: ${String(err)}` })
    } finally {
      setPending(null)
    }
  }

  /** What changed in the ECC configuration since the last run, added to the run log being typed. */
  const addChanges = async () => {
    const data = await call("config changes", "api/rcc/config-changes", "GET")
    if (!data) return
    if (data.run == null) return setSaid({ ok: false, text: "config changes: no run's configuration is kept yet — works after the next run" })
    if (!data.text) return setSaid({ ok: true, text: `config changes: none since run ${data.run}` })
    setNote((now) => (now.includes(data.text) ? now : [now.trim(), data.text].filter(Boolean).join(" · ").slice(0, 2000)))
    setSaid(data.pending
      ? { ok: false, text: "config changes added, but not applied yet: ECC breakup, then ECC init" }
      : { ok: true, text: `config changes added (${data.count})` })
  }

  const send = async (verb: string) => {
    if (verb === "init" || verb === "breakup") setWholeLocked(true)   // one press, then locked again
    setPending(verb)
    try {
      const answer = await fetch(`api/rcc/${verb}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        // A note still in the box goes with Start (and is kept for this run).
        body: JSON.stringify(verb === "start" && note.trim() ? { note } : {}),
      })
      const data = await answer.json().catch(() => ({}))
      if (verb === "start" && data.ok) setNote("")
      setSaid(answer.ok ? { ok: !!data.ok, text: `${verb}: ${data.reply}` } : { ok: false, text: `${verb}: ${data.detail ?? answer.statusText}` })
    } catch (err) {
      setSaid({ ok: false, text: `${verb}: ${String(err)}` })
    } finally {
      setPending(null)
    }
  }
  const why = (verb: string): string | null => {
    if (!rcc?.blocked) return "the run control has not answered yet"
    // A command this page knows and the service does not: the service is older than the page.
    return verb in rcc.blocked ? rcc.blocked[verb] : "restart this service to use it"
  }
  const allowed = (verb: string) => why(verb) === null
  const key = (verb: string, label: string, extra: { primary?: boolean; danger?: boolean } = {}) => (
    <span title={why(verb) ?? undefined}>
      <Command small {...extra} disabled={!!pending || !allowed(verb)} onRun={() => void send(verb)}>
        {pending === verb ? "…" : label}
      </Command>
    </span>
  )
  /** Where the next runs are written: lit where they go now, pressed to move every storage there. */
  const placeKey = (to: "local" | "nas", label: string) => {
    const here = rcc?.storage_place === to
    const no = rcc?.place_blocked?.[to] ?? null
    return (
      <span title={no ?? (to === "nas" ? `write the next runs to ${rcc?.nas?.dir}` : "write the next runs to this machine's disk")}>
        <Command small on={here} disabled={!!pending || no !== null} onRun={async () => {
          const data = await call(label, "api/storage-place", "POST", { to })
          if (data) setSaid({ ok: true, text: data.reply })
        }}>
          {pending === label ? "…" : label}
        </Command>
      </span>
    )
  }
  const lockedKey = (label: string) => (
    <span title="locked: slide the lock to use the whole DAQ's Init / Breakup">
      <Command small disabled onRun={() => undefined}>
        <svg className="gn-padlock" viewBox="0 0 16 16" width="13" height="13" aria-hidden="true">
          <rect x="3" y="7" width="10" height="7" fill="currentColor" />
          <path d="M5 7V5a3 3 0 0 1 6 0v2" fill="none" stroke="currentColor" strokeWidth="1.6" />
        </svg>
        {label}
      </Command>
    </span>
  )
  /** The run's own key: Stop while a run goes, else Start. */
  const runWhy = state?.code === RUNNING || state?.code === 4 ? why("stop") : why("start")

  return (
    <Panel
      title={
        <span className="gn-tags">
          Run control
          <Tag full label="RUN">{rcc?.run_number ?? "—"}</Tag>
          <Tag full label="STORAGE" on={rcc?.storage === "on"}>
            <Hold reserve={["mixed"]}>{rcc?.storage ?? "—"}</Hold>
          </Tag>
          {rcc?.nas ? (
            <Tag full label="TO" on={rcc.storage_place === "nas"}>
              <Hold reserve={["mixed", "disk"]}>{rcc.storage_place ? { local: "disk", nas: "NAS", mixed: "mixed" }[rcc.storage_place] : "—"}</Hold>
            </Tag>
          ) : null}
        </span>
      }
      actions={
        <StateDot tone={tone(state)} reserve={["unreachable", "in transition", "NOMONITORING"]}>
          {!rcc?.reachable ? "unreachable" : state?.transition ? "in transition" : state?.name}
        </StateDot>
      }
    >
      {/* The state: the whole, and NARVAL and the ECC each inside it -- an Init can leave one
          behind while the whole says IDLE (2026-12-14). */}
      <div className="gn-state">
        {state?.code === READY && !state.transition && !state.error ? null : (
          <span className={`gn-state-part${state?.code === RUNNING ? " on" : ""}`}>
            <span className="neon-fixed-label">STATE</span>
            <b><Hold reserve={["NOMONITORING", "—"]}>{state ? state.name : "—"}</Hold></b>
          </span>
        )}
        {(["narval", "eccore"] as const).map((type) => {
          const part = rcc?.equipment?.find((e) => e.type === type || (type === "eccore" && e.type === "ecc"))
          const up = !!part && part.state.code >= READY && part.state.code <= 4
          return (
            <span key={type} className={`gn-state-part${up ? " on" : ""}`}>
              <span className="neon-fixed-label">{type === "narval" ? "NARVAL" : "ECC"}</span>
              <b><Hold reserve={["NOMONITORING", "—"]}>{part ? part.state.name : "—"}</Hold></b>
            </span>
          )
        })}
      </div>
      {/* In the order a run is taken: its run log, then the run and storage, then setting up
          (the whole DAQ behind a lock against a slip, the ECC alone, NARVAL alone). The run log
          goes with the next Start pressed here, and the box empties. */}
      {control ? (
        <span className="gn-noterow">
          <input
            className="neon-input gn-note-input"
            placeholder="Run log for the next run — goes with Start"
            value={note}
            maxLength={2000}
            onChange={(e) => setNote(e.currentTarget.value)}
          />
          <span title={rcc?.last_note || "no run has a run log yet"}>
            <Command small disabled={!rcc?.last_note || !!pending} onRun={() => setNote(rcc?.last_note ?? "")}>
              Previous run log
            </Command>
          </span>
          <span title="Adds the ECC values changed since the last run, e.g. CoBo[5] multiplicityLevel 2 -> 4">
            <Command small disabled={!!pending} onRun={() => void addChanges()}>
              {pending === "config changes" ? "…" : "Config changes"}
            </Command>
          </span>
        </span>
      ) : null}
      {control ? (
        <div className="gn-keys">
          <span className="gn-first">
            <span className="gn-pair">
              {timedOk ? (
                <span title={why("start") ?? undefined}>
                  <Command small primary disabled={!!pending || !allowed("start")} onRun={() => void startTimed()}>
                    {pending === "start" ? "…" : "Start timed"}
                  </Command>
                </span>
              ) : (
                key("start", "Start run", { primary: true })
              )}
              {key("stop", "Stop run", { danger: true })}
            </span>
          </span>
          <span className="gn-pair">
            {key("storage-on", "Storage on")}
            {key("storage-off", "Storage off")}
          </span>
          {rcc?.nas ? (
            <span className="gn-pair">
              {placeKey("local", "Write to disk")}
              {placeKey("nas", "Write to NAS")}
            </span>
          ) : null}
          <span className="gn-break" />
          {/* The whole DAQ's pair and its lock as one group: on a narrow screen the lock goes under Init. */}
          <span className="gn-first">
            <span className="gn-pair">
              {wholeLocked ? lockedKey("Whole init") : key("init", "Whole init")}
              {wholeLocked ? lockedKey("Whole breakup") : key("breakup", "Whole breakup")}
            </span>
            <button
              type="button"
              role="switch"
              aria-checked={!wholeLocked}
              aria-label="Init and Breakup of the whole DAQ"
              className={`gn-lock${wholeLocked ? " locked" : ""}`}
              title={wholeLocked ? "Init and Breakup (the whole DAQ) are locked: slide to unlock" : "unlocked for one Init or Breakup; slide to lock again"}
              onClick={() => setWholeLocked(!wholeLocked)}
            >
              <span className="gn-lock-track"><span className="gn-lock-knob" /></span>
              <span className="gn-lock-word">
                <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
                  <rect x="3" y="7" width="10" height="7" fill="currentColor" />
                  <path d={wholeLocked ? "M5 7V5a3 3 0 0 1 6 0v2" : "M5 7V5a3 3 0 0 1 6 0"} fill="none" stroke="currentColor" strokeWidth="1.6"
                        transform={wholeLocked ? undefined : "translate(3 -1)"} />
                </svg>
              </span>
            </button>
          </span>
          <span className="gn-pair">
            {key("ecc-init", "ECC init")}
            {key("ecc-breakup", "ECC breakup")}
            {rcc?.ecc_reboot ? <Command small disabled onRun={() => {}}>{rcc.ecc_reboot}</Command>
              : key("ecc-reboot", "ECC Reboot")}
          </span>
          <span className="gn-pair">
            {key("narval-init", "NARVAL init")}
            {key("narval-breakup", "NARVAL breakup")}
          </span>
        </div>
      ) : null}
      {/* The configuration in use changed on disk: the ECC still runs with the old one. */}
      {rcc?.in_use_changed ? <InUseChanged control={control} /> : null}
      {/* Written to the NAS: said in words for as long as it is so. */}
      {rcc?.nas && (rcc.storage_place === "nas" || rcc.storage_place === "mixed") ? (
        <span className="gn-noterow tone-text-warn">
          {rcc.storage_place === "mixed"
            ? "The storages write to different places: pick Write to disk or Write to NAS"
            : `Runs go straight to the NAS (${rcc.nas.free == null ? "?" : humanSize(rcc.nas.free)} free): if it stops during a run, that run is lost`}
          {rcc.nas.error ? ` · ${rcc.nas.error}` : ""}
        </span>
      ) : null}
      {/* Why the run cannot start (or stop) now: one fixed line, empty when it can (rule 5). */}
      {control ? (
        <span className="gn-why tone-text-warn" title={runWhy ?? undefined}>
          {runWhy ? `Run: ${runWhy}` : ""}
        </span>
      ) : null}
      {/* Run length: empty runs until Stop. While a timed run goes, the time left
          can be set again, longer or shorter; Stop still stops at once (and drops the timer). */}
      {control ? (
        <span className="gn-noterow">
          <input
            className="neon-input gn-minutes"
            inputMode="decimal"
            placeholder="min"
            title="Run length in minutes; empty: until Stop"
            value={minutes}
            onChange={(e) => setMinutes(e.currentTarget.value)}
          />
          {left != null ? (
            <>
              <span className="tabular">
                Stops in <b>{clock(left)}</b>
              </span>
              <Command small disabled={!!pending} onRun={() => void setLeftTo(left + 600)}>
                +10 min
              </Command>
              <Command small disabled={!!pending || left <= 600} onRun={() => void setLeftTo(left - 600)}>
                −10 min
              </Command>
              <Command small disabled={!!pending || !timedOk} onRun={() => void setLeftTo(mins * 60)}>
                Set left
              </Command>
              <Command small disabled={!!pending} onRun={async () => (await call("timer", "api/timed", "DELETE")) && setSaid({ ok: true, text: "timer cancelled; the run goes on" })}>
                Cancel timer
              </Command>
            </>
          ) : (
            <span className="faint">{timedOk ? `the next start stops itself after ${clock(mins * 60)}` : "minutes; empty: the run goes until Stop"}</span>
          )}
        </span>
      ) : left != null ? (
        <span className="tabular">Stops in {clock(left)}</span>
      ) : null}
      {/* The configuration loaded; the Configuration tab lays it out. */}
      {compact ? null : <>
      <button type="button" className="gn-config" title="Open in the RCC config tab" onClick={() => onOpenConfig("rcc")} disabled={!rcc?.config_file}>
        <span className="faint">configuration </span>
        {rcc?.config_file ? rcc.config_file.split("/").pop() : "—"}
        <span className="faint">{rcc?.config_file ? `  ${rcc.config_file.slice(0, rcc.config_file.lastIndexOf("/") + 1)}` : ""}</span>
      </button>
      <button type="button" className="gn-config" title="Open in the ECC config tab" onClick={() => onOpenConfig("ecc")} disabled={!rcc?.ecc_config?.configure}>
        <span className="faint">ECC </span>
        {rcc?.ecc_config?.configure ? `configure-${rcc.ecc_config.configure}.xcfg` : "—"}
        <span className="faint">{rcc?.ecc_config?.describe ? `  · describe-${rcc.ecc_config.describe}.xcfg` : ""}</span>
      </button>
      </>}
      <div className="gn-stack gn-tight">
        {/* One line always (rule 5): unreachable, the last command's answer, or what the state allows. */}
        <NoticeLine tone={!rcc?.reachable ? "alarm" : said && !said.ok ? "warn" : null}>
          {!rcc?.reachable
            ? rcc?.error ?? "run control not asked yet"
            : said
              ? said.text
              : `${rcc.experiment ?? ""} · monitoring ${rcc.monitoring ? "on" : "off"}${state?.transition ? " · in transition" : ""}${state?.error ? ` · error ${state.error}` : ""}`}
        </NoticeLine>
        {/* A note left for the next run through the API (PUT api/rcc/next-note): shown only while one waits. */}
        {rcc?.next_note && !compact ? (
          <span className="gn-nextnote" title={`by ${rcc.next_note.who}`}>
            next run's run log: <b>{rcc.next_note.note}</b>
            {control ? (
              <button type="button" className="gn-linkbtn" onClick={() => void saveNote("")}>
                withdraw
              </button>
            ) : null}
          </span>
        ) : null}
        {/* A storage actor that is not writing is yellow, in words too: a run
            taken with storage off keeps nothing, and that is worth seeing. */}
        {compact ? null : <>
        <ul className="neon-flags">
          {(rcc?.equipment ?? []).map((item) => {
            const off = item.type === "storage" && !item.storage_on
            const live = item.state.code !== 0
            return (
              <li
                key={item.name}
                title={`${item.type} · ${item.state.name}${item.type === "storage" ? ` · storage ${item.storage_on ? "on" : "off"}` : ""}`}
                className={off ? "gn-sun" : live ? `tone-text-${tone(item.state)}` : "faint"}
              >
                <span className={`neon-flag-mark${live ? " on" : ""}`} />
                {item.type === "storage" ? `${item.name} · ${item.storage_on ? "rec" : "off"}` : item.name}
              </li>
            )
          })}
        </ul>
        <div className="gn-sub" title={`Processes in ${container}, read from the host's /proc`}>
          Processes in {container}
        </div>
        <Flags items={processes} />
        </>}
      </div>
    </Panel>
  )
}

/** "Configuration changed · Init to apply", and a key putting back the files in use. Shared with the Configuration tab. */
export function InUseChanged({ control }: { control: boolean }) {
  const [said, setSaid] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const revert = async () => {
    setBusy(true)
    try {
      const answer = await fetch("api/xcfg/revert", { method: "POST" })
      const data = await answer.json().catch(() => ({}))
      setSaid(answer.ok ? null : `revert: ${data.detail ?? answer.statusText}`)
    } catch (err) {
      setSaid(`revert: ${String(err)}`)
    } finally {
      setBusy(false)
    }
  }
  return (
    <span className="gn-noterow tone-text-warn gn-inuse">
      {said ?? "ECC configuration changed · Init to apply"}
      {control ? (
        <Command small disabled={busy} onRun={() => void revert()}>
          {busy ? "…" : "Revert to in-use"}
        </Command>
      ) : null}
    </span>
  )
}
