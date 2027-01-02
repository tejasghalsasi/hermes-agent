import { textWithoutReferenceLines } from '@/components/assistant-ui/reference-kinds'
import {
  type ChatMessage,
  type ChatMessagePart,
  chatMessageText,
  heldSubmissionIds,
  isTurnPrompt,
  normalizeWs
} from '@/lib/chat-messages'
import { sameToolCall } from '@/lib/chat-messages/coverage'
import { isLiveTailReplyId } from '@/lib/spoken-reply'

type ToolCall = Extract<ChatMessagePart, { type: 'tool-call' }>

/** A streamed bubble the store has not given a row to yet. */
const isLiveBubble = (message: ChatMessage): boolean =>
  message.role === 'assistant' && message.rowId === undefined && isLiveTailReplyId(message.id)

const callsOf = (message: ChatMessage): ToolCall[] => message.parts.filter(part => part.type === 'tool-call')

const hasWholeLines = (haystack: string, needle: string) => `\n${haystack}\n`.includes(`\n${needle}\n`)

/**
 * A fold carries sealed text verbatim as a text part, or inside Thinking when
 * the provider stored public commentary in `reasoning` (Codex Responses, #119716).
 */
export const foldCarriesText = (fold: ChatMessage, text: string) =>
  fold.parts.some(part =>
    part.type === 'text'
      ? textWithoutReferenceLines(part.text).trim() === text
      : part.type === 'reasoning' && hasWholeLines(part.text, text)
  )

/** The parts between the call at `after` and the next one: one response's prose and thoughts. */
function responseAfter(stored: ChatMessagePart[], after: number): ChatMessagePart[] {
  const next = stored.findIndex((part, index) => index > after && part.type === 'tool-call')

  return stored.slice(after + 1, next < 0 ? undefined : next)
}

/** `shown` is the prose the screen already drew for this response: one stored line covers one shown line. */
function holdsProse(response: ChatMessagePart[], shown: ChatMessagePart[], part: ChatMessagePart): boolean {
  if (part.type !== 'text' && part.type !== 'reasoning') {
    return false
  }

  const text = normalizeWs(part.text)

  // The store can be a few words ahead of the screen. The reverse is text only the screen has.
  const holding = (parts: ChatMessagePart[]) =>
    parts.filter(other => other.type === part.type && normalizeWs(other.text).startsWith(text)).length

  return holding(response) > holding(shown)
}

const samePrompt = (left: ChatMessage | undefined, right: ChatMessage | undefined): boolean =>
  Boolean(left && right) &&
  (left!.id === right!.id ||
    (left!.rowId !== undefined && left!.rowId === right!.rowId) ||
    (Boolean(left!.messageUid) && left!.messageUid === right!.messageUid) ||
    heldSubmissionIds(left!).some(id => heldSubmissionIds(right!).includes(id)) ||
    (left!.role === right!.role && chatMessageText(left!).trim() === chatMessageText(right!).trim()))

/** The stored assistant parts in order, the prompt each call answers, and where each part lives. */
function storedSteps(messages: ChatMessage[]) {
  const parts: ChatMessagePart[] = []
  const prompts = new Map<ChatMessagePart, ChatMessage>()
  const locations = new Map<ChatMessagePart, { message: ChatMessage; partIndex: number }>()
  let prompt: ChatMessage | undefined

  for (const message of messages) {
    if (isTurnPrompt(message)) {
      prompt = message
    } else if (message.role === 'assistant' && !isLiveBubble(message)) {
      message.parts.forEach((part, partIndex) => {
        parts.push(part)
        locations.set(part, { message, partIndex })
      })

      if (prompt) {
        callsOf(message).forEach(call => prompts.set(call, prompt!))
      }
    }
  }

  return { parts, prompts, locations }
}

type StoredSteps = ReturnType<typeof storedSteps>

function stableArgs(value: unknown): string {
  if (Array.isArray(value)) {
    return `[${value.map(stableArgs).join(',')}]`
  }

  if (value && typeof value === 'object') {
    const record = value as Record<string, unknown>

    return `{${Object.keys(record)
      .sort()
      .map(key => `${JSON.stringify(key)}:${stableArgs(record[key])}`)
      .join(',')}}`
  }

  return JSON.stringify(value)
}

/** Canonical arguments when either side actually carries some; empty/unknown args are compatible. */
function argsKey(part: ToolCall): string | undefined {
  let value: unknown = part.args

  if ((!value || typeof value !== 'object' || Object.keys(value).length === 0) && part.argsText) {
    try {
      value = JSON.parse(part.argsText)
    } catch {
      return undefined
    }
  }

  if (!value || typeof value !== 'object' || Object.keys(value).length === 0) {
    return undefined
  }

  return stableArgs(value)
}

