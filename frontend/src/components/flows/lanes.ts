import type { FlowTrace, TraceStep } from '../../api/flow'
import { layered } from '../architecture/layout'

type Place = { x: number; y: number; step: string | null }
const LEFT = 160
const COLUMN = 48
const ROW = 32

/** Bands per lane, columns by distance from the entry. Hops that share a cell stack, none overlap. */
export function laneLayout(trace: FlowTrace) {
  const lanes = [...trace.lanes].sort((a, b) => a.id === 'main' ? -1 : b.id === 'main' ? 1 : a.id.localeCompare(b.id))
  const columns = layered(trace.hops.map(hop => hop.id), trace.steps.filter(step => step.to && !step.shared && !step.cycle_ref).map(step => ({ source: step.from, target: step.to! })))
  const laneOf = new Map(trace.hops.map(hop => [hop.id, hop.lane]))
  const reachedBy = new Map<string, string>()
  for (const step of trace.steps) if (step.to && !step.shared && !reachedBy.has(step.to)) reachedBy.set(step.to, step.id)
  const cells = new Map<string, number>()
  const slot = new Map<string, number>()
  for (const node of [...columns.nodes].sort((a, b) => a.layer - b.layer || a.order - b.order)) {
    const cell = `${laneOf.get(node.key)}:${node.layer}`
    slot.set(node.key, cells.get(cell) ?? 0)
    cells.set(cell, (cells.get(cell) ?? 0) + 1)
  }
  let y = 0
  const bands = lanes.map(lane => {
    const rows = Math.max(1, ...[...cells].filter(([cell]) => cell.startsWith(`${lane.id}:`)).map(([, count]) => count))
    const band = { ...lane, y, height: rows * ROW + 8 }
    y += band.height
    return band
  })
  const top = new Map(bands.map(band => [band.id, band.y]))
  const places = new Map<string, Place>()
  for (const node of columns.nodes) {
    places.set(node.key, { x: LEFT + node.layer * COLUMN + 16, y: (top.get(laneOf.get(node.key) ?? 'main') ?? 0) + (slot.get(node.key) ?? 0) * ROW + 20, step: reachedBy.get(node.key) ?? null })
  }
  const edges = trace.steps.flatMap((step: TraceStep) => {
    const [from, to] = [places.get(step.from), step.to ? places.get(step.to) : undefined]
    return from && to ? [{ step, from, to }] : []
  })
  return { lanes: bands, places, edges, width: LEFT + Math.max(1, ...columns.nodes.map(node => node.layer + 1)) * COLUMN, height: y + 4 }
}
