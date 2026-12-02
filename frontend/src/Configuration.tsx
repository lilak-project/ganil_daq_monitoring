import { Fragment, useEffect, useRef, useState } from "react"
import { Table } from "@mantine/core"
import { Command, Facts, NoticeLine, Panel } from "@neon"

import { InUseChanged } from "./RunControl"
import { XcfgTree } from "./XcfgTree"

type Parameter = { name: string; value?: string; type?: string; permission?: string; dynamic?: string }
type Equipment = {
  kind: string
  name: string
  parent: string
  attrs: Record<string, string>
  parameters: Parameter[]
  ecc_configs?: Record<string, string>
}
type Config = {
  path: string
  container: string
  text: string
  equipment: Equipment[]
  links: Record<string, string>[]
  parse_error?: string
}

/** The attributes worth a column; the rest show when the row is opened. */
const MAIN = ["hostname", "port", "executable_file", "log_level"]

/**
 * The configuration the run control has loaded (rccGetExperimentCfgFile),
 * read out of the container and laid out: which ECC configurations are in
 * use, every equipment with its parameters, and the links between them. The
 * raw XML is a press away.
 */
type EccFile = { step: string; name: string; path: string; text: string; binary?: boolean; size?: number }
type Listed = { path: string; size: number; mtime: number }

