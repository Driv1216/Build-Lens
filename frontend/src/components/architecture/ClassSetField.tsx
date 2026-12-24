import { SelectField } from '../../ui'
import { useClassSet } from './useScope'
import { CLASS_SETS } from './words'

export function ClassSetField() {
  const [value, set] = useClassSet()
  return <SelectField label="Imports counted" value={value} onChange={event => set(event.target.value)}>{CLASS_SETS.map(item => <option key={item.value} value={item.value}>{item.text}</option>)}</SelectField>
}
