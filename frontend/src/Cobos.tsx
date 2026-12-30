import { useCallback, useEffect, useRef, useState } from "react"
import { Checkbox } from "@mantine/core"
import { Command, NoticeLine, Panel, StateDot } from "@neon"

import type { Rcc } from "./RunControl"

type Board = { slot: number; fru: number; addr: string; name: string; state: string; state_text: string; busy: string | null; checked: boolean }
const ALL = -1
const PICKED = -2

type Mch = { enabled: boolean; url?: string; boards: Board[]; error: string | null }

/** Why no CoBo may be switched off: the server's word (rcc.cobo_blocked); from a service
 *  older than this page, its old rule (the whole DAQ broken up). */
export function coboBlocked(rcc: Rcc | null | undefined): string | null {
  if (!rcc) return "the run control has not answered yet"
  if (rcc.cobo_blocked !== undefined) return rcc.cobo_blocked
  return [0, 1].includes(rcc.state?.code ?? -1) ? null : "the DAQ is not broken up"
}

/**
 * The CoBo boards in the crate, as the MicroTCA MCH lists them, and -- in
 * Control -- a Reboot for each, or for those ticked, together: the MCH switches the board off (M1) and on
 * again (M4), as its FRU Hotswap page does. Only with the ECC broken
 * up, alone or with the whole DAQ (the server refuses it too). Hidden when no MCH is set for this service.
 */
export function Cobos({ control, blocked }: { control: boolean; blocked: string | null }) {
  const [mch, setMch] = useState<Mch | null>(null)
  const [said, setSaid] = useState<{ ok: boolean; text: string } | null>(null)
  const [busy, setBusy] = useState<number | null>(null)
  const [ticked, setTicked] = useState<number[]>([])

  const load = useCallback(() => {
    fetch("api/mch")
      .then((r) => (r.ok ? r.json() : null))
      .then((m) => m && setMch(m))
      .catch(() => undefined)
  }, [])
  useEffect(() => {
    load()
    const timer = setInterval(load, 5000)
    return () => clearInterval(timer)
  }, [load])

  if (!mch) return <Panel title="CoBo boards"><div className="faint">asking the MCH…</div></Panel>
  if (!mch.enabled) return <Panel title="CoBo boards"><div className="faint">No MCH is set for this service (GANIL_MCH_URL).</div></Panel>

  const picked = mch.boards.filter((b) => b.checked && ticked.includes(b.slot))
  const names = (list: Board[]) => list.map((b) => b.name).join(", ")
  type Kind = "reboot" | "on" | "off"
  const WORD: Record<Kind, string> = { reboot: "switching off and on", on: "Activate", off: "Deactivate" }

  /** One board, those ticked (a list; reboot only), or every board (b null). Reboot = all off, then all on; on/off = only that half. */
  const act = async (kind: Kind, b: Board | Board[] | null) => {
    const many = Array.isArray(b)
    setBusy(many ? PICKED : b ? b.slot : ALL)
    setSaid({ ok: true, text: `${many ? names(b) : b ? b.name : "Every CoBo"}: ${WORD[kind]} at the MCH…` })
    const [url, body] = kind === "reboot"
      ? [b ? "api/mch/reboot" : "api/mch/reboot-all", many ? { slots: b.map((x) => x.slot) } : b ? { slot: b.slot } : {}]
      : ["api/mch/switch", { on: kind === "on", ...(b && !many ? { slot: b.slot } : { all: true }) }]
    try {
      const answer = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
      const data = await answer.json().catch(() => ({}))
      if (many && answer.ok && data.ok) setTicked([])
      setSaid(answer.ok ? { ok: !!data.ok, text: data.reply ?? "done" } : { ok: false, text: data.detail ?? answer.statusText })
    } catch (err) {
      setSaid({ ok: false, text: String(err) })
    } finally {
      setBusy(null)
      load()
    }
  }

  /** The three keys for one board or for all. Off and Reboot need the ECC broken up; On may go any time. */
  const keys = (b: Board | null) => {
    const name = b ? b.name : `all ${mch.boards.length}`
    const idle = busy === null && (b ? b.checked : mch.boards.length > 0 && mch.boards.every((x) => x.checked))
    const mine = busy === (b ? b.slot : ALL)
    return (
      <span className="gn-tags">
        <Command small disabled={!idle} confirm={`Activate ${name}?`} onRun={() => void act("on", b)}>On</Command>
        <Command small danger disabled={!!blocked || !idle} confirm={`Deactivate ${name}?`} onRun={() => void act("off", b)}>Off</Command>
        <Command small danger disabled={!!blocked || !idle} confirm={`Reboot ${name}?`} onRun={() => void act("reboot", b)}>
          {mine ? "working…" : b ? "Reboot" : "Reboot all"}
        </Command>
      </span>
    )
  }

  return (
    <Panel
      title="CoBo boards"
      actions={
        <span className="gn-tags">
          <span className="faint" title="the MicroTCA shelf manager">{mch.url}</span>
          {control ? (
            // A new choice is a new key, so a press armed for the old one does not reboot the new.
            <Command key={picked.map((b) => b.slot).join()} small danger disabled={!!blocked || busy !== null || !picked.length}
              confirm={`Reboot these ${picked.length}?`} onRun={() => void act("reboot", picked)}>
              {busy === PICKED ? "working…" : `Reboot selected (${picked.length})`}
            </Command>
          ) : null}
          {control ? <span className="faint">all:</span> : null}
          {control ? keys(null) : null}
        </span>
      }
    >
      {mch.error ? <NoticeLine tone="alarm">{mch.error}</NoticeLine> : null}
      <table className="gn-recent">
        <tbody>
          {mch.boards.map((b) => (
            <tr key={b.slot}>
              <td>
                <span className="gn-tags gn-cobo-pick">
                  {control ? (
                    <Checkbox aria-label={`select ${b.name} to reboot it with others`} disabled={busy !== null || !b.checked} checked={ticked.includes(b.slot)}
                      onChange={() => setTicked((t) => (t.includes(b.slot) ? t.filter((s) => s !== b.slot) : [...t, b.slot]))} />
                  ) : null}
                  {control ? <NameField board={b} onSaved={setMch} /> : <b>{b.name}</b>}
                </span>
              </td>
              <td className="faint tabular">AMC{String(b.slot).padStart(2, "0")} · {b.addr} FRU {b.fru}</td>
              <td>
                <StateDot tone={b.state === "M4" ? "ok" : b.state === "M1" ? "alarm" : "warn"} reserve={["M4 Active", "M1 Inactive", "M3 Activation in Progress"]}>
                  {b.busy ?? `${b.state} ${b.state_text}`}
                </StateDot>
              </td>
              {control ? (
                <td style={{ textAlign: "right" }}>{keys(b)}</td>
              ) : null}
            </tr>
          ))}
        </tbody>
      </table>
      {control && blocked ? <div className="faint">Off and Reboot wait: {blocked}. Stop and ECC breakup first (On still works).</div> : null}
      {said ? <NoticeLine tone={said.ok ? null : "warn"}>{said.text}</NoticeLine> : null}
    </Panel>
  )
}

