import { Panel } from "@neon"

import { InUseChanged } from "./RunControl"
import { XcfgTree } from "./XcfgTree"

/**
 * The ECC configure file in use (the set the run control has selected), as an
 * editor taking the whole screen: cconfiged's tree, Find, double-click to edit
 * -- an inherited value becomes the object's own (override), ↺ takes one out --
 * Save backed up, and "Init to apply" with Revert when the ECC runs with the
 * file as it was. Another set is looked at in the ECC config tab.
 */
export function Configure({ name, control, inUseChanged }: { name: string | null; control: boolean; inUseChanged: boolean }) {
  return (
    <div className="gn-stack gn-configure">
      <Panel title={name ? `Configure · configure-${name}.xcfg` : "Configure"}>
        {inUseChanged ? <InUseChanged control={control} /> : null}
        {name ? (
          <XcfgTree step="configure" name={name} control={control} />
        ) : (
          <span className="faint">The run control has no ECC configuration selected (or has not answered yet).</span>
        )}
      </Panel>
    </div>
  )
}
