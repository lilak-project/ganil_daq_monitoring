import { useEffect, useLayoutEffect, useRef, useState } from "react"
import { Choice, Command, Dialog, NoticeLine } from "@neon"

/* Edit step 2 of the .xcfg editor: cconfiged's item menu (New, Override, Rename,
   Delete, Copy / Cut / Paste, Import / Export / Include, the inheritance menus),
   opened from a ⋯ key -- not a right click -- and the small forms some of them need.
   Each change goes to the file at once (POST api/xcfg/edit), backed up, undoable. */

export type Key = [string, string]
export type Item = {
  keys: Key[]
  object: boolean
  /** Written here, in this file (not inherited, not from an include). */
  own: boolean
  inherited: boolean
  include?: string | null
  origin?: string | null
  label: string
}
export type Clip = { text: string; label: string; name: string; index: string } | null

export const pathOf = (keys: Key[]) => keys.map(([n, i]) => (i ? `${n}[${i}]` : n)).join(".")
/** "Node[CoBo].Instance[*].x" back into keys. */
export const keysOf = (label: string): Key[] =>
  [...label.matchAll(/([^.[\]]+)(?:\[([^\]]*)\])?/g)].map((m) => [m[1], m[2] ?? ""] as Key)

type Act = (op: string, args: Record<string, unknown>) => Promise<boolean>
type Open = (form: Form) => void
export type Form =
  | { kind: "new"; item: Item }
  | { kind: "rename"; item: Item }
  | { kind: "paste"; item: Item }
  | { kind: "export"; item: Item }
  | { kind: "import" | "include"; item: Item }
  | { kind: "relations"; item: Item }

/** The menu for one item: what cconfiged offers, each off when it cannot be done here (with why). */
export function OpsMenu({
  item,
  at,
  control,
  busy,
  clip,
  onClose,
  act,
  open,
  copy,
}: {
  item: Item
  at: { x: number; y: number }
  control: boolean
  /** Why nothing can change now (unsaved values), or null. */
  busy: string | null
  clip: Clip
  onClose: () => void
  act: Act
  open: Open
  copy: (item: Item, cut: boolean) => void
}) {
  // Opened where pressed, then pulled back inside the window when it would run over its edge.
  const box = useRef<HTMLDivElement>(null)
  const [pos, setPos] = useState({ left: at.x, top: at.y })
  useLayoutEffect(() => {
    const el = box.current
    if (!el) return
    const r = el.getBoundingClientRect()
    setPos({
      left: Math.max(8, Math.min(at.x, window.innerWidth - r.width - 8)),
      top: at.y + r.height > window.innerHeight - 8 ? Math.max(8, at.y - r.height) : at.y,
    })
  }, [at.x, at.y])
  const root = item.keys.length === 0
  const change = !control ? "Control only" : busy
  const ownWhy = item.origin ? `comes from the included ${item.origin}` : item.inherited ? "inherited: Override it first" : null
  const entries: { label: string; why: string | null; run: () => void; sep?: boolean }[] = [
    { label: item.object ? "New… (inside)" : "New… (beside)", why: change ?? (item.object ? ownWhy : null), run: () => open({ kind: "new", item }) },
    { label: "Override", why: change ?? (item.inherited ? null : "not inherited"), run: () => void act("override", { keys: item.keys }) },
    { label: "Rename…", why: change ?? (root ? "not the root" : ownWhy), run: () => open({ kind: "rename", item }) },
    { label: "Delete", why: change ?? (root ? "not the root" : ownWhy), run: () => void act("delete", { keys: item.keys }) },
    { label: "Copy", why: null, run: () => copy(item, false), sep: true },
    { label: "Cut", why: change ?? (root ? "not the root" : ownWhy), run: () => copy(item, true) },
    { label: clip ? `Paste ${clip.label}…` : "Paste…", why: change ?? (!item.object ? "a value holds nothing" : !clip ? "nothing copied" : ownWhy), run: () => open({ kind: "paste", item }) },
  ]
  if (item.object) {
    entries.push(
      { label: "Import a file…", why: change ?? ownWhy, run: () => open({ kind: "import", item }), sep: true },
      { label: "Export as a file…", why: !control ? "Control only" : null, run: () => open({ kind: "export", item }) },
      { label: item.include ? `Include… (now ${item.include})` : "Include a file…", why: change ?? (root ? "not the root" : ownWhy), run: () => open({ kind: "include", item }) },
    )
  }
  entries.push({ label: "Inheritance…", why: null, run: () => open({ kind: "relations", item }), sep: true })

  return (
    <div className="gn-ops-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div ref={box} className="gn-ops-menu" style={pos}>
        <div className="gn-ops-title">{item.label || "(top)"}</div>
        {entries.map((e) => (
          <button
            key={e.label}
            type="button"
            className={`gn-ops-item${e.sep ? " sep" : ""}`}
            disabled={!!e.why}
            onClick={() => {
              onClose()
              e.run()
            }}
          >
            <span>{e.label}</span>
            {e.why ? <span className="gn-ops-why">{e.why}</span> : null}
          </button>
        ))}
      </div>
    </div>
  )
}

