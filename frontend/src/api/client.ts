/** The `request(path, init)` form used by the API modules that predate `http.ts`. */
import { send } from './http'

export { ApiError } from './http'

export const requestResponse = send

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  return (await requestResponse(path, init)).json() as Promise<T>
}
