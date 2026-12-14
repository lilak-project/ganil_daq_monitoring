import { useCallback, useEffect, useState } from "react"
import { Command, NoticeLine, Panel, StateDot } from "@neon"

type Board = { slot: number; fru: number; addr: string; name: string; state: string; state_text: string; busy: string | null; checked: boolean }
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
    const timer = setInterval(load, 10000)
    return () => clearInterval(timer)
  }, [load])

  if (!mch) return <Panel title="CoBo boards"><div className="faint">asking the MCH…</div></Panel>
  if (!mch.enabled) return <Panel title="CoBo boards"><div className="faint">No MCH is set for this service (GANIL_MCH_URL).</div></Panel>

  const reboot = async (b: Board) => {
    setBusy(b.slot)
    setSaid({ ok: true, text: `${b.name}: switching off and on at the MCH… (up to two minutes)` })
    try {
      const answer = await fetch("api/mch/reboot", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ slot: b.slot }) })
      const data = await answer.json().catch(() => ({}))
      setSaid(answer.ok ? { ok: !!data.ok, text: data.reply ?? "done" } : { ok: false, text: data.detail ?? answer.statusText })
    } catch (err) {
      setSaid({ ok: false, text: String(err) })
    } finally {
      setBusy(null)
      load()
    }
  }

  return (
    <Panel title="CoBo boards" actions={<span className="faint" title="the MicroTCA shelf manager">{mch.url}</span>}>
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
                <td style={{ textAlign: "right" }}>
                  <Command small danger disabled={running || busy !== null || !b.checked} confirm={`Reboot ${b.name}?`} onRun={() => void reboot(b)}>
                    {busy === b.slot ? "rebooting…" : "Reboot"}
                  </Command>
                </td>
              ) : null}
            </tr>
          ))}
        </tbody>
      </table>
      {control && running ? <div className="faint">A run is going: stop it to reboot a CoBo.</div> : null}
      {said ? <NoticeLine tone={said.ok ? null : "warn"}>{said.text}</NoticeLine> : null}
    </Panel>
  )
}