/**
 * A hydrated stored bubble renames a repeated call id to its own synthetic id
 * (`call_0-<row>-1`), so an exact id match alone misses the second call. Match the same id and
 * compatible arguments, or the synthetic derived id with the same tool and known arguments.
 */
function sameStoredCall(stored: ToolCall, live: ToolCall): boolean {
  const storedArgs = argsKey(stored)
  const liveArgs = argsKey(live)

  if (storedArgs !== undefined && liveArgs !== undefined && storedArgs !== liveArgs) {
    return false
  }

  if (sameToolCall(stored, live)) {
    return true
  }

  return (
    Boolean(live.toolCallId) &&
    typeof stored.toolCallId === 'string' &&
    stored.toolCallId.startsWith(`${live.toolCallId}-`) &&
    stored.toolName === live.toolName &&
    storedArgs !== undefined &&
    liveArgs !== undefined
  )
}

/** Where a live call sits in the stored parts, or -1 while its step has no row. Ids can repeat across
 *  turns and within one live bubble, so the rows must hold more calls of that occurrence than the
 *  screen drew for earlier steps, and the stored one must answer a prompt the screen shows above the bubble. */
function storedCallAt(
  { parts, prompts }: StoredSteps,
  call: ToolCall,
  above: ChatMessage[],
  earlierLive: ToolCall[] = []
): number {
  const turn = above.findLastIndex(isTurnPrompt)

  const earlierCalls = [
    ...above.filter((row, index) => index < turn || isLiveBubble(row)).flatMap(callsOf),
    ...earlierLive
  ]
  const earlier = earlierCalls.filter(other => sameStoredCall(other, call)).length

  const visible = parts
    .map((part, index) => [part, index] as const)
    .filter(([part]) => part.type === 'tool-call' && sameStoredCall(part, call))
    .filter(([part]) => {
      const prompt = prompts.get(part)

      return !prompt || above.some(row => isTurnPrompt(row) && samePrompt(row, prompt))
    })

  if (visible.length <= earlier) {
    return -1
  }

  return visible[earlier][1]
}

interface StoredDraw {
  drawn: Set<number>
  storedByCall: Map<ToolCall, number>
  liveCalls: ToolCall[]
}

/** The parts of a live bubble that stored rows draw. */
function storedParts(live: ChatMessage, above: ChatMessage[], steps: StoredSteps): StoredDraw {
  const stored = steps.parts
  const liveCalls = callsOf(live)

  const positions = new Map<ToolCall, number>(
    liveCalls.map((call, index) => [call, storedCallAt(steps, call, above, liveCalls.slice(0, index))])
  )

  const partsAbove = above.slice(above.findLastIndex(isTurnPrompt) + 1).flatMap(message => message.parts)
  const lastAbove = partsAbove.findLast(part => part.type === 'tool-call')

  // The stored call the prose being looked at follows.
  let after = lastAbove ? stored.findLastIndex(part => sameToolCall(part, lastAbove)) : -1
  let shown = responseAfter(partsAbove, lastAbove ? partsAbove.lastIndexOf(lastAbove) : -1)

  const drawn = new Set<number>()
  const storedByCall = new Map<ToolCall, number>()

  live.parts.forEach((part, index) => {
    if (part.type === 'tool-call') {
      after = positions.get(part) ?? -1
      shown = []

      if (after >= 0) {
        drawn.add(index)
        storedByCall.set(part, after)
      }

      return
    }

    const earlier = shown
    shown = [...shown, part]

    const following = live.parts.slice(index).find(other => other.type === 'tool-call')
    const before = following ? (positions.get(following) ?? -1) : -1

    // Prose ahead of a stored call sits in that call's own row.
    const from = before >= 0 ? stored.findLastIndex((other, at) => at < before && other.type === 'tool-call') : after

    if ((before >= 0 || after >= 0) && holdsProse(responseAfter(stored, from), earlier, part)) {
      drawn.add(index)
    }
  })

  return { drawn, storedByCall, liveCalls }
}

/**
 * Take out of each live bubble what the stored rows already draw.
 *
 * A running turn's steps are stored one by one, while its live bubble holds a
 * step together with whatever streamed after it. Keeping the whole bubble drew
 * the stored step twice; dropping it whole lost text that has no row yet. The
 * call occurrence (id + arguments) is the proof: prose counts as stored only in
 * the response next to a stored call, so a line the model repeats at every step
 * survives. Results the stored row did not yet have are carried from the live
 * call into its own stored occurrence, even with a correction below the reply
 * or a page that no longer holds the prompt.
 *
 * The bubble is judged as the screen held it (`previous`), with every call it
 * had: a caller may already have taken a stored call off its front, or put the
 * owner's unsaved text in its place, and neither is a second copy of a step.
 */
