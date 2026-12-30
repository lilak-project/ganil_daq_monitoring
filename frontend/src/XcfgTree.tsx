import { useEffect, useRef, useState } from "react"
import { Select } from "@mantine/core"
import { Choice, Command, NoticeLine } from "@neon"

import { inRange, parseRange } from "./xcfgValue"
import { OpsForm, OpsMenu, type Clip, type Form, type Item } from "./XcfgOps"

type Row = {
  name: string
  index: string
  object: boolean
  value: string | null
  unit?: string | null
  range?: string | null
  /** Written without a range: the choices a default of it lists. */
  choices?: string | null
  /** Where the value was found, when not on this object itself: a default (`*`). */
  from: string | null
  /** Backtrack level: 0 = the object's own; more = inherited (cconfiged's BL column, blue). */
  bl: number
  /** An own value a default also sets (dark red in cconfiged). */
  override: boolean
  include?: string | null
  /** cconfiged's bold name: an object whose own subtree holds a value. */
  bold: boolean
  /** ConfigNode::hasValidValue: false paints the row red, as cconfiged does. */
  valid: boolean
  comment: string
  /** A value of this very object, written in place on Save. */
  editable: boolean
  /** Written in this file at this very path (not inherited, not from an include). */
  own?: boolean
  /** The included file it comes from, if any. */
  origin?: string | null
  type: string | null
}
type Key = [string, string]
/** set: an own value changed; override: an inherited one made this object's own; unset: an own one taken out (inherits again). */
type Edit = { keys: Key[]; value: string; original: string; range: string | null; op: "set" | "override" | "unset" }
type Hit = { keys: Key[]; label: string; value: string | null }

const label = (r: { name: string; index: string }) => (r.index ? `${r.name}[${r.index}]` : r.name)
const pathOf = (keys: Key[]) => keys.map(([n, i]) => (i ? `${n}[${i}]` : n)).join(".")
// cconfiged's ConfigTreeColumn colours: own plain, an override of a default pink, inherited in the accent (its blue).
const toneOf = (r: Row) => (r.bl > 0 ? "gn-tree-inh" : r.override ? "gn-tree-ovr" : "")

/**
 * An ECC configuration as cconfiged resolves it (xcfg.py, checked against
 * CompoundConfig on every file we have -- reading and writing), laid out in
 * columns: the objects of each level side by side (Node → Instance → AsAd →
 * Aget → channel), a pick opening the next; the values of the object picked
 * on the right, each in its own field from the start -- a list of choices as
 * a dropdown (in the page: a native one loses the next click in the portal).
 *
 * In Control a value is changed where it stands: an own one in place, an
 * inherited one (BL > 0) made this object's own (override); ↺ takes an own
 * value out so the default applies again. Save writes them all, backed up.
 */
