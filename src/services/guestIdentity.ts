export interface GuestIdentity { id: string }
export interface GuestStorage { getItem(key: string): string | null; setItem(key: string, value: string): void; removeItem(key: string): void }
export interface GuestGateway<T extends GuestIdentity = GuestIdentity> { getGuest(id: string): Promise<T>; createGuest(): Promise<T> }

const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i

export function isGuestUuid(value: unknown): value is string {
  return typeof value === 'string' && value === value.trim() && UUID_PATTERN.test(value)
}

export function requireGuestUuid(value: unknown): asserts value is string {
  if (!isGuestUuid(value)) throw new Error('A valid guest UUID is required before continuing. Refresh the page to restore your guest session.')
}

export function requireMatchingGuestUuid(expected: string, actual: unknown): asserts actual is string {
  requireGuestUuid(expected)
  requireGuestUuid(actual)
  if (expected.toLowerCase() !== actual.toLowerCase()) throw new Error('The uploaded video was associated with a different guest. No processing job was created.')
}

function assertGuest<T extends GuestIdentity>(guest: T, expectedId?: string): T {
  if (!guest || !isGuestUuid(guest.id)) throw new Error('Andaaz Se returned an invalid guest ID. Please retry the connection.')
  if (expectedId && guest.id.toLowerCase() !== expectedId.toLowerCase()) throw new Error('Andaaz Se returned a different guest ID than requested.')
  return guest
}

function safelyRemove(storage: GuestStorage, key: string) { try { storage.removeItem(key) } catch { /* Browser storage may be unavailable. */ } }
function safelyStore(storage: GuestStorage, key: string, id: string) { try { storage.setItem(key, id) } catch { /* Keep the validated identity available in memory for this visit. */ } }

export function createGuestResolver<T extends GuestIdentity>(gateway: GuestGateway<T>, storage: GuestStorage, key: string) {
  let pending: Promise<T> | undefined
  return (fallbackId?: string): Promise<T> => {
    if (!pending) {
      pending = (async () => {
        let stored: string | null = null
        try { stored = storage.getItem(key) } catch { /* Continue with the active session or create a guest. */ }
        if (stored && !isGuestUuid(stored)) safelyRemove(storage, key)

        // The session-scoped run is a useful recovery source if localStorage
        // was cleared between an upload and a refresh.
        const candidate = isGuestUuid(fallbackId) ? fallbackId : isGuestUuid(stored) ? stored : undefined
        if (candidate) {
          try {
            const existing = assertGuest(await gateway.getGuest(candidate), candidate)
            safelyStore(storage, key, existing.id)
            return existing
          } catch (error) {
            const status = error && typeof error === 'object' && 'status' in error ? (error as { status?: number }).status : undefined
            if (status !== 404 && status !== 422) throw error
            safelyRemove(storage, key)
          }
        }

        const created = assertGuest(await gateway.createGuest())
        safelyStore(storage, key, created.id)
        return created
      })().catch(error => { pending = undefined; throw error })
    }
    return pending
  }
}