export function withoutStoredLiveSteps(messages: ChatMessage[], previous: ChatMessage[]): ChatMessage[] {
  const steps = storedSteps(messages)

  if (!steps.parts.some(part => part.type === 'tool-call')) {
    return messages
  }

  const patches = new Map<ChatMessagePart, ToolCall>()
  const screens = new Map<string, { screen: ChatMessage; draw: StoredDraw }>()

  previous.forEach((screen, index) => {
    if (!isLiveBubble(screen)) {
      return
    }

    const draw = storedParts(screen, previous.slice(0, index), steps)

    screens.set(screen.id, { screen, draw })

    for (const call of draw.liveCalls) {
      const at = draw.storedByCall.get(call)
      const stored = at === undefined ? undefined : steps.parts[at]

      if (stored?.type === 'tool-call' && stored.result === undefined && call.result !== undefined) {
        patches.set(stored, call)
      }
    }
  })

  const patchFor = (call: ToolCall, screenCall: ToolCall | undefined, draw: StoredDraw): void => {
    if (!screenCall) {
      return
    }

    const at = draw.storedByCall.get(screenCall)
    const stored = at === undefined ? undefined : steps.parts[at]

    if (stored?.type !== 'tool-call' || stored.result !== undefined) {
      return
    }

    const source = call.result !== undefined ? call : screenCall.result !== undefined ? screenCall : undefined

    if (source) {
      patches.set(stored, source)
    }
  }

  let changed = false

  let next = messages.flatMap(message => {
    if (!isLiveBubble(message)) {
      return [message]
    }

    const known = screens.get(message.id)

    if (!known) {
      return [message]
    }

    const { screen, draw } = known
    const screenCalls = draw.liveCalls
    const calls = callsOf(message)
    const callPairs = new Map<ToolCall, ToolCall | undefined>()
    const used = new Set<number>()
    const sameCallShape =
      calls.length === screenCalls.length && calls.every((call, at) => sameStoredCall(call, screenCalls[at]))

    if (sameCallShape) {
      calls.forEach((call, at) => callPairs.set(call, screenCalls[at]))
    } else {
      for (const call of calls) {
        const at = screenCalls.findIndex((other, index) => !used.has(index) && sameStoredCall(call, other))

        if (at >= 0) {
          used.add(at)
          callPairs.set(call, screenCalls[at])
        } else {
          callPairs.set(call, undefined)
        }
      }
    }

    for (const [call, screenCall] of callPairs) {
      patchFor(call, screenCall, draw)
    }

    const samePartShape = (part: ChatMessagePart, other: ChatMessagePart): boolean => {
      if (part.type !== other.type) {
        return false
      }

      if (part.type === 'tool-call') {
        return sameStoredCall(part, other as ToolCall)
      }

      if (part.type === 'text' || part.type === 'reasoning') {
        return part === other || part.text === (other as typeof part).text
      }

      return part === other
    }
    const samePartsShape =
      message.parts.length === screen.parts.length &&
      message.parts.every((part, at) => samePartShape(part, screen.parts[at]))
    const drawnParts = new Set([...draw.drawn].map(at => screen.parts[at]))

    const drawnAt = (part: ChatMessagePart, at: number): boolean => {
      if (samePartsShape) {
        return draw.drawn.has(at)
      }

      if (part.type === 'tool-call') {
        const screenCall = callPairs.get(part)

        return screenCall !== undefined && draw.storedByCall.has(screenCall)
      }

      return drawnParts.has(part)
    }

    const parts = message.parts.filter((part, at) => !drawnAt(part, at))

    if (parts.length === message.parts.length) {
      return [message]
    }

    changed = true

    const empty = parts.every(part => part.type === 'text' && !part.text.trim())

    return empty && !message.error ? [] : [{ ...message, parts }]
  })

  if (patches.size > 0) {
    const byMessage = new Map<ChatMessage, Map<number, ToolCall>>()

    for (const [stored, live] of patches) {
      const location = steps.locations.get(stored)

      if (!location) {
        continue
      }

      let byPart = byMessage.get(location.message)

      if (!byPart) {
        byPart = new Map()
        byMessage.set(location.message, byPart)
      }

      byPart.set(location.partIndex, live)
    }

    if (byMessage.size > 0) {
      next = next.map(message => {
        const byPart = byMessage.get(message)

        if (!byPart) {
          return message
        }

        changed = true

        return {
          ...message,
          parts: message.parts.map((part, at) => {
            const live = byPart.get(at)

            if (!live || part.type !== 'tool-call' || part.result !== undefined) {
              return part
            }

            const { completedAt, isError, result, toolResultMetadata } = live

            return { ...part, completedAt, isError, result, toolResultMetadata } as ChatMessagePart
          })
        }
      })
    }
  }

  return changed ? next : messages
}
