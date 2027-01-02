'use client';

import { AlertDialog, Button } from '@radix-ui/themes';
import { AnimatePresence, motion } from 'framer-motion';
import {
  Check,
  Edit3,
  MessageSquare,
  MessageSquarePlus,
  PanelLeftClose,
  Plus,
  Trash2,
  X,
} from 'lucide-react';
import React, {
  memo,
  useEffect,
  useState,
  useSyncExternalStore,
} from 'react';

import { ConversationItem } from '@/lib/conversations';
import { cn } from '@/lib/utils';

interface ConversationSidebarProps {
  isOpen: boolean;
  onToggle: () => void;
  conversations: ConversationItem[];
  activeConversationId: string | null;
  onSelectConversation: (id: string) => void;
  onNewConversation: () => void;
  onDeleteConversation: (id: string) => Promise<void>;
  onRenameConversation: (id: string, newTitle: string) => Promise<void>;
  loading?: boolean;
}

// Shared clock for the date groups. The snapshot must be a stable value:
// returning Date.now() straight from getSnapshot makes every render look like a
// store change, so React re-renders until it throws "Maximum update depth
// exceeded". The store is filled on subscribe (after hydration, so the server
// and first client render agree) and refreshed once a minute so labels roll
// over at midnight.
let clockNow: number | null = null;

function subscribeToClock(onStoreChange: () => void) {
  clockNow = Date.now();
  onStoreChange();
  const timer = setInterval(() => {
    clockNow = Date.now();
    onStoreChange();
  }, 60_000);
  return () => clearInterval(timer);
}

function useClientTime(): number | null {
  return useSyncExternalStore(
    subscribeToClock,
    () => clockNow,
    () => null
  );
}

// Compact viewports render this sidebar as an overlay instead of an in-flow
// column, so the conversation itself is never squeezed into a narrow strip.
const COMPACT_VIEWPORT_QUERY = '(max-width: 767px)';

function subscribeToViewport(onStoreChange: () => void) {
  const query = window.matchMedia(COMPACT_VIEWPORT_QUERY);
  query.addEventListener('change', onStoreChange);
  return () => query.removeEventListener('change', onStoreChange);
}

function useIsCompactViewport(): boolean {
  return useSyncExternalStore(
    subscribeToViewport,
    () => window.matchMedia(COMPACT_VIEWPORT_QUERY).matches,
    () => false
  );
}

export function groupConversationsByDate(
  conversations: ConversationItem[],
  nowMs: number | null
): { label: string; items: ConversationItem[] }[] {
  if (!nowMs) {
    return conversations.length > 0
      ? [{ label: 'Conversations', items: conversations }]
      : [];
  }

  const groups: { label: string; items: ConversationItem[] }[] = [
    { label: 'Today', items: [] },
    { label: 'Yesterday', items: [] },
    { label: 'Previous 7 Days', items: [] },
    { label: 'Older', items: [] },
  ];

  const now = new Date(nowMs);
  const today = new Date(
    now.getFullYear(),
    now.getMonth(),
    now.getDate()
  ).getTime();
  const yesterday = today - 86400000;
  const last7Days = today - 7 * 86400000;

  for (const conv of conversations) {
    const time = new Date(conv.updated_at || conv.created_at).getTime();
    if (time >= today) {
      groups[0].items.push(conv);
    } else if (time >= yesterday) {
      groups[1].items.push(conv);
    } else if (time >= last7Days) {
      groups[2].items.push(conv);
    } else {
      groups[3].items.push(conv);
    }
  }

  return groups.filter((g) => g.items.length > 0);
}

