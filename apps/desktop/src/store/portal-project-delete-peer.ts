import { agentSidebarKey, type AgentSidebarOwner } from '@/store/agent-sidebar-preferences'
import { deletePortalProject, dropPortalProjectSessions } from '@/store/portal-projects'
import { $portalProjectTrees } from '@/store/portal-project-trees'
import type { SessionProjectDeletedPeerMessage } from '@/store/session-sync'

/** Apply a sibling window's project deletion locally (no RPC, no watcher wait). */
export function applyPeerProjectDeleted(message: SessionProjectDeletedPeerMessage): void {
  const owner: AgentSidebarOwner = {
    connectionId: message.owner.connectionId ?? null,
    profile: message.owner.profile
  }

  deletePortalProject(owner, message.projectId)
  dropPortalProjectSessions(owner, message.projectId)

  const ownerKey = agentSidebarKey(owner)
  const currentTrees = $portalProjectTrees.get()
  const trees = currentTrees[ownerKey]

  if (trees && Object.hasOwn(trees, message.projectId)) {
    const { [message.projectId]: _dropped, ...rest } = trees
    $portalProjectTrees.set({ ...currentTrees, [ownerKey]: rest })
  }
}
