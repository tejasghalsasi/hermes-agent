// Cross-window session-list sync. Each desktop window is its own renderer
// process with its own gateway socket and session store, so a mutation in one
// (e.g. a new chat started in the compact pop-out) never reaches another
// window. This bus pings every window to re-pull the shared session list; the
// data already lives in the backend, the other window just doesn't know to look.
const CHANNEL = 'hermes:sessions'

/** Targeted unread-flag update between Desktop windows (no backend round trip). */
export interface SessionUnreadPeerMessage {
  type: 'unread'
  owner: string
  id: string
  unread: boolean
  lastReadAt?: number | null
}

export type SessionUnreadPeerPayload = Omit<SessionUnreadPeerMessage, 'type'>

/** A sibling window deleted a project; peers drop it from local stores. */
export interface SessionProjectDeletedPeerMessage {
  type: 'project-deleted'
  owner: { connectionId: string | null; profile: string }
  projectId: string
}

export type SessionProjectDeletedPeerPayload = Omit<SessionProjectDeletedPeerMessage, 'type'>

const channel = typeof BroadcastChannel === 'undefined' ? null : new BroadcastChannel(CHANNEL)

function isUnreadPeerMessage(value: unknown): value is SessionUnreadPeerMessage {
  if (!value || typeof value !== 'object') {
    return false
  }

  const data = value as Record<string, unknown>

  return (
    data.type === 'unread' &&
    typeof data.owner === 'string' &&
    typeof data.id === 'string' &&
    typeof data.unread === 'boolean' &&
    (data.lastReadAt === undefined || data.lastReadAt === null || typeof data.lastReadAt === 'number')
  )
}

function isProjectDeletedPeerMessage(value: unknown): value is SessionProjectDeletedPeerMessage {
  if (!value || typeof value !== 'object') {
    return false
  }

  const data = value as { owner?: unknown; projectId?: unknown; type?: unknown }
  const owner = data.owner as { connectionId?: unknown; profile?: unknown } | null | undefined

  return (
    data.type === 'project-deleted' &&
    typeof data.projectId === 'string' &&
    !!owner &&
    typeof owner === 'object' &&
    (owner.connectionId === null || typeof owner.connectionId === 'string') &&
    typeof owner.profile === 'string'
  )
}

// A window that mutated the session list (created / titled a chat) tells the
// others to refresh. A BroadcastChannel never delivers to its own poster, so the
// caller refreshes locally as it already does.
export function broadcastSessionsChanged(): void {
  channel?.postMessage(1)
}

/**
 * Tell sibling windows about one already-applied unread write. They patch their
 * local rows directly instead of paying for a PATCH or a full list refresh.
 */
export function broadcastSessionUnread(message: SessionUnreadPeerPayload | SessionUnreadPeerMessage): void {
  channel?.postMessage('type' in message ? message : { type: 'unread', ...message })
}

/** Tell sibling windows which project was already removed from the local store. */
export function broadcastProjectDeleted(
  message: SessionProjectDeletedPeerPayload | SessionProjectDeletedPeerMessage
): void {
  channel?.postMessage('type' in message ? message : { type: 'project-deleted', ...message })
}

export function onSessionsChanged(handler: () => void): () => void {
  if (!channel) {
    return () => {}
  }

  const listener = (event: MessageEvent) => {
    // Legacy broadcast is the bare `1` ping; typed messages have their own listeners.
    if (event.data === 1) {
      handler()
    }
  }

  channel.addEventListener('message', listener)

  return () => channel.removeEventListener('message', listener)
}

export function onPeerUnread(handler: (message: SessionUnreadPeerMessage) => void): () => void {
  if (!channel) {
    return () => {}
  }

  const listener = (event: MessageEvent) => {
    if (isUnreadPeerMessage(event.data)) {
      handler(event.data)
    }
  }

  channel.addEventListener('message', listener)

  return () => channel.removeEventListener('message', listener)
}

export function onPeerProjectDeleted(
  handler: (message: SessionProjectDeletedPeerMessage) => void
): () => void {
  if (!channel) {
    return () => {}
  }

  const listener = (event: MessageEvent) => {
    if (isProjectDeletedPeerMessage(event.data)) {
      handler(event.data)
    }
  }

  channel.addEventListener('message', listener)

  return () => channel.removeEventListener('message', listener)
}