const TYPES = [
  { value: "object", label: "Object" },
  { value: "bool", label: "Boolean" },
  { value: "int", label: "Integer" },
  { value: "hex", label: "Hex" },
  { value: "real", label: "Real" },
  { value: "string", label: "String" },
]

/** The forms: New (cconfiged's attribute builder), Rename, Paste, Export, Import / Include, and the inheritance lists. */
export function OpsForm({
  form,
  step,
  name,
  clip,
  act,
  onClose,
  onGo,
}: {
  form: Form
  step: string
  name: string
  clip: Clip
  act: Act
  onClose: () => void
  /** Show a path found in the inheritance lists. */
  onGo: (keys: Key[]) => void
}) {
  const { item } = form
  const last = item.keys[item.keys.length - 1] ?? ["", ""]
  const [fName, setFName] = useState(form.kind === "rename" ? last[0] : form.kind === "paste" ? clip?.name ?? "" : "")
  const [fIndex, setFIndex] = useState(form.kind === "rename" ? last[1] : form.kind === "paste" ? clip?.index ?? "" : "")
  const [kind, setKind] = useState("int")
  const [value, setValue] = useState("")
  const [where, setWhere] = useState<"child" | "sibling">(item.object ? "child" : "sibling")
  const [file, setFile] = useState(form.kind === "export" ? `${last[0] || "export"}${last[1] && last[1] !== "*" ? "-" + last[1] : ""}.xcfg` : "")
  const [files, setFiles] = useState<string[]>([])
  const [rel, setRel] = useState<Record<string, string[] | boolean> | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    if (form.kind === "import" || form.kind === "include")
      fetch("api/rcc/config-files")
        .then((a) => a.json())
        .then((d) => setFiles((d.files ?? []).map((f: { path: string }) => f.path).filter((p: string) => p.endsWith(".xcfg"))))
        .catch(() => setFiles([]))
    if (form.kind === "relations")
      fetch(`api/rcc/ecc-relations?step=${encodeURIComponent(step)}&name=${encodeURIComponent(name)}&path=${encodeURIComponent(JSON.stringify(item.keys))}`)
        .then(async (a) => {
          const d = await a.json()
          if (!a.ok) throw new Error(d.detail ?? a.statusText)
          setRel(d)
        })
        .catch((e) => setError(String(e instanceof Error ? e.message : e)))
  }, [form])

  const run = async (op: string, args: Record<string, unknown>) => {
    setBusy(true)
    setError(null)
    const ok = await act(op, args).catch((e) => {
      setError(String(e instanceof Error ? e.message : e))
      return false
    })
    setBusy(false)
    if (ok) onClose()
  }
  const target = form.kind === "new" && where === "sibling" ? item.keys.slice(0, -1) : item.keys
  const title = {
    new: "New",
    rename: "Rename",
    paste: "Paste",
    export: "Export as a file",
    import: "Import a file (replaces what it holds)",
    include: "Include a file (by reference; what it holds is replaced)",
    relations: "Inheritance",
  }[form.kind]

  return (
    <Dialog title={`${title} · ${item.label || "(top)"}`} onClose={onClose} wide={form.kind === "relations"}>
      <div className="gn-stack gn-ops-form">
        {form.kind === "new" ? (
          <>
            {item.object && item.keys.length ? (
              <Choice small value={where} onChange={setWhere} options={[{ value: "child", label: "Inside it" }, { value: "sibling", label: "Beside it" }]} />
            ) : null}
            <span className="faint">into {pathOf(target) || "(top)"}</span>
            <Choice small value={kind} onChange={setKind} options={TYPES} />
            <label className="gn-field">
              <span className="gn-field-label">Name</span>
              <input className="neon-input gn-wide" value={fName} onChange={(e) => setFName(e.currentTarget.value)} autoFocus />
            </label>
            <label className="gn-field">
              <span className="gn-field-label">Index (empty: none; * a default)</span>
              <input className="neon-input gn-wide" value={fIndex} onChange={(e) => setFIndex(e.currentTarget.value)} />
            </label>
            {kind !== "object" ? (
              <label className="gn-field">
                <span className="gn-field-label">Value</span>
                <input className="neon-input gn-wide" value={value} onChange={(e) => setValue(e.currentTarget.value)} />
              </label>
            ) : null}
            <Command small primary disabled={busy || !fName.trim()} onRun={() => void run("new", { keys: target, name: fName.trim(), index: fIndex.trim(), kind, value })}>
              Insert
            </Command>
          </>
        ) : form.kind === "rename" || form.kind === "paste" ? (
          <>
            {form.kind === "paste" ? <pre className="gn-raw gn-ops-clip">{clip?.text}</pre> : null}
            <label className="gn-field">
              <span className="gn-field-label">Name</span>
              <input className="neon-input gn-wide" value={fName} onChange={(e) => setFName(e.currentTarget.value)} autoFocus />
            </label>
            <label className="gn-field">
              <span className="gn-field-label">Index</span>
              <input className="neon-input gn-wide" value={fIndex} onChange={(e) => setFIndex(e.currentTarget.value)} />
            </label>
            <Command
              small
              primary
              disabled={busy || !fName.trim()}
              onRun={() =>
                void (form.kind === "rename"
                  ? run("rename", { keys: item.keys, name: fName.trim(), index: fIndex.trim() })
                  : run("paste", { keys: item.keys, text: clip?.text ?? "", name: fName.trim(), index: fIndex.trim() }))
              }
            >
              {form.kind === "rename" ? "Rename" : `Paste into ${item.label || "(top)"}`}
            </Command>
          </>
        ) : form.kind === "export" ? (
          <>
            <label className="gn-field">
              <span className="gn-field-label">File name (in configurefiles/, never over another)</span>
              <input className="neon-input gn-wide" value={file} onChange={(e) => setFile(e.currentTarget.value)} autoFocus />
            </label>
            <Command small primary disabled={busy || !file.trim()} onRun={() => void run("export", { keys: item.keys, file: file.trim() })}>
              Export
            </Command>
          </>
        ) : form.kind === "import" || form.kind === "include" ? (
          <>
            {form.kind === "include" && item.include ? (
              <Command small disabled={busy} onRun={() => void run("include", { keys: item.keys, url: "" })}>
                Stop including {item.include}
              </Command>
            ) : null}
            <input className="neon-input gn-wide" placeholder="Filter" value={file} onChange={(e) => setFile(e.currentTarget.value)} autoFocus />
            <div className="gn-cfglist gn-ops-files">
              {files
                .filter((f) => !file || f.toLowerCase().includes(file.toLowerCase()))
                .map((f) => (
                  <button key={f} type="button" className="gn-cfgfile" disabled={busy} onClick={() => void run(form.kind, { keys: item.keys, file: f })}>
                    <span className="gn-cfgname">{f}</span>
                  </button>
                ))}
            </div>
          </>
        ) : rel ? (
          <div className="gn-ops-rel">
            {(
              [
                // cconfiged's Inheritance submenus, under their names there.
                ["inherits", "Inherits"],
                ["overrides", "Overrides"],
                ["inherited_by", "Inherited by"],
                ["overridden_by", "Overridden by"],
              ] as const
            ).map(([k, label]) => {
              const list = (rel[k] as string[]) ?? []
              return (
                <div key={k}>
                  <div className="gn-sub">
                    {label} · {list.length}
                  </div>
                  {list.length ? (
                    list.map((p) => (
                      <button
                        key={p}
                        type="button"
                        className="gn-hit"
                        onClick={() => {
                          onGo(keysOf(p))
                          onClose()
                        }}
                      >
                        {p}
                      </button>
                    ))
                  ) : (
                    <span className="faint">—</span>
                  )}
                </div>
              )
            })}
            {rel.truncated ? <span className="faint">only the first instances were looked at</span> : null}
            <div>
              <div className="gn-sub">Defined in</div>
              <span className="gn-ops-path">{String(rel.defined_in ?? "")}</span>
            </div>
          </div>
        ) : (
          <span className="faint">reading…</span>
        )}
        {error ? <NoticeLine tone="warn">{error}</NoticeLine> : null}
      </div>
    </Dialog>
  )
}