export function XcfgTree({ step, name, control }: { step: string; name: string; control: boolean }) {
  const [edits, setEdits] = useState<Map<string, Edit>>(new Map())
  const [sha, setSha] = useState<string | null>(null)
  const [version, setVersion] = useState(0)
  const [said, setSaid] = useState<{ ok: boolean; text: string } | null>(null)
  const [saving, setSaving] = useState(false)
  const [query, setQuery] = useState("")
  const [hits, setHits] = useState<{ hits: Hit[]; truncated: boolean } | null>(null)
  /** Find: the values found (listed below), the objects found (outlined above), and every object on the way to a hit. */
  const foundValues = (hits?.hits ?? []).filter((h) => h.value !== null).map((h) => h.keys)
  const foundObjects = new Set((hits?.hits ?? []).filter((h) => h.value === null).map((h) => pathOf(h.keys)))
  const foundUnder = new Set((hits?.hits ?? []).flatMap((h) => h.keys.slice(0, -1).map((_, i) => pathOf(h.keys.slice(0, i + 1)))))
  /** The object picked, as its path from the root: a column per level up to it. */
  const [sel, setSel] = useState<Key[]>([])
  /** Edit step 2: the ⋯ menu open, the form open, what Copy took (kept in this browser), changes Undo can take back. */
  const [menu, setMenu] = useState<{ item: Item; at: { x: number; y: number } } | null>(null)
  const [form, setForm] = useState<Form | null>(null)
  const [clip, setClip] = useState<Clip>(() => {
    try {
      return JSON.parse(localStorage.getItem("ganil-xcfg-clip") ?? "null")
    } catch {
      return null
    }
  })
  /** Every change made from this page while it is open (kept for the browser tab's
   *  session): what, where, from what to what; Undo / Redo walk it. */
  type Step = { at: number; what: string; items: { keys: Key[]; from: string; to: string }[]; undone: boolean }
  const histKey = `ganil-xcfg-history:${step}:${name}`
  const [history, setHistory] = useState<Step[]>(() => {
    try {
      return JSON.parse(sessionStorage.getItem(histKey) ?? "[]")
    } catch {
      return []
    }
  })
  useEffect(() => {
    try {
      sessionStorage.setItem(histKey, JSON.stringify(history.slice(-300)))
    } catch {
      /* kept in the page only */
    }
  }, [history, histKey])
  // A new change ends what could be redone (as on the server).
  const pushStep = (st: Omit<Step, "at" | "undone">) => setHistory((h) => [...h.filter((x) => !x.undone), { ...st, at: Date.now(), undone: false }])
  const canUndo = history.some((x) => !x.undone)
  const canRedo = history.some((x) => x.undone)
  const itemOf = (keys: Key[], r: Row | null): Item => ({
    keys,
    object: r ? r.object : true,
    own: r ? !!r.own : true,
    inherited: r ? r.bl > 0 : false,
    include: r?.include ?? null,
    origin: r?.origin ?? null,
    label: pathOf(keys),
  })
  const openMenu = (e: React.MouseEvent, item: Item) => {
    e.stopPropagation()
    setMenu({ item, at: { x: e.clientX, y: e.clientY } })
  }
  /** One structural change, written at once; the tree is read again. Throws the server's reason. */
  const act = async (op: string, args: Record<string, unknown>): Promise<boolean> => {
    const isExport = op === "export"
    const answer = await fetch(isExport ? "api/xcfg/export" : "api/xcfg/edit", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      // The op's own fields apart: its `name` (a new item's) is not the file's.
      body: JSON.stringify(isExport ? { step, name, ...args } : { step, name, sha, op, args }),
    })
    const data = await answer.json().catch(() => ({}))
    if (!answer.ok) throw new Error(data.detail ?? answer.statusText)
    if (isExport) {
      setSaid({ ok: true, text: `Exported · ${data.path}` })
      return true
    }
    if (data.sha) setSha(data.sha)
    const keys = (args.keys as Key[]) ?? []
    const target = args.name ? ` → ${args.name}${args.index ? `[${args.index}]` : ""}` : args.file ? ` ← ${args.file}` : ""
    pushStep({ what: op, items: [{ keys, from: "", to: `${pathOf(keys) || "(top)"}${target}` }] })
    setVersion((v) => v + 1)
    setSaid({ ok: false, text: data.in_use ? "Changed · the ECC runs with the old file until Init" : "Changed · applies at the next Init" })
    return true
  }
  const actFromMenu = async (op: string, args: Record<string, unknown>) => {
    try {
      return await act(op, args)
    } catch (err) {
      setSaid({ ok: false, text: `${op}: ${err instanceof Error ? err.message : String(err)}` })
      return false
    }
  }
  const copy = async (item: Item, cut: boolean) => {
    const answer = await fetch(`api/rcc/ecc-copy?step=${encodeURIComponent(step)}&name=${encodeURIComponent(name)}&path=${encodeURIComponent(JSON.stringify(item.keys))}`)
    const data = await answer.json().catch(() => ({}))
    if (!answer.ok) return setSaid({ ok: false, text: `copy: ${data.detail ?? answer.statusText}` })
    const [n, i] = item.keys[item.keys.length - 1] ?? ["", ""]
    const taken: Clip = { text: data.text, label: item.label, name: n, index: i }
    setClip(taken)
    try {
      localStorage.setItem("ganil-xcfg-clip", JSON.stringify(taken))
    } catch {
      /* kept for this page only */
    }
    if (cut) await actFromMenu("delete", { keys: item.keys })
    else setSaid({ ok: true, text: `Copied ${item.label}` })
  }
  /** Back (Undo) and forward (Redo) one step of the history, on the file itself. */
  const walk = async (dir: "undo" | "redo") => {
    const answer = await fetch(`api/xcfg/${dir}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ step, name, sha }),
    })
    const data = await answer.json().catch(() => ({}))
    if (!answer.ok) return setSaid({ ok: false, text: `${dir}: ${data.detail ?? answer.statusText}` })
    setSha(data.sha)
    setHistory((h) => {
      const next = [...h]
      if (dir === "undo") {
        const i = next.map((x) => x.undone).lastIndexOf(false)
        if (i >= 0) next[i] = { ...next[i], undone: true }
      } else {
        const i = next.findIndex((x) => x.undone)
        if (i >= 0) next[i] = { ...next[i], undone: false }
      }
      return next
    })
    setVersion((v) => v + 1)
    setSaid({ ok: false, text: dir === "undo" ? "Undone · back one step" : "Redone · forward one step" })
  }
  const busyWhy = edits.size ? "wait: the changed values are being saved" : null
  /** Which values to show: all, the defaults (own, plain), the inherited (cyan), the overriding (pink). */
  const [show, setShow] = useState<"all" | "defaults" | "inherited" | "overriding">("all")
  /** Rows opened to show their whole text (name, range, comment), by path. */
  const [opened, setOpened] = useState<Set<string>>(new Set())
  /** Open a row only when it has more to show: a cell cut short, or (the name) where it comes from. Closing always works. */
  const clickOpen = (path: string, cell: HTMLElement, extra: boolean) => {
    const row = cell.parentElement
    const cut = !!row && [...row.children].some((c) => (c as HTMLElement).scrollWidth > (c as HTMLElement).clientWidth + 1)
    if (opened.has(path) || cut || extra) toggleOpen(path)
  }
  const toggleOpen = (path: string) =>
    setOpened((now) => {
      const next = new Set(now)
      if (next.has(path)) next.delete(path)
      else next.add(path)
      return next
    })
  /** A value found (Find), outlined in the values. */
  const [focus, setFocus] = useState<string | null>(null)
  /** Each object's rows, as read, by its path. */
  const [rows, setRows] = useState<Record<string, Row[] | string>>({})
  /** Values starred (shared, on the server), and whether the Favorites list is the one shown. */
  const [favs, setFavs] = useState<Key[][]>([])
  /** The values pane as a list: the favourites, or what Find found (each value under its full path). */
  const [listMode, setListMode] = useState<null | "fav" | "find" | "hist">(null)
  const favMode = listMode !== null
  const listKeys = listMode === "fav" ? favs : listMode === "find" ? foundValues : []
  useEffect(() => {
    fetch("api/xcfg-favorites")
      .then((a) => a.json())
      .then((d) => setFavs(d.favorites?.[step] ?? []))
      .catch(() => setFavs([]))
  }, [step])
  const isFav = (keys: Key[]) => favs.some((f) => pathOf(f) === pathOf(keys))
  const toggleFav = async (keys: Key[]) => {
    const answer = await fetch("api/xcfg-favorites", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ step, keys, on: !isFav(keys) }),
    }).catch(() => null)
    const data = answer ? await answer.json().catch(() => ({})) : {}
    if (answer?.ok) setFavs(data.favorites?.[step] ?? [])
    else setSaid({ ok: false, text: `favourite: ${data.detail ?? "not saved"}` })
  }

  useEffect(() => {
    setEdits(new Map())
    setHits(null)
    setSel([])
    setFocus(null)
    setSaid(null)
    setRows({})
  }, [step, name])
  useEffect(() => setRows({}), [version])

  // Read every object on the way to the one picked (the root included), once each.
  useEffect(() => {
    const paths = Array.from({ length: sel.length + 1 }, (_, i) => sel.slice(0, i))
    if (favMode) for (const f of listKeys) paths.push(f.slice(0, -1))
    for (const keys of paths) {
      const at = pathOf(keys)
      if (rows[at] !== undefined) continue
      setRows((now) => ({ ...now, [at]: "…" }))
      fetch(`api/rcc/ecc-tree?step=${encodeURIComponent(step)}&name=${encodeURIComponent(name)}&path=${encodeURIComponent(JSON.stringify(keys))}`)
        .then(async (answer) => {
          const data = await answer.json()
          if (!answer.ok) throw new Error(data.detail ?? answer.statusText)
          if (keys.length === 0) setSha(data.sha)
          setRows((now) => ({ ...now, [at]: data.rows }))
        })
        .catch((err) => setRows((now) => ({ ...now, [at]: String(err instanceof Error ? err.message : err) })))
    }
  }, [sel, rows, step, name, listMode, favs, hits])

  const setEdit = (path: string, edit: Edit | null) =>
    setEdits((now) => {
      const next = new Map(now)
      if (edit && (edit.op === "unset" || edit.value !== edit.original)) next.set(path, edit)
      else next.delete(path)
      return next
    })

  /** Emptied (about to be typed anew) is not a value: written so, the element would stop being one. */
  const good = (e: Edit) => e.op === "unset" || (e.value.trim() !== "" && inRange(e.value, parseRange(e.range)))
  const bad = [...edits.values()].filter((e) => !good(e))
  /** Saved by itself: the values changed and in range, once typing has paused. */
  const save = async () => {
    const going = [...edits.entries()].filter(([, e]) => good(e))
    if (!going.length) return
    setSaving(true)
    try {
      const answer = await fetch("api/rcc/ecc-file", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ step, name, sha, edits: going.map(([, { keys, value, op }]) => ({ keys, value, op })) }),
      })
      const data = await answer.json().catch(() => ({}))
      if (!answer.ok) setSaid({ ok: false, text: `not saved: ${data.detail ?? answer.statusText}` })
      else {
        // Saved, but not in use: the ECC reads its files at Init (warning colour, short).
        setSaid({ ok: false, text: data.in_use ? "Saved · the ECC runs with the old values until Init" : "Saved · applies at the next Init" })
        // Off the list: what was saved, unless typed on since.
        setEdits((now) => {
          const next = new Map(now)
          for (const [p, e] of going) if (next.get(p)?.value === e.value && next.get(p)?.op === e.op) next.delete(p)
          return next
        })
        pushStep({
          what: going.length > 1 ? `${going.length} values` : "value",
          items: going.map(([, e]) => ({ keys: e.keys, from: e.original, to: e.op === "unset" ? "(default)" : e.value })),
        })
        if (data.sha) setSha(data.sha)
        setVersion((v) => v + 1)
      }
    } catch (err) {
      setSaid({ ok: false, text: String(err) })
    } finally {
      setSaving(false)
    }
  }
  // Auto-save: 0.7 s after the last change (a choice at once, typing once it pauses).
  useEffect(() => {
    if (!control || saving || !edits.size || edits.size === bad.length) return
    const t = window.setTimeout(() => void save(), 700)
    return () => window.clearTimeout(t)
  }, [edits, saving, control])
  const find = async () => {
    if (!query.trim()) return setHits(null)
    const answer = await fetch(`api/rcc/ecc-find?step=${encodeURIComponent(step)}&name=${encodeURIComponent(name)}&q=${encodeURIComponent(query)}`)
    const data = await answer.json().catch(() => ({ hits: [] }))
    const got = answer.ok ? data : { hits: [], truncated: false }
    setHits(got)
    // Values found are listed below at once; objects found are outlined in the columns.
    if (got.hits.some((h: Hit) => h.value !== null)) setListMode("find")
  }

  /** The objects' share of the height, dragged on the bar between them and the values; kept per browser. */
  const [topH, setTopH] = useState(() => {
    try {
      return Number(localStorage.getItem("ganil-xcfg-top")) || 240
    } catch {
      return 240
    }
  })
  const boxRef = useRef<HTMLDivElement>(null)
  const drag = (e: React.PointerEvent<HTMLDivElement>) => {
    const startY = e.clientY
    const startH = topH
    const max = (boxRef.current?.clientHeight ?? 600) - 140
    const bar = e.currentTarget
    bar.setPointerCapture(e.pointerId)
    let h = startH
    const move = (ev: PointerEvent) => {
      h = Math.max(110, Math.min(max, startH + ev.clientY - startY))
      setTopH(h)
    }
    const up = () => {
      bar.removeEventListener("pointermove", move)
      bar.removeEventListener("pointerup", up)
      try {
        localStorage.setItem("ganil-xcfg-top", String(h))
      } catch {
        /* not kept: private window */
      }
    }
    bar.addEventListener("pointermove", move)
    bar.addEventListener("pointerup", up)
  }
  // A new column opens at the right: keep it in view.
  const colsRef = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const el = colsRef.current
    if (el) el.scrollTo({ left: el.scrollWidth, behavior: "smooth" })
  }, [sel.length, rows])
  const columns = Array.from({ length: sel.length + 1 }, (_, i) => sel.slice(0, i))
  const here = listMode === "hist"
    ? []
    : favMode
    ? listKeys.length
      ? []
      : listMode === "fav"
        ? "no favourites yet: ☆ a value to keep it here"
        : "no values found (objects found are outlined above)"
    : rows[pathOf(sel)]
  /** The values shown: the picked object's, or every favourite (each under its full path). */
  const entries: { keys: Key[]; r: Row; label: string }[] = favMode
    ? listKeys.flatMap((f) => {
        const got = rows[pathOf(f.slice(0, -1))]
        const [n, i] = f[f.length - 1]
        const r = Array.isArray(got) ? got.find((x) => x.name === n && x.index === i && !x.object) : undefined
        return r ? [{ keys: f, r, label: pathOf(f) }] : []
      })
    : Array.isArray(here)
      ? here.filter((r) => !r.object).map((r) => ({ keys: [...sel, [r.name, r.index]] as Key[], r, label: label(r) }))
      : []

  /** The filter, for values and for objects alike: all, own defaults (plain), inherited (cyan), overriding (pink). */
  const passes = (r: Row) =>
    show === "all" || (show === "inherited" ? r.bl > 0 : show === "overriding" ? r.bl === 0 && r.override : r.bl === 0 && !r.override)
  const visible = entries.filter(({ r }) => passes(r))

  return (
    <div className="gn-stack gn-tight gn-xtree">
      <div className="gn-tags">
        <input
          className="neon-input gn-find"
          placeholder="Find a name or value (Enter)"
          value={query}
          onChange={(e) => setQuery(e.currentTarget.value)}
          onKeyDown={(e) => e.key === "Enter" && void find()}
        />
        <Command small onRun={() => void find()}>
          Find
        </Command>
        <Choice
          value={show}
          onChange={setShow}
          options={[
            { value: "all", label: "All" },
            { value: "defaults", label: "Defaults" },
            { value: "inherited", label: <span className="gn-tree-inh">Inherited</span> },
            { value: "overriding", label: <span className="gn-tree-ovr">Overriding</span> },
          ]}
        />
        {control ? (
          <>
            <Command small disabled={!canUndo || !!edits.size || saving} onRun={() => void walk("undo")}>
              ↶ Undo
            </Command>
            <Command small disabled={!canRedo || !!edits.size || saving} onRun={() => void walk("redo")}>
              ↷ Redo
            </Command>
            <span className="faint">{saving ? "saving…" : edits.size > bad.length ? "changed · saving shortly" : bad.length ? `${bad.length} empty or out of range · not saved` : "saved as you edit"}</span>
          </>
        ) : null}
      </div>
      {/* What the colours mean -- cconfiged's. */}
      <div className="gn-xc-legend">
        <span>
          <b>plain</b> its own value (Source: own)
        </span>
        <span className="inh">
          <b>cyan</b> inherited from a default <code>*</code> (Source: default, how many steps up) — editing makes it its own
        </span>
        <span className="ovr">
          <b>pink</b> its own value overriding a default — ↺ goes back to the default
        </span>
        <span>
          <b>bold, framed</b> changed, being saved (out of range: kept here, not saved)
        </span>
      </div>
      {said || bad.length ? (
        <NoticeLine tone={bad.length || (said && !said.ok) ? "warn" : null}>
          {bad.length ? `${bad.length} value(s) empty or outside their range, not saved: ${bad.map((e) => pathOf(e.keys)).join(", ")}` : said!.text}
        </NoticeLine>
      ) : null}

      {menu ? (
        <OpsMenu
          item={menu.item}
          at={menu.at}
          control={control}
          busy={busyWhy}
          clip={clip}
          onClose={() => setMenu(null)}
          act={actFromMenu}
          open={setForm}
          copy={(item, cut) => void copy(item, cut)}
        />
      ) : null}
      {form ? (
        <OpsForm
          form={form}
          step={step}
          name={name}
          clip={clip}
          act={act}
          onClose={() => setForm(null)}
          onGo={(keys) => {
            setListMode(null)
            setSel(keys.slice(0, -1))
            setFocus(pathOf(keys))
          }}
        />
      ) : null}
      <div className="gn-xc" ref={boxRef}>
        {/* The objects of each level; the one picked opens the next column. */}
        <div className="gn-xc-box gn-xc-top" style={{ height: topH }}>
        <div className="gn-xc-cols" ref={colsRef}>
          {columns.map((keys, depth) => {
            const got = rows[pathOf(keys)]
            const objects = Array.isArray(got) ? got.filter((r) => r.object) : []
            // Still reading, or nothing below: no column (it would flash up and go).
            if (got === undefined || got === "…" || (Array.isArray(got) && !objects.length)) return null
            return (
              <div key={depth} className="gn-xc-col">
                {/* The level's name: what its objects are (Node, Instance, AsAd …). */}
                <div className="gn-xc-colhead">
                  {/* Its depth (how many objects in it). */}
                  <span className="gn-xc-colname">
                    {depth === 0 ? "Top" : depth + 1} ({objects.length})
                  </span>
                  {depth === 0 ? (
                    <button type="button" className="gn-ops-key" title="Options for the file's top" onClick={(e) => openMenu(e, itemOf([], null))}>
                      ⋯
                    </button>
                  ) : null}
                </div>
                {depth === 0 ? (
                  <button
                    type="button"
                    className={`gn-xc-item${listMode === "hist" ? " on" : ""}`}
                    onClick={() => {
                      setListMode("hist")
                      setSel([])
                      setFocus(null)
                    }}
                  >
                    <span>↺ History</span>
                    <span className="faint">{history.filter((x) => !x.undone).length}</span>
                  </button>
                ) : null}
                {depth === 0 ? (
                  <button
                    type="button"
                    className={`gn-xc-item gn-xc-fav${listMode === "fav" ? " on" : ""}`}
                    onClick={() => {
                      setListMode("fav")
                      setSel([])
                      setFocus(null)
                    }}
                  >
                    <span>★ Favorites</span>
                    <span className="faint">{favs.length}</span>
                  </button>
                ) : null}
                {depth === 0 && foundValues.length ? (
                  <button
                    type="button"
                    className={`gn-xc-item${listMode === "find" ? " on" : ""}`}
                    onClick={() => {
                      setListMode("find")
                      setSel([])
                      setFocus(null)
                    }}
                  >
                    <span>Found</span>
                    <span className="faint">{foundValues.length}</span>
                  </button>
                ) : null}
                {typeof got === "string" ? <div className="gn-xc-item faint">{got}</div> : null}
                {objects.map((r) => {
                  const on = !favMode && sel[depth] && sel[depth][0] === r.name && sel[depth][1] === r.index
                  // Filtered out: faint, not hidden -- what passes may still be inside it.
                  const dim = !on && !passes(r)
                  const dirty = [...edits.keys()].some((p) => p.startsWith(pathOf([...keys, [r.name, r.index]]) + "."))
                  return (
                    <div
                      key={label(r)}
                      role="button"
                      tabIndex={0}
                      className={`gn-xc-item ${toneOf(r)}${on ? " on" : ""}${dim ? " gn-xc-dimmed" : ""}${r.bold ? " gn-tree-bold" : ""}${foundObjects.has(pathOf([...keys, [r.name, r.index]])) ? " gn-xc-found" : foundUnder.has(pathOf([...keys, [r.name, r.index]])) ? " gn-xc-foundin" : ""}`}
                      onClick={() => {
                        setListMode(null)
                        setSel([...keys, [r.name, r.index]])
                        setFocus(null)
                      }}
                    >
                      <span>{label(r)}</span>
                      <span className="gn-xc-itemend">
                        <span className="faint">{dirty ? "● " : ""}</span>
                        <button type="button" className="gn-ops-key" title="Options" onClick={(e) => openMenu(e, itemOf([...keys, [r.name, r.index]], r))}>
                          ⋯
                        </button>
                        <span className="faint">▸</span>
                      </span>
                    </div>
                  )
                })}
              </div>
            )
          })}
        </div>

        </div>

        {/* Drag to share the height between the objects and the values. */}
        <div className="gn-xc-split" onPointerDown={drag} title="Drag to resize">
          <span />
        </div>

        {/* The values of the object picked, each in its own field. */}
        <div className={`gn-xc-box gn-xc-vals${favMode ? " gn-xc-favs" : ""}`}>
          {listMode === "hist" ? (
            // The changes made from this page, newest first; an undone one faint (Redo brings it back).
            <>
              <div className="gn-xc-hrow gn-xc-head">
                <span>When</span>
                <span>Change</span>
                <span>Where</span>
                <span>From</span>
                <span>To</span>
              </div>
              {!history.length ? <div className="gn-xc-msg faint">no changes from this page yet</div> : null}
              {[...history].reverse().flatMap((st, si) =>
                st.items.map((it, ii) => (
                  <div key={`${si}-${ii}`} className={`gn-xc-hrow${st.undone ? " gn-xc-undone" : ""}`}>
                    <span className="tabular">{ii === 0 ? new Date(st.at).toLocaleTimeString() : ""}</span>
                    <span>{ii === 0 ? st.what + (st.undone ? " (undone)" : "") : ""}</span>
                    <span>
                      <button
                        type="button"
                        className="gn-xc-goto"
                        onClick={() => {
                          setListMode(null)
                          setSel(it.keys.slice(0, -1))
                          setFocus(pathOf(it.keys))
                        }}
                      >
                        {/* a value: its path; a structural change: what it did, where */}
                        {st.what === "value" || st.what.endsWith(" values") ? pathOf(it.keys) : it.to}
                      </button>
                    </span>
                    <span>{st.what === "value" || st.what.endsWith(" values") ? it.from : ""}</span>
                    <span>{st.what === "value" || st.what.endsWith(" values") ? it.to : ""}</span>
                  </div>
                )),
              )}
            </>
          ) : null}
          <div className="gn-xc-row gn-xc-head" hidden={listMode === "hist"}>
            <span>Name</span>
            <span>Value</span>
            <span>Unit</span>
            <span>Range</span>
            <span>Comment</span>
            <span>Source</span>
          </div>
          {typeof here === "string" ? <div className="gn-xc-msg faint">{here}</div> : null}
          {Array.isArray(here) && !entries.length && !favMode ? <div className="gn-xc-msg faint">no values in {pathOf(sel) || "the top"}: pick an object above</div> : null}
          {entries.length && !visible.length ? <div className="gn-xc-msg faint">none of these here</div> : null}
          {visible.map(({ keys, r, label: shown }) => {
            const path = pathOf(keys)
            const edit = edits.get(path)
            const value = edit ? edit.value : r.value ?? ""
            const range = parseRange(r.range)
            const listed = range ?? parseRange(r.choices)
            const choices = listed && listed.kind === "enum" ? listed.raw : r.type === "bool" || /^(true|false)$/i.test(r.value ?? "") ? ["true", "false"] : null
            const canEdit = control && (r.editable || r.bl > 0)
            const op: Edit["op"] = r.bl > 0 ? "override" : "set"
            const valid = edit ? good(edit) : r.valid
            const change = (v: string) => setEdit(path, { keys, value: v, original: r.value ?? "", range: r.range ?? null, op })
            const title = [r.from ? `inherited from ${r.from}` : "", r.include ? `include ${r.include}` : ""].filter(Boolean).join("\n")
            return (
              <div
                key={path}
                className={`gn-xc-row ${toneOf(r)}${valid ? "" : " gn-tree-invalid"}${edit ? " gn-xc-dirty" : ""}${focus === path ? " gn-tree-hit" : ""}${opened.has(path) ? " gn-xc-open" : ""}`}
                ref={(el) => {
                  if (el && focus === path) el.scrollIntoView({ block: "nearest" })
                }}
              >
                <span className="gn-xc-name gn-xc-cell" onClick={(e) => clickOpen(path, e.currentTarget, !!title)}>
                  <button type="button" className={`gn-star${isFav(keys) ? " on" : ""}`} disabled={!control} title={control ? "Keep in Favorites" : "Favorites are set in Control"} onClick={(e) => {
                      e.stopPropagation()
                      void toggleFav(keys)
                    }}>
                    {isFav(keys) ? "★" : "☆"}
                  </button>
                  {favMode ? (
                    // A favourite opens where it lives: the columns down to its object, the value outlined.
                    <button
                      type="button"
                      className="gn-xc-goto"
                      title="Show it in its object"
                      onClick={(e) => {
                        e.stopPropagation()
                        setListMode(null)
                        setSel(keys.slice(0, -1))
                        setFocus(path)
                      }}
                    >
                      {shown}
                    </button>
                  ) : (
                    shown
                  )}
                  {/* Opened: where an inherited value comes from, and an include. */}
                  {opened.has(path) && title ? <span className="gn-xc-from">{title}</span> : null}
                </span>
                <span className="gn-xc-field">
                  {edit?.op === "unset" ? (
                    <input className="neon-input gn-xv faint" readOnly value="(default)" />
                  ) : choices ? (
                    <Select
                      size="xs"
                      className="gn-xv-select"
                      data={choices.includes(value) ? choices : [value, ...choices]}
                      value={value}
                      allowDeselect={false}
                      disabled={!canEdit}
                      onChange={(v) => v !== null && change(v)}
                      // Opened, the list hangs from the field: no gap, the same frame, a shadow below.
                      comboboxProps={{ withinPortal: true, offset: 0 }}
                      classNames={{ dropdown: "gn-xv-drop" }}
                    />
                  ) : (
                    <input className="neon-input gn-xv" readOnly={!canEdit} value={value} onChange={(e) => change(e.currentTarget.value)} />
                  )}
                </span>
                <span className="gn-xc-dim">{r.unit ?? ""}</span>
                <span className="gn-xc-dim gn-xc-cell" onClick={(e) => clickOpen(path, e.currentTarget, false)}>
                  {r.range ?? r.choices ?? ""}
                </span>
                {/* The file's comment for it (the lines just before it), whole when the row is opened. */}
                <span className="gn-xc-dim gn-xc-cell gn-xc-comment" onClick={(e) => clickOpen(path, e.currentTarget, false)}>
                  {opened.has(path) ? r.comment?.trim() ?? "" : (r.comment ?? "").replace(/\s+/g, " ").trim()}
                </span>
                <span className="gn-xc-bl">
                  <button type="button" className="gn-ops-key" title="Options" onClick={(e) => openMenu(e, itemOf(keys, r))}>
                    ⋯
                  </button>
                  {edit ? (
                    <button type="button" className="gn-linkbtn gn-unset" title="Undo this change (not saved yet)" onClick={() => setEdit(path, null)}>
                      ✕
                    </button>
                  ) : control && r.editable && r.override ? (
                    <button
                      type="button"
                      className="gn-linkbtn gn-unset"
                      title="Take this value out: back to the default's"
                      onClick={() => setEdit(path, { keys, value: "", original: r.value ?? "", range: r.range ?? null, op: "unset" })}
                    >
                      ↺
                    </button>
                  ) : null}
                  {/* cconfiged's BL (backtrack level), in words: own, or a default that many steps up. */}
                  <span className="gn-xc-src">{r.bl === 0 ? "own" : r.bl === 1 ? "default" : `default (${r.bl} up)`}</span>
                </span>
              </div>
            )
          })}
        </div>
      </div>
    </div>
  )
}
