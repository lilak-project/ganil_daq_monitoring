import { Select } from "@mantine/core"
import { useEffect, useState } from "react"
import { NoticeLine, Panel } from "@neon"

import { InUseChanged } from "./RunControl"
import { XcfgTree } from "./XcfgTree"

const IN_USE = ""

/**
 * The ECC configure file in use (the set the run control has selected), as an
 * editor taking the whole screen: cconfiged's tree, Find, double-click to edit
 * -- an inherited value becomes the object's own (override), ↺ takes one out --
 * Save backed up, and "Init to apply" with Revert when the ECC runs with the
 * file as it was. Any other .xcfg of configurefiles/ can be opened here too;
 * that edits the file only: the set in use is chosen in the RCC GUI.
 */
export function Configure({ name, control, inUseChanged }: { name: string | null; control: boolean; inUseChanged: boolean }) {
  const [files, setFiles] = useState<string[]>([])
  const [error, setError] = useState<string | null>(null)
  /** The other file opened, by its path in configurefiles/; empty: the one in use. */
  const [other, setOther] = useState(IN_USE)
  const list = () => {
    fetch("api/rcc/config-files")
      .then(async (r) => {
        const data = await r.json().catch(() => ({}))
        if (!r.ok) throw new Error(data.detail ?? r.statusText)
        setFiles((data.files as { path: string }[]).map((f) => f.path).filter((p) => p.endsWith(".xcfg")))
        setError(null)
      })
      .catch((err) => setError(`the other files could not be listed: ${err instanceof Error ? err.message : err}`))
  }
  useEffect(list, [])
  const shown = other || (name ? `configure-${name}.xcfg` : null)
  return (
    <div className="gn-stack gn-configure">
      <Panel
        title={shown ? `Configure · ${shown}` : "Configure"}
        actions={
          <Select
            size="xs"
            className="gn-xv-select gn-cfgpick"
            aria-label="File to open"
            searchable
            nothingFoundMessage="no such file"
            data={[{ value: IN_USE, label: name ? `In use: configure-${name}.xcfg` : "In use: none" }, ...files.map((p) => ({ value: p, label: p }))]}
            value={other}
            allowDeselect={false}
            onDropdownOpen={list}
            onClick={(e) => e.currentTarget.select()}   // typing then searches, not adds to the name shown
            onChange={(v) => v !== null && setOther(v)}
            comboboxProps={{ withinPortal: true, offset: 0 }}
            classNames={{ dropdown: "gn-xv-drop" }}
          />
        }
      >
        {error ? <NoticeLine tone="warn">{error}</NoticeLine> : null}
        {other ? <NoticeLine tone={null}>Edits are saved to this file. Which set the ECC uses is chosen in the RCC GUI.</NoticeLine> : null}
        {inUseChanged ? <InUseChanged control={control} /> : null}
        {other ? (
          <XcfgTree key={other} step="file" name={other} control={control} />
        ) : name ? (
          <XcfgTree key={name} step="configure" name={name} control={control} />
        ) : (
          <span className="faint">The run control has no ECC configuration selected (or has not answered yet).</span>
        )}
      </Panel>
    </div>
  )
}
