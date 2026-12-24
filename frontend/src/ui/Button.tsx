import type { ComponentProps, MouseEvent } from 'react'

type Variant = 'primary' | 'secondary' | 'danger' | 'quiet'
type Props = Omit<ComponentProps<'button'>, 'aria-busy'> & {
  /** At most one primary button per region. */
  variant?: Variant
  /** Keeps the label and the focus, announces the state, and blocks a second activation. */
  busy?: boolean
}

export function Button({ variant = 'secondary', busy = false, className, onClick, type = 'button', ...rest }: Props) {
  function activate(event: MouseEvent<HTMLButtonElement>) {
    if (busy) { event.preventDefault(); event.stopPropagation(); return }
    onClick?.(event)
  }
  const classes = ['btn', variant === 'secondary' ? '' : `btn-${variant}`, className].filter(Boolean).join(' ')
  return <button {...rest} type={type} className={classes} onClick={activate}
    aria-busy={busy || undefined} aria-disabled={busy || undefined} />
}