const humanBytes = (n: number) => (n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} kB` : `${(n / 1048576).toFixed(1)} MB`)

export function Configuration({
  path,
  eccConfig,
  eccChoices,
  control,
  inUseChanged,
  part,
}: {
  /** Which half: the RCC's own configuration (.rcc.xml), or the ECC's (.xcfg). */
  part: "rcc" | "ecc"
  path: string | null
  /** A file of the ECC set in use was saved while initialized: Init to apply. */
  inUseChanged?: boolean
  /** Editing is for a controller. */
  control: boolean
  eccConfig: Record<string, string> | null
  eccChoices: Record<string, string>[]
}) {
  const [config, setConfig] = useState<Config | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [open, setOpen] = useState<Set<string>>(new Set())
  const [raw, setRaw] = useState(false)
  const [file, setFile] = useState<EccFile | null>(null)
  const [fileError, setFileError] = useState<string | null>(null)
  /** The file as cconfiged shows it (defaults applied), or as written. */
  const [fileView, setFileView] = useState<"tree" | "text">("tree")
  /** What is being read, shown while it comes; and where the answer is, so a press brings it into view. */
  const [reading, setReading] = useState<string | null>(null)
  /** The ECC's other configuration sets, folded away until asked for: the selected one is what matters. */
  const [showSets, setShowSets] = useState(false)
  const answerRef = useRef<HTMLDivElement>(null)
  const openFile = async (step: string, name: string, show = false) => {
    setFileError(null)
    setReading(step === "file" ? name : `${step}-${name}.xcfg`)
    if (show) answerRef.current?.scrollIntoView({ block: "nearest", behavior: "smooth" })
    try {
      const answer = await fetch(`api/rcc/ecc-file?step=${encodeURIComponent(step)}&name=${encodeURIComponent(name)}`)
      const data = await answer.json()
      if (!answer.ok) throw new Error(data.detail ?? answer.statusText)
      setFile(data)
    } catch (err) {
      setFile(null)
      setFileError(String(err instanceof Error ? err.message : err))
    } finally {
      setReading(null)
    }
  }
  // The selected ECC configure file opens by itself, and again when the selection changes.
  useEffect(() => {
    if (part === "ecc" && eccConfig?.configure) void openFile("configure", eccConfig.configure)
  }, [eccConfig?.configure, part])
  // Every file of configurefiles/: listed on opening the tab, read when pressed.
  const [files, setFiles] = useState<{ base: string; files: Listed[]; where?: string } | null>(null)
  const [filesError, setFilesError] = useState<string | null>(null)
  const [filter, setFilter] = useState("")
  const listFiles = async () => {
    setFilesError(null)
    try {
      const answer = await fetch("api/rcc/config-files")
      const data = await answer.json()
      if (!answer.ok) throw new Error(data.detail ?? answer.statusText)
      setFiles(data)
    } catch (err) {
      setFilesError(String(err instanceof Error ? err.message : err))
    }
  }
  useEffect(() => {
    if (part === "ecc") void listFiles()
  }, [path, part])
  /** Any file of configurefiles/: an .xcfg opens as cconfiged's tree, the rest as text. */
  const openAny = async (rel: string) => {
    if (rel.endsWith(".xcfg")) {
      setFileView("tree")
      return openFile("file", rel)
    }
    setFileError(null)
    setReading(rel)
    try {
      const answer = await fetch(`api/rcc/config-file?name=${encodeURIComponent(rel)}`)
      const data = await answer.json()
      if (!answer.ok) throw new Error(data.detail ?? answer.statusText)
      setFile({ step: "file", name: rel, path: data.path, text: data.text ?? "", binary: data.binary, size: data.size })
      setFileView("text")
    } catch (err) {
      setFile(null)
      setFileError(String(err instanceof Error ? err.message : err))
    } finally {
      setReading(null)
    }
  }
  const shown = (files?.files ?? []).filter((f) => !filter || f.path.toLowerCase().includes(filter.toLowerCase()))
  const STEPS = ["describe", "prepare", "configure"]
  const same = (a: Record<string, string>, b: Record<string, string> | null) => !!b && STEPS.every((k) => a[k] === b[k])
  const sets = eccChoices.length ? eccChoices : eccConfig ? [eccConfig] : []
  const others = sets.filter((set) => !same(set, eccConfig))

  const load = async () => {
    setError(null)
    try {
      const answer = await fetch("api/rcc/config")
      const data = await answer.json()
      if (!answer.ok) throw new Error(data.detail ?? answer.statusText)
      setConfig(data)
    } catch (err) {
      setError(String(err instanceof Error ? err.message : err))
    }
  }
  // Read again whenever the run control loads another file.
  useEffect(() => {
    if (part === "rcc") void load()
  }, [path, part])

  const toggle = (name: string) =>
    setOpen((now) => {
      const next = new Set(now)
      if (next.has(name)) next.delete(name)
      else next.add(name)
      return next
    })
  const ecc = config?.equipment.find((e) => e.ecc_configs)

  return (
    <div className="gn-stack">
      {part === "rcc" ? (
      <>
      <Panel
        title="Loaded configuration"
        actions={
          <span className="gn-tags">
            <Command small onRun={() => void load()}>
              Read again
            </Command>
            <Command small on={raw} onRun={() => setRaw(!raw)}>
              Raw XML
            </Command>
          </span>
        }
      >
        <NoticeLine tone={error || config?.parse_error ? "warn" : null}>
          {error ?? config?.parse_error ?? (config ? `${config.equipment.length} equipment · ${config.links.length} links · read from ${config.container}` : "reading…")}
        </NoticeLine>
        <div className="gn-path">{config?.path ?? path ?? "—"}</div>
        {ecc?.ecc_configs ? (
          // What the .rcc.xml file says, which is not always what is selected now (ECC configuration, below).
          <Facts items={Object.entries(ecc.ecc_configs).map(([step, name]) => [`ECC ${step} · in this file`, <b key={step}>{name}</b>])} />
        ) : null}
        {/* The file as written, under its summary. */}
        {raw && config ? <pre className="gn-raw">{config.text}</pre> : null}
      </Panel>
      </>
      ) : null}

      {part === "ecc" ? (
      <>

      {/* The ECC's own configuration (.xcfg): the set the run control has selected, the other sets
          folded away. A press reads the file below; nothing is sent to the run control. */}
      <Panel
        title="ECC configuration"
        actions={
          others.length ? (
            <button type="button" className="neon-theme" onClick={() => setShowSets((v) => !v)}>
              {showSets ? "Selected only ▴" : `Other sets (${others.length}) ▾`}
            </button>
          ) : null
        }
      >
        <div className="gn-sub">Pressing a file opens it to read. Nothing is sent to the run control: the set in use is chosen in the RCC GUI.</div>
        {inUseChanged ? <InUseChanged control={control} /> : null}
        <div className="gn-ecc">
          {(showSets ? sets : sets.filter((set) => same(set, eccConfig))).map((set, i) => (
            <div key={i} className={`gn-eccset${same(set, eccConfig) ? " on" : ""}`}>
              <span className="gn-eccmark">{same(set, eccConfig) ? "selected" : ""}</span>
              {STEPS.map((step) =>
                set[step] ? (
                  <Command key={step} small on={file?.step === step && file?.name === set[step]} onRun={() => void openFile(step, set[step], true)}>
                    <span className="faint">{step} </span>
                    {set[step]}
                  </Command>
                ) : null,
              )}
            </div>
          ))}
        </div>
      </Panel>

      {/* Every file of the experiment's configurefiles/. */}
      <Panel
        title={`Configuration files${files ? ` · ${files.files.length}` : ""}`}
        actions={
          <span className="gn-tags">
            <input className="neon-input gn-find" placeholder="Filter by name" value={filter} onChange={(e) => setFilter(e.currentTarget.value)} />
            <Command small onRun={() => void listFiles()}>
              List again
            </Command>
          </span>
        }
      >
        <NoticeLine tone={filesError ? "warn" : null}>{filesError ?? (files ? `${files.base} · read on ${files.where ?? "the DAQ container"}` : "listing…")}</NoticeLine>
        <div className="gn-cfglist">
          {shown.map((f) => (
            <button
              key={f.path}
              type="button"
              className={`gn-cfgfile${file?.step === "file" && file.name === f.path ? " on" : ""}`}
              onClick={() => void openAny(f.path)}
              title={`${files!.base}/${f.path}`}
            >
              <span className="gn-cfgname">{f.path}</span>
              <span className="faint tabular">{humanBytes(f.size)}</span>
              <span className="faint tabular">{new Date(f.mtime * 1000).toLocaleString()}</span>
            </button>
          ))}
        </div>
      </Panel>

      {/* The file opened -- from the list, an ECC set, or Raw XML -- right under the list. */}
      <div ref={answerRef} className="gn-anchor" />
      {file || reading || fileError ? (
        <Panel title={file ? `File · ${file.name}` : "File"}>
          <NoticeLine tone={fileError ? "warn" : null}>{reading ? `reading ${reading}…` : fileError ?? file?.path}</NoticeLine>
          {/* An ECC set's file (step describe/prepare/configure) is always an .xcfg; a listed file by its name. */}
          {file && file.step === "file" && !file.name.endsWith(".xcfg") ? (
            file.binary ? (
              <span className="faint">A binary file ({humanBytes(file.size ?? 0)}): not shown.</span>
            ) : (
              <pre className="gn-raw">{file.text}</pre>
            )
          ) : file ? (
            <>
              <span className="gn-tags">
                <Command small on={fileView === "tree"} onRun={() => setFileView("tree")}>
                  Tree (as cconfiged)
                </Command>
                <Command small on={fileView === "text"} onRun={() => setFileView("text")}>
                  File as written
                </Command>
              </span>
              {fileView === "tree" ? <XcfgTree step={file.step} name={file.name} control={control} /> : <pre className="gn-raw">{file.text}</pre>}
            </>
          ) : null}
        </Panel>
      ) : null}
      </>
      ) : null}

      {config ? (
        <Panel title={`Equipment · ${config.equipment.length}`}>
          <Table highlightOnHover verticalSpacing={4} className="gn-filetable">
            <Table.Thead>
              <Table.Tr>
                <Table.Th w={170}>Name</Table.Th>
                <Table.Th w={90}>Kind</Table.Th>
                <Table.Th w={90}>In</Table.Th>
                {MAIN.map((k) => (
                  <Table.Th key={k}>{k.replace("_", " ")}</Table.Th>
                ))}
                <Table.Th w={90} className="gn-right">Parameters</Table.Th>
              </Table.Tr>
            </Table.Thead>
            <Table.Tbody>
              {config.equipment.map((item) => {
                const isOpen = open.has(item.name)
                const rest = Object.entries(item.attrs).filter(([k]) => !MAIN.includes(k) && k !== "configid")
                return (
                  <Fragment key={item.name}>
                    <Table.Tr className="gn-click" onClick={() => toggle(item.name)}>
                      <Table.Td className="gn-nowrap">
                        <span className="faint gn-caret">{isOpen ? "▾" : "▸"}</span>
                        <b>{item.name}</b>
                      </Table.Td>
                      <Table.Td>{item.kind}</Table.Td>
                      <Table.Td className="faint">{item.parent || "—"}</Table.Td>
                      {MAIN.map((k) => (
                        <Table.Td key={k} className="tabular">
                          {item.attrs[k] ?? <span className="faint">—</span>}
                        </Table.Td>
                      ))}
                      <Table.Td className="tabular gn-right">{item.parameters.length}</Table.Td>
                    </Table.Tr>
                    {isOpen ? (
                      <Table.Tr className="gn-detail">
                        <Table.Td colSpan={4 + MAIN.length}>
                          {rest.length ? <Facts items={rest.map(([k, v]) => [k, v])} /> : null}
                          <Table verticalSpacing={1} withRowBorders={false} className="gn-filetable">
                            <Table.Thead>
                              <Table.Tr>
                                <Table.Th>Parameter</Table.Th>
                                <Table.Th>Value</Table.Th>
                                <Table.Th>Type</Table.Th>
                                <Table.Th>Permission</Table.Th>
                                <Table.Th>Dynamic</Table.Th>
                              </Table.Tr>
                            </Table.Thead>
                            <Table.Tbody>
                              {item.parameters.map((p) => (
                                <Table.Tr key={p.name}>
                                  <Table.Td>{p.name}</Table.Td>
                                  <Table.Td className="tabular">
                                    <b>{p.value}</b>
                                  </Table.Td>
                                  <Table.Td className="faint">{p.type}</Table.Td>
                                  <Table.Td className="faint">{p.permission}</Table.Td>
                                  <Table.Td className="faint">{p.dynamic}</Table.Td>
                                </Table.Tr>
                              ))}
                            </Table.Tbody>
                          </Table>
                        </Table.Td>
                      </Table.Tr>
                    ) : null}
                  </Fragment>
                )
              })}
            </Table.Tbody>
          </Table>
        </Panel>
      ) : null}

      {config?.links.length ? (
        <Panel title={`Links · ${config.links.length}`}>
          <Table verticalSpacing={2} className="gn-filetable">
            <Table.Thead>
              <Table.Tr>
                <Table.Th>Link</Table.Th>
                <Table.Th>From</Table.Th>
                <Table.Th>To</Table.Th>
                <Table.Th>Port</Table.Th>
                <Table.Th className="gn-right">Buffer</Table.Th>
                <Table.Th className="gn-right">Depth</Table.Th>
              </Table.Tr>
            </Table.Thead>
            <Table.Tbody>
              {config.links.map((link) => (
                <Table.Tr key={link.name}>
                  <Table.Td>{link.name}</Table.Td>
                  <Table.Td>{link.source}</Table.Td>
                  <Table.Td>{link.destination}</Table.Td>
                  <Table.Td className="faint">{link.destination_port}</Table.Td>
                  <Table.Td className="tabular gn-right">{Number(link.buffer_size ?? 0).toLocaleString()}</Table.Td>
                  <Table.Td className="tabular gn-right">{link.depth}</Table.Td>
                </Table.Tr>
              ))}
            </Table.Tbody>
          </Table>
        </Panel>
      ) : null}
    </div>
  )
}