/** The board's name as the DAQ calls it (CoBo[0], ...), typed in place; Enter or leaving the field saves,
 *  empty goes back to AMCnn. Kept by the service (cobo_names.json); nothing reaches the MCH. */
function NameField({ board, onSaved }: { board: Board; onSaved: (m: Mch) => void }) {
  const [text, setText] = useState(board.name)
  useEffect(() => setText(board.name), [board.name])
  const save = async () => {
    if (text.trim() === board.name) return
    const answer = await fetch("api/mch/name", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ slot: board.slot, name: text }) })
    if (answer.ok) onSaved(await answer.json())
    else setText(board.name)
  }
  return (
    <input
      className="neon-input gn-cobo-name"
      value={text}
      aria-label={`name of AMC${String(board.slot).padStart(2, "0")}`}
      title="the name the DAQ calls this board; empty: AMCnn"
      onChange={(e) => setText(e.target.value)}
      onBlur={() => void save()}
      onKeyDown={(e) => { if (e.key === "Enter") (e.target as HTMLInputElement).blur(); if (e.key === "Escape") setText(board.name) }}
    />
  )
}

/**
 * The minicom service's All tab (every CoBo console as a tile), framed as it is:
 * minicom draws it (`?embed=all`), so the two never drift apart. Only under the
 * portal, where minicom is the sibling service at /p/minicom/; watching only.
 */
export function MinicomAll() {
  const base = (window as unknown as { __PORTAL_BASE__?: string }).__PORTAL_BASE__
  const frame = useRef<HTMLIFrameElement>(null)
  const [height, setHeight] = useState(480)
  useEffect(() => {
    // Same origin: follow the page's own height, so the tab scrolls as one.
    const timer = setInterval(() => {
      const body = frame.current?.contentDocument?.body
      if (body && body.scrollHeight > 0) setHeight(body.scrollHeight + 8)
    }, 1000)
    return () => clearInterval(timer)
  }, [])
  if (!base) return null
  const src = base.replace(/[^/]+\/?$/, "") + "minicom/?embed=all"
  return (
    <Panel title="CoBo consoles" actions={<a className="faint" href={src.replace("?embed=all", "")} target="_blank" rel="noreferrer">open minicom ↗</a>}>
      <iframe ref={frame} className="gn-minicom" src={src} title="minicom: every CoBo console" style={{ height }} />
    </Panel>
  )
}
