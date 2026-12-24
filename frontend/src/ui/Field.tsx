import { useId, type ComponentProps, type ReactNode } from 'react'

type Shared = { label: ReactNode; hint?: ReactNode; error?: ReactNode; className?: string }
type ControlProps = { id: string; 'aria-describedby': string | undefined; 'aria-invalid': true | undefined }

/** Label, hint and error around one control. The render function receives the linking attributes. */
export function Field({ label, hint, error, className, children }: Shared & { children: (props: ControlProps) => ReactNode }) {
  const id = useId()
  const described = [hint ? `${id}-hint` : '', error ? `${id}-error` : ''].filter(Boolean).join(' ')
  return <div className={['field', className].filter(Boolean).join(' ')}>
    <label htmlFor={id}>{label}</label>
    {hint ? <p id={`${id}-hint`} className="field-hint">{hint}</p> : null}
    {children({ id, 'aria-describedby': described || undefined, 'aria-invalid': error ? true : undefined })}
    {error ? <p id={`${id}-error`} className="field-error" role="alert">{error}</p> : null}
  </div>
}

export function TextField({ label, hint, error, className, evidence, ...input }: Shared & Omit<ComponentProps<'input'>, 'id'> & {
  /** Monospace, for values copied from the repository or the record. */
  evidence?: boolean
}) {
  return <Field label={label} hint={hint} error={error} className={className}>
    {props => <input {...input} {...props} className={evidence ? 'evidence-input' : undefined} />}
  </Field>
}

export function TextArea({ label, hint, error, className, evidence, ...input }: Shared & Omit<ComponentProps<'textarea'>, 'id'> & { evidence?: boolean }) {
  return <Field label={label} hint={hint} error={error} className={className}>
    {props => <textarea {...input} {...props} className={evidence ? 'evidence-input' : undefined} />}
  </Field>
}

export function SelectField({ label, hint, error, className, children, ...select }: Shared & Omit<ComponentProps<'select'>, 'id'>) {
  return <Field label={label} hint={hint} error={error} className={className}>
    {props => <select {...select} {...props}>{children}</select>}
  </Field>
}
