import { useCallback, useEffect, useState } from "react"
import { Command, NoticeLine, Panel, StateDot } from "@neon"

type Board = { slot: number; fru: number; addr: string; name: string; state: string; state_text: string; busy: string | null; checked: boolean }
const ALL = -1

type Mch = { enabled: boolean; url?: string; boards: Board[]; error: string | null }

/**
 * The CoBo boards in the crate, as the MicroTCA MCH lists them, and -- in
 * Control -- a Reboot for each: the MCH switches the board off (M1) and on
 * again (M4), as its FRU Hotswap page does. Not while a run goes (the server
 * refuses it too). Hidden when no MCH is set for this service.
 */
export function Cobos({ control, running }: { control: boolean; running: boolean }) {
  const [mch, setMch] = useState<Mch | null>(null)
  const [said, setSaid] = useState<{ ok: boolean; text: string } | null>(null)
  const [busy, setBusy] = useState<number | null>(null)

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

  type Kind = "reboot" | "on" | "off"
  const WORD: Record<Kind, string> = { reboot: "switching off and on", on: "Activate", off: "Deactivate" }

  /** One board, or every board (b null). Reboot = all off, then all on; on/off = only that half. */
  const act = async (kind: Kind, b: Board | null) => {
    setBusy(b ? b.slot : ALL)
    setSaid({ ok: true, text: `${b ? b.name : "Every CoBo"}: ${WORD[kind]} at the MCH…` })
    const [url, body] = kind === "reboot"
      ? [b ? "api/mch/reboot" : "api/mch/reboot-all", b ? { slot: b.slot } : {}]
      : ["api/mch/switch", { on: kind === "on", ...(b ? { slot: b.slot } : { all: true }) }]
    try {
      const answer = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
      const data = await answer.json().catch(() => ({}))
      setSaid(answer.ok ? { ok: !!data.ok, text: data.reply ?? "done" } : { ok: false, text: data.detail ?? answer.statusText })
    } catch (err) {
      setSaid({ ok: false, text: String(err) })
    } finally {
      setBusy(null)
      load()
    }
  }

  /** The three keys for one board or for all. Off and Reboot wait for no run; On may go any time. */
  const keys = (b: Board | null) => {
    const name = b ? b.name : `all ${mch.boards.length}`
    const idle = busy === null && (b ? b.checked : mch.boards.length > 0 && mch.boards.every((x) => x.checked))
    const mine = busy === (b ? b.slot : ALL)
    return (
      <span className="gn-tags">
        <Command small disabled={!idle} confirm={`Activate ${name}?`} onRun={() => void act("on", b)}>On</Command>
        <Command small danger disabled={running || !idle} confirm={`Deactivate ${name}?`} onRun={() => void act("off", b)}>Off</Command>
        <Command small danger disabled={running || !idle} confirm={`Reboot ${name}?`} onRun={() => void act("reboot", b)}>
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
              <td><b>{b.name}</b></td>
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
      {control && running ? <div className="faint">The DAQ is not broken up (or run control does not answer): Stop and Breakup first to switch a CoBo off or reboot it (On still works).</div> : null}
      {said ? <NoticeLine tone={said.ok ? null : "warn"}>{said.text}</NoticeLine> : null}
    </Panel>
  )
}