export const ConversationSidebar = memo(function ConversationSidebar({
  isOpen,
  onToggle,
  conversations,
  activeConversationId,
  onSelectConversation,
  onNewConversation,
  onDeleteConversation,
  onRenameConversation,
  loading = false,
}: ConversationSidebarProps) {
  const mountedTime = useClientTime();
  const isCompact = useIsCompactViewport();
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editTitle, setEditTitle] = useState('');
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<ConversationItem | null>(
    null
  );
  const [deleteError, setDeleteError] = useState<string | null>(null);

  // Escape closes the overlay drawer, matching native app behavior.
  useEffect(() => {
    if (!isOpen || !isCompact) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onToggle();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [isOpen, isCompact, onToggle]);

  const startEditing = (conv: ConversationItem, e: React.MouseEvent) => {
    e.stopPropagation();
    setEditingId(conv.id);
    setEditTitle(conv.title || 'New Conversation');
  };

  const cancelEditing = (e?: React.MouseEvent) => {
    e?.stopPropagation();
    setEditingId(null);
    setEditTitle('');
  };

  const handleSaveRename = async (id: string, e?: React.FormEvent) => {
    e?.preventDefault();
    if (!editTitle.trim()) return;
    try {
      await onRenameConversation(id, editTitle.trim());
      setEditingId(null);
    } catch {
      // Handled in parent
    }
  };

  const requestDelete = (conv: ConversationItem, e: React.MouseEvent) => {
    e.stopPropagation();
    setDeleteError(null);
    setDeleteTarget(conv);
  };

  const closeDeleteDialog = (open: boolean) => {
    if (open || deletingId) return;
    setDeleteTarget(null);
    setDeleteError(null);
  };

  const confirmDelete = async () => {
    if (!deleteTarget) return;
    try {
      setDeleteError(null);
      setDeletingId(deleteTarget.id);
      await onDeleteConversation(deleteTarget.id);
      setDeleteTarget(null);
    } catch (err: unknown) {
      setDeleteError(
        err instanceof Error ? err.message : 'Failed to delete conversation.'
      );
    } finally {
      setDeletingId(null);
    }
  };

  const grouped = groupConversationsByDate(conversations, mountedTime);

  return (
    <>
    <AnimatePresence>
      {isOpen && (
        <>
          {isCompact && (
            <motion.div
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
              exit={{ opacity: 0 }}
              onClick={onToggle}
              className="fixed inset-0 z-40 bg-background/70 backdrop-blur-xs md:hidden"
              aria-hidden="true"
            />
          )}
          <motion.aside
            initial={isCompact ? { x: -24, opacity: 0 } : { width: 0, opacity: 0 }}
            animate={isCompact ? { x: 0, opacity: 1 } : { width: 236, opacity: 1 }}
            exit={isCompact ? { x: -24, opacity: 0 } : { width: 0, opacity: 0 }}
            transition={{ duration: 0.2 }}
            className={cn(
              'flex flex-col bg-card overflow-hidden relative',
              isCompact
                ? 'fixed inset-y-0 left-0 z-50 w-[min(88vw,320px)] border-r border-border shadow-2xl portrait:inset-0 portrait:w-full portrait:border-r-0 portrait:shadow-none'
                : 'h-full w-[236px] shrink-0 border-r border-border z-20'
            )}
            aria-label="Conversation history"
          >
          {/* Header */}
          <div className="h-11 px-3 flex items-center justify-between border-b border-border shrink-0">
            <div className="flex items-center gap-2 font-semibold text-sm text-foreground">
              <MessageSquare className="w-4 h-4 text-primary" />
              <span>Conversations</span>
            </div>
            <button
              onClick={onToggle}
              title={isCompact ? 'Close Conversations' : 'Collapse Conversations'}
              aria-label={
                isCompact ? 'Close Conversations' : 'Collapse Conversations'
              }
              className="p-2.5 md:p-1.5 rounded-md hover:bg-muted text-muted-foreground hover:text-foreground transition-colors cursor-pointer"
            >
              {isCompact ? (
                <X className="w-4 h-4" />
              ) : (
                <PanelLeftClose className="w-4 h-4" />
              )}
            </button>
          </div>

            {/* New Chat Button */}
            <div className="p-2 border-b border-border">
              <button
                onClick={() => {
                  onNewConversation();
                  if (isCompact) onToggle();
                }}
                className="w-full flex items-center justify-center gap-1.5 px-2.5 py-2 rounded-lg bg-primary text-primary-foreground font-medium text-sm shadow-sm hover:bg-primary/90 transition-all cursor-pointer"
              >
                <Plus className="w-4 h-4" />
                <span>New Chat</span>
              </button>
            </div>

            {/* Thread List */}
            <div className="flex-1 overflow-y-auto p-1.5 space-y-3">
              {loading && conversations.length === 0 ? (
                <div className="p-4 text-center text-xs text-muted-foreground">
                  Loading chats...
                </div>
              ) : conversations.length === 0 ? (
                <div className="p-4 text-center space-y-1.5">
                  <div className="w-9 h-9 rounded-full bg-muted/60 flex items-center justify-center mx-auto text-muted-foreground">
                    <MessageSquarePlus className="w-5 h-5" />
                  </div>
                  <p className="text-xs text-muted-foreground">
                    No conversations yet. Start a new chat!
                  </p>
                </div>
              ) : (
                grouped.map((group) => (
                  <div key={group.label} className="space-y-1">
                    <div className="px-1.5 py-0.5 text-[11px] font-semibold tracking-wider uppercase text-muted-foreground/70">
                      {group.label}
                    </div>
                    {group.items.map((conv) => {
                      const isActive = conv.id === activeConversationId;
                      const isEditing = conv.id === editingId;
                      const isDeleting = conv.id === deletingId;

                      if (isEditing) {
                        return (
                          <form
                            key={conv.id}
                            onSubmit={(e) => handleSaveRename(conv.id, e)}
                            className="flex items-center gap-1 px-1.5 py-1 bg-muted/70 rounded-lg border border-primary/30"
                          >
                            <input
                              type="text"
                              value={editTitle}
                              onChange={(e) => setEditTitle(e.target.value)}
                              autoFocus
                              className="flex-1 bg-transparent text-xs text-foreground focus:outline-none px-1"
                            />
                            <button
                              type="submit"
                              className="p-1 hover:text-success text-muted-foreground"
                              title="Save"
                            >
                              <Check className="w-3.5 h-3.5" />
                            </button>
                            <button
                              type="button"
                              onClick={cancelEditing}
                              className="p-1 hover:text-destructive text-muted-foreground"
                              title="Cancel"
                            >
                              <X className="w-3.5 h-3.5" />
                            </button>
                          </form>
                        );
                      }

                      return (
                        <div
                          key={conv.id}
                          onClick={() => {
                            onSelectConversation(conv.id);
                            if (isCompact) onToggle();
                          }}
                          className={cn(
                            'group relative flex items-center justify-between px-2.5 py-1.5 rounded-lg text-xs font-medium cursor-pointer transition-colors',
                            isActive
                              ? 'bg-primary/10 text-primary border border-primary/20'
                              : 'text-muted-foreground hover:text-foreground hover:bg-muted/50'
                          )}
                        >
                          <span className="truncate pr-2 select-none flex-1">
                            {conv.title || 'New Conversation'}
                          </span>

                          <div className="flex items-center gap-0.5 opacity-100 md:opacity-0 md:group-hover:opacity-100 group-focus-within:opacity-100 transition-opacity shrink-0">
                            <button
                              onClick={(e) => startEditing(conv, e)}
                              className="p-1 text-muted-foreground hover:text-foreground rounded hover:bg-background/80 cursor-pointer"
                              title="Rename"
                              aria-label="Rename conversation"
                            >
                              <Edit3 className="w-3.5 h-3.5" />
                            </button>
                            <button
                              onClick={(e) => requestDelete(conv, e)}
                              disabled={isDeleting}
                              className="p-1 text-muted-foreground hover:text-destructive rounded hover:bg-background/80 cursor-pointer"
                              title="Delete"
                              aria-label="Delete conversation"
                            >
                              <Trash2 className="w-3.5 h-3.5" />
                            </button>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                ))
              )}
            </div>
          </motion.aside>
        </>
      )}
    </AnimatePresence>

    <AlertDialog.Root
      open={deleteTarget !== null}
      onOpenChange={closeDeleteDialog}
    >
      <AlertDialog.Content maxWidth="420px">
        <AlertDialog.Title>Delete conversation?</AlertDialog.Title>
        <AlertDialog.Description size="2">
          &ldquo;{deleteTarget?.title || 'New Conversation'}&rdquo; and all of
          its messages will be permanently deleted. This cannot be undone.
        </AlertDialog.Description>
        {deleteError && (
          <p className="mt-3 text-xs text-destructive">{deleteError}</p>
        )}
        <div className="mt-4 flex justify-end gap-3">
          <AlertDialog.Cancel>
            <Button
              variant="soft"
              color="gray"
              disabled={Boolean(deletingId)}
              className="cursor-pointer"
            >
              Cancel
            </Button>
          </AlertDialog.Cancel>
          <AlertDialog.Action>
            <Button
              variant="solid"
              color="red"
              disabled={Boolean(deletingId)}
              className="cursor-pointer"
              onClick={(e) => {
                e.preventDefault();
                void confirmDelete();
              }}
            >
              {deletingId ? 'Deleting…' : 'Delete'}
            </Button>
          </AlertDialog.Action>
        </div>
      </AlertDialog.Content>
    </AlertDialog.Root>
    </>
  );
});
