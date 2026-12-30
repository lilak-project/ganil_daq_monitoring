import { useEffect, useRef, useState } from "react"
import { Command, NoticeLine, Panel } from "@neon"

type View = { doc: string; on: boolean; email: string | null; waiting: number; error: string | null; wrote: number | null }

const LINKS = {
  api: "https://console.cloud.google.com/apis/library/docs.googleapis.com",
  create: "https://console.cloud.google.com/iam-admin/serviceaccounts/create",
  list: "https://console.cloud.google.com/iam-admin/serviceaccounts",
}
const Out = ({ to, children }: { to: string; children: string }) => (
  <a href={to} target="_blank" rel="noreferrer">{children}</a>
)

/** The run log written into a Google document (backend/app/gdoc.py). */
export function GoogleDoc() {
  const [view, setView] = useState<View | null>(null)
  const [doc, setDoc] = useState("")
  const [said, setSaid] = useState<{ ok: boolean; text: string } | null>(null)
  const [busy, setBusy] = useState(false)
  const [mine, setMine] = useState(true)
  const file = useRef<HTMLInputElement>(null)

  const link = (id: string) => (id ? `https://docs.google.com/document/d/${id}/edit` : "")
  const call = async (path: string, method: string, body?: object) => {
    setBusy(true)
    try {
      const answer = await fetch(path, { method, headers: { "Content-Type": "application/json" }, body: body && JSON.stringify(body) })
      const data = await answer.json().catch(() => ({}))
      if (answer.ok) return data
      if (method === "GET" && answer.status === 403) setMine(false)
      setSaid({ ok: false, text: typeof data.detail === "string" ? data.detail : answer.statusText })
    } catch (err) {
      setSaid({ ok: false, text: String(err) })
    } finally {
      setBusy(false)
    }
    return null
  }
  const take = (now: View | null, text?: string) => {
    if (!now) return
    setView(now)
    setDoc(link(now.doc))
    if (text) setSaid({ ok: true, text })
  }
  useEffect(() => {
    void call("api/google-doc", "GET").then((now) => take(now))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const pickKey = async (picked: File | undefined) => {
    if (file.current) file.current.value = ""
    if (!picked) return
    let key: unknown
    try {
      key = JSON.parse(await picked.text())
    } catch {
      return setSaid({ ok: false, text: "not a key file: choose the .json file downloaded from Google" })
    }
    take(await call("api/google-doc", "PUT", { key }), "Key kept on this server. Now share the document with the e-mail above, as Editor")
  }
  const check = async () => {
    const got = await call("api/google-doc/check", "POST")
    if (got) setSaid({ ok: true, text: `“${got.title}” can be written to` })
  }

  if (!mine) return null // watching only: which document it is, is not shown
  if (!view) return <Panel title="Run log in a Google document"><NoticeLine tone={said ? "warn" : null}>{said?.text ?? "…"}</NoticeLine></Panel>
  const dirty = doc.trim() !== link(view.doc)
  const ready = !!view.doc && !!view.email && !dirty
  const state = view.error
    ? `Not written: ${view.error}. ${view.waiting} waiting, tried again every minute`
    : view.on
      ? `On: each run is written when it starts, its length and size after it stops${view.wrote ? ` · last written: run ${view.wrote}` : ""}`
      : "Off. Runs taken with the storage off are never written"
  return (
    <Panel
      title="Run log in a Google document"
      actions={
        <span className="gn-tags">
          <Command small disabled={busy || !ready} onRun={() => void check()}>Check</Command>
          <Command small primary={!view.on} disabled={busy || (!view.on && !ready)}
                   onRun={() => void call("api/google-doc", "PUT", { on: !view.on }).then((now) => take(now, view.on ? "Turned off" : "Turned on: the next run is written"))}>
            {view.on ? "Turn off" : "Turn on"}
          </Command>
        </span>
      }
    >
      <div className="gn-stack">
        <NoticeLine tone={(said && !said.ok) || (!said && view.error) ? "warn" : null}>{said?.text ?? state}</NoticeLine>
        <label className="gn-field">
          <span className="gn-field-label">1 · Key file</span>
          <span className="gn-browse-row">
            <input className="neon-input gn-wide" readOnly value={view.email ?? ""} placeholder="no key yet" onFocus={(e) => e.currentTarget.select()} />
            <Command small disabled={busy} onRun={() => file.current?.click()}>{view.email ? "Replace…" : "Choose…"}</Command>
          </span>
          <input ref={file} type="file" accept=".json,application/json" hidden onChange={(e) => void pickKey(e.currentTarget.files?.[0])} />
          <span className="faint">
            <Out to={LINKS.api}>Enable the Docs API</Out>, <Out to={LINKS.create}>create a service account</Out> (no role needed), then in{" "}
            <Out to={LINKS.list}>its page</Out>: Keys, Add key, JSON. The key is kept on this server and never shown again
          </span>
        </label>
        <label className="gn-field">
          <span className="gn-field-label">2 · Document</span>
          <span className="gn-browse-row">
            <input className="neon-input gn-wide" value={doc} placeholder="https://docs.google.com/document/d/…" onChange={(e) => setDoc(e.currentTarget.value)} />
            <Command small primary disabled={busy || !dirty} onRun={() => void call("api/google-doc", "PUT", { doc }).then((now) => take(now, "Saved. Press Check"))}>Save</Command>
          </span>
          <span className="faint">
            Share it with the e-mail above as Editor. Runs go above a last “Recent” heading, or at the end; what people wrote is not changed
          </span>
        </label>
      </div>
    </Panel>
  )
}
