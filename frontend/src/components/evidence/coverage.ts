/** `coverage.structure` of a catalog or architecture run. Unknown keys are ignored. */
export type StructureCoverage = {
  recorded?: boolean
  unsupported_source_artifacts?: number | null
  unsupported_by_language?: Record<string, number> | null
  syntax_only_artifacts?: number | null
  syntax_only_by_language?: Record<string, number> | null
}

export function structureCoverage(coverage: Record<string, unknown> | null | undefined): StructureCoverage | null {
  const value = coverage?.structure
  return typeof value === 'object' && value !== null ? value as StructureCoverage : null
}

export function hasStructureGaps(value: StructureCoverage | null): boolean {
  return Boolean(value && (value.recorded === false || value.syntax_only_artifacts || value.unsupported_source_artifacts))
}
