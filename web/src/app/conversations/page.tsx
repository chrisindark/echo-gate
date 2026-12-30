'use client';

import { cn } from '@/lib/utils';
import {
  Box,
  Checkbox,
  Flex,
  Select,
  Slider,
  Text,
  TextArea,
} from '@radix-ui/themes';
import { AnimatePresence, motion } from 'framer-motion';
import {
  AlertCircle,
  AlertTriangle,
  Braces,
  Brain,
  ChevronDown,
  Clock,
  Code2,
  MessagesSquare,
  PanelLeftClose,
  PanelLeftOpen,
  Check,
  Pencil,
  RefreshCw,
  RotateCcw,
  Send,
  Settings2,
  Sparkles,
  Square,
  Tag,
  X,
} from 'lucide-react';
import Link from 'next/link';
import React, {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';

import { ConversationSidebar } from '@/components/conversation-sidebar';
import { MessageContent } from '@/components/chat/message-content';
import { ChatComposer } from '@/components/chat/chat-composer';
import { CopyButton } from '@/components/copy-button';
import { useMediaQuery } from '@/hooks/use-media-query';
import { takeChatHandoff } from '@/lib/chat-handoff';
import {
  CallerQuotaBadge,
  RoutingDiagnosticsBox,
} from '@/components/caller-diagnostics';
import { MaxTokensField } from '@/components/max-tokens-field';
import {
  buildGuardrailsPayload,
  type GuardrailUiMode,
  PrivacyDirectivesField,
} from '@/components/privacy-directives-field';
import {
  DEFAULT_MAX_TOKENS,
  clampMaxTokens,
  estimateMessageTokens,
  evaluateContextUsage,
  formatTokenCount,
} from '@/lib/tokens';
import { useStickToBottom } from '@/hooks/use-stick-to-bottom';
import { useApiKey } from '@/context/api-key-context';
import { useAuth } from '@/context/auth-context';
import { API_ROOT, errorMessageFrom } from '@/lib/api';
import {
  type CallerQuota,
  type RoutingDiagnostics,
  applyQuotaHeaders,
  enrichErrorWithDiagnostics,
  fetchCallerQuota,
  parseRoutingFromErrorPayload,
  parseRoutingHeaders,
} from '@/lib/caller-diagnostics';
import {
  AUTO_PROVIDER_ID,
  resolveDefaultProvider,
  resolveDefaultModel,
  buildAuthHeaders,
  formatProviderLabel,
  useModelCatalog,
} from '@/lib/providers';
import {
  ConversationItem,
  createConversation,
  deleteConversation,
  fetchConversations,
  getConversation,
  updateConversationMessage,
  updateConversationTitle,
} from '@/lib/conversations';

const SCHEMA_PRESETS = [
  {
    name: 'Summary & Key Points',
    schemaName: 'summary_response',
    schema: {
      type: 'object',
      properties: {
        summary: {
          type: 'string',
          description: 'Concise summary of the response',
        },
        key_points: {
          type: 'array',
          items: { type: 'string' },
          description: 'Key bullet points or takeaways',
        },
      },
      required: ['summary', 'key_points'],
      additionalProperties: false,
    },
  },
  {
    name: 'Entity Extraction',
    schemaName: 'entity_extraction',
    schema: {
      type: 'object',
      properties: {
        entities: {
          type: 'array',
          items: {
            type: 'object',
            properties: {
              name: { type: 'string' },
              category: { type: 'string' },
              confidence: { type: 'number' },
            },
            required: ['name', 'category'],
            additionalProperties: false,
          },
        },
      },
      required: ['entities'],
      additionalProperties: false,
    },
  },
  {
    name: 'Sentiment Analysis',
    schemaName: 'sentiment_analysis',
    schema: {
      type: 'object',
      properties: {
        sentiment: {
          type: 'string',
          enum: ['positive', 'neutral', 'negative'],
        },
        confidence: { type: 'number' },
        reasoning: { type: 'string' },
      },
      required: ['sentiment', 'confidence', 'reasoning'],
      additionalProperties: false,
    },
  },
];

interface CacheInfoType {
  cache_hit?: boolean;
  source?: string;
  score?: number;
  intent?: string;
  entity_tags?: string[];
  exact_hash?: string;
}

interface ChatTurnMessage {
  id: string;
  role: 'user' | 'assistant' | 'system';
  content: string;
  reasoningContent?: string;
  isThinkingOpen?: boolean;
  cacheStatus?: string | null;
  cacheInfo?: CacheInfoType | null;
  latency?: number | null;
  promptSavings?: string | null;
  modelUsed?: string;
  routing?: RoutingDiagnostics | null;
  isStreaming?: boolean;
  createdAt?: string;
  persisted?: boolean;
  isError?: boolean;
  retryReplaceFromId?: string;
  rollbackMessages?: ChatTurnMessage[];
}

interface SubmitOverrides {
  provider?: string;
  model?: string;
  temperature?: number;
  maxTokens?: number;
  stream?: boolean;
  thinking?: boolean;
  thinkingBudget?: number;
  promptOptimization?: boolean;
  disableLog?: boolean;
  redactPii?: boolean;
  guardrailsMode?: GuardrailUiMode;
  guardrailsInstruction?: string;
  responseFormatType?: 'text' | 'json_object' | 'json_schema';
  schemaName?: string;
  strictSchema?: boolean;
  schemaContent?: string;
  replaceFromIndex?: number;
  replaceFromMessageId?: string;
  bypassCache?: boolean;
  rollbackMessages?: ChatTurnMessage[];
}

interface SubmitOverrides {
  provider?: string;
  model?: string;
  temperature?: number;
  maxTokens?: number;
  stream?: boolean;
  thinking?: boolean;
  thinkingBudget?: number;
  promptOptimization?: boolean;
  disableLog?: boolean;
  redactPii?: boolean;
  guardrailsMode?: GuardrailUiMode;
  guardrailsInstruction?: string;
  responseFormatType?: 'text' | 'json_object' | 'json_schema';
  schemaName?: string;
  strictSchema?: boolean;
  schemaContent?: string;
}

export default function ChatPage() {
  const [prompt, setPrompt] = useState('');
  const [messages, setMessages] = useState<ChatTurnMessage[]>([]);
  const [loading, setLoading] = useState(false);
  const [quota, setQuota] = useState<CallerQuota | null>(null);
  const { apiKey, isSettingsOpen, setIsSettingsOpen } = useApiKey();
  const {
    user,
    accessToken,
    activeOrganizationId,
    isLoading: authLoading,
  } = useAuth();
  const prevOrgIdRef = useRef<number | null | undefined>(undefined);
  const {
    providers,
    modelsByProvider,
    modelMetadata,
    isLoading: isLoadingModels,
    error: modelsError,
    reload: reloadModels,
  } = useModelCatalog();

  // Conversation history state
  const [conversations, setConversations] = useState<ConversationItem[]>([]);
  const [activeConversationId, setActiveConversationId] = useState<
    string | null
  >(null);
  const activeConversationIdRef = useRef<string | null>(null);

  useEffect(() => {
    activeConversationIdRef.current = activeConversationId;
  }, [activeConversationId]);
  const [isConversationSidebarOpen, setIsConversationSidebarOpen] =
    useState(true);
  const [isSidebarReady, setIsSidebarReady] = useState(false);
  const [loadingConversations, setLoadingConversations] = useState(false);

  // A phone starts with the history drawer closed so the conversation gets the
  // full viewport. Resizing between compact and wide viewports restores the
  // appropriate default without fighting the user's in-viewport choice.
  useEffect(() => {
    const query = window.matchMedia('(max-width: 767px)');
    const sync = () => {
      setIsConversationSidebarOpen(!query.matches);
      setIsSidebarReady(true);
    };
    sync();
    query.addEventListener('change', sync);
    return () => query.removeEventListener('change', sync);
  }, []);

  // Settings state (driven dynamically by GET /api/v1/models)
  const [selectedProvider, setSelectedProvider] = useState<string>('');
  const [selectedModel, setSelectedModel] = useState<string>('');

  const activeProvider = useMemo(() => {
    if (selectedProvider && providers.includes(selectedProvider)) {
      return selectedProvider;
    }
    return resolveDefaultProvider(providers);
  }, [providers, selectedProvider]);

  const availableModels = useMemo(
    () => (activeProvider ? (modelsByProvider[activeProvider] ?? []) : []),
    [modelsByProvider, activeProvider]
  );

  const activeModel = useMemo(() => {
    if (selectedModel && availableModels.includes(selectedModel)) {
      return selectedModel;
    }
    return resolveDefaultModel(availableModels);
  }, [availableModels, selectedModel]);

  useEffect(() => {
    const controller = new AbortController();
    fetchCallerQuota({
      apiKey,
      accessToken,
      organizationId: activeOrganizationId,
      provider:
        activeProvider && activeProvider !== AUTO_PROVIDER_ID
          ? activeProvider
          : undefined,
      model: activeModel || undefined,
      signal: controller.signal,
    })
      .then((snapshot) => {
        if (snapshot) setQuota(snapshot);
      })
      .catch(() => {
        // Quota preview is advisory; chat responses still update it from headers.
      });
    return () => controller.abort();
  }, [
    apiKey,
    accessToken,
    activeOrganizationId,
    activeProvider,
    activeModel,
  ]);

  const [temperature, setTemperature] = useState<number>(0.7);
  const [maxTokens, setMaxTokens] = useState<number>(DEFAULT_MAX_TOKENS);
  const [dismissedWarningKey, setDismissedWarningKey] = useState<string | null>(
    null
  );
  const [stream, setStream] = useState<boolean>(true);
  const [thinking, setThinking] = useState<boolean>(false);
  const [thinkingBudget, setThinkingBudget] = useState<number>(2048);
  const [promptOptimization, setPromptOptimization] = useState<boolean>(true);
  const [disableLog, setDisableLog] = useState<boolean>(false);
  const [redactPii, setRedactPii] = useState<boolean>(false);
  const [guardrailsMode, setGuardrailsMode] = useState<GuardrailUiMode>('off');
  const [guardrailsInstruction, setGuardrailsInstruction] =
    useState<string>('');

  // Structured Output state
  const [responseFormatType, setResponseFormatType] = useState<
    'text' | 'json_object' | 'json_schema'
  >('text');
  const [schemaName, setSchemaName] = useState('summary_response');
  const [strictSchema, setStrictSchema] = useState(true);
  const [schemaContent, setSchemaContent] = useState(() =>
    JSON.stringify(SCHEMA_PRESETS[0].schema, null, 2)
  );
  const [schemaError, setSchemaError] = useState<string | null>(null);
  const [rawViewMap, setRawViewMap] = useState<Record<string, boolean>>({});
  const [editingMessageId, setEditingMessageId] = useState<string | null>(null);
  const [editingDraft, setEditingDraft] = useState<string>('');
  const [editError, setEditError] = useState<string | null>(null);
  const [elapsed, setElapsed] = useState(0);
  const [lastLatency, setLastLatency] = useState<number | null>(null);
  const isDesktopParams = useMediaQuery('(min-width: 1024px)');
  const handoffHandledRef = useRef(false);
  const submitMessageRef = useRef<
    ((rawText: string, overrides?: SubmitOverrides) => Promise<void>) | null
  >(null);

  const messagesEndRef = useRef<HTMLDivElement>(null);
  const abortControllerRef = useRef<AbortController | null>(null);

  const {
    containerRef: feedRef,
    isNearBottom,
    jumpToBottom,
  } = useStickToBottom([messages, loading]);

  useEffect(() => {
    if (!isSettingsOpen) return;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setIsSettingsOpen(false);
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [isSettingsOpen, setIsSettingsOpen]);

  // (scrolling is handled by useStickToBottom; jumpToBottom is used by the
  // "Jump to latest" pill below)

  const activeModelContextWindow = activeModel
    ? modelMetadata[activeModel]?.context_window
    : undefined;

  const estimatedConversationTokens = useMemo(
    () => estimateMessageTokens(messages, prompt),
    [messages, prompt]
  );

  const contextUsage = useMemo(
    () =>
      evaluateContextUsage(
        estimatedConversationTokens,
        activeModelContextWindow
      ),
    [estimatedConversationTokens, activeModelContextWindow]
  );

  const warningScopeKey = `${activeConversationId ?? 'new'}:${activeModel}`;
  const showContextWarning = Boolean(
    contextUsage &&
    (contextUsage.level === 'critical' ||
      (contextUsage.level === 'warning' &&
        dismissedWarningKey !== warningScopeKey))
  );

  useEffect(() => {
    if (!loading) return;
    const start = Date.now();
    const id = window.setInterval(() => setElapsed(Date.now() - start), 100);
    return () => window.clearInterval(id);
  }, [loading]);

  const handleSchemaChange = (value: string) => {
    setSchemaContent(value);
    try {
      JSON.parse(value);
      setSchemaError(null);
    } catch (err: unknown) {
      setSchemaError(err instanceof Error ? err.message : 'Invalid JSON');
    }
  };

  const formatSchema = () => {
    try {
      const parsed = JSON.parse(schemaContent);
      setSchemaContent(JSON.stringify(parsed, null, 2));
      setSchemaError(null);
    } catch (err: unknown) {
      setSchemaError(err instanceof Error ? err.message : 'Invalid JSON');
    }
  };

  const selectConversation = useCallback(
    async (conversationId: string) => {
      try {
        setLoading(true);
        const conv = await getConversation(
          conversationId,
          apiKey,
          accessToken,
          activeOrganizationId
        );
        activeConversationIdRef.current = conv.id;
        setActiveConversationId(conv.id);

        const mapped: ChatTurnMessage[] = conv.messages.map((m) => ({
          id: m.id,
          role: m.role,
          content: m.content,
          createdAt: m.created_at,
          persisted: true,
        }));
        setMessages(mapped);
        setEditingMessageId(null);
        setEditingDraft('');
        setEditError(null);

        window.history.replaceState({}, '', `/conversations?c=${conv.id}`);
      } catch (err) {
        console.error('Failed to load conversation:', err);
      } finally {
        setLoading(false);
      }
    },
    [apiKey, accessToken, activeOrganizationId]
  );

  const loadHash = useCallback(
    async (hash: string) => {
      setLoading(true);
      const startTime = performance.now();
      try {
        const res = await fetch(
          `${API_ROOT}/api/v1/gateway-requests/by-hash/${hash}`,
          {
            headers: buildAuthHeaders(
              apiKey,
              accessToken,
              activeOrganizationId
            ),
          }
        );
        const endTime = performance.now();
        const data = await res.json();
        if (!res.ok) {
          throw new Error(errorMessageFrom(data, `HTTP ${res.status}`));
        }

        const log = data.response || data.data;
        if (log) {
          let originalPrompt = log.query_text || '';
          const parts = originalPrompt.split('|user: ');
          if (parts.length > 1) {
            originalPrompt = parts.slice(1).join('|user: ');
          }

          const userMsg: ChatTurnMessage = {
            id: 'hash-user-' + hash,
            role: 'user',
            content: originalPrompt,
            persisted: false,
          };
          const assistantMsg: ChatTurnMessage = {
            id: 'hash-asst-' + hash,
            role: 'assistant',
            content: log.response_text || '',
            persisted: false,
            cacheStatus: 'DB RECOVERED',
            cacheInfo: {
              source: 'database',
              intent: log.intent,
              score: log.rerank_score,
              exact_hash: log.exact_hash,
            },
            latency: Math.round(endTime - startTime),
          };

          setMessages([userMsg, assistantMsg]);
          setActiveConversationId(null);
        }
      } catch (err: unknown) {
        console.error('Failed to load from DB:', err);
      } finally {
        setLoading(false);
      }
    },
    [apiKey, accessToken, activeOrganizationId]
  );

  // Load conversation list and check initial URL query params. A playground
  // handoff creates the thread and replays the prompt through the conversation
  // endpoint so caching (Redis/Qdrant) and the LLM provider path apply exactly
  // as they do for a manually typed turn.
  useEffect(() => {
    if (authLoading) return;
    let cancelled = false;
    const orgSwitched =
      prevOrgIdRef.current !== undefined &&
      prevOrgIdRef.current !== activeOrganizationId;
    prevOrgIdRef.current = activeOrganizationId;

    const loadConversationsList = async () => {
      setLoadingConversations(true);
      try {
        const list = await fetchConversations(
          apiKey,
          accessToken,
          activeOrganizationId
        );
        if (!cancelled) {
          setConversations(list);
          if (orgSwitched) {
            activeConversationIdRef.current = null;
            setActiveConversationId(null);
            setMessages([]);
            window.history.replaceState({}, '', '/conversations');
          }
        }
      } catch (err) {
        console.error('Failed to load initial conversations:', err);
        if (!cancelled && orgSwitched) {
          setConversations([]);
          activeConversationIdRef.current = null;
          setActiveConversationId(null);
          setMessages([]);
        }
      } finally {
        // Stop the sidebar spinner as soon as the list settles; restoring the
        // active thread below runs concurrently and must not hold it open.
        if (!cancelled) setLoadingConversations(false);
      }
    };

    const restoreRoute = async (listPromise: Promise<void>) => {
      try {
        const params = new URLSearchParams(window.location.search);
        const convParam = params.get('c');
        const hashParam = params.get('hash');

        if (convParam) {
          if (convParam !== activeConversationIdRef.current) {
            await selectConversation(convParam);
          }
        } else if (hashParam) {
          await loadHash(hashParam);
        } else if (
          params.get('handoff') === '1' &&
          !handoffHandledRef.current
        ) {
          handoffHandledRef.current = true;
          const payload = takeChatHandoff();
          // Let the list land first so the new thread prepends to the loaded
          // history instead of racing it.
          await listPromise;
          if (cancelled) return;
          if (payload) {
            setSelectedProvider(payload.provider ?? '');
            setSelectedModel(payload.model ?? '');
            setTemperature(payload.temperature);
            setMaxTokens(payload.maxTokens);
            setStream(payload.stream);
            setThinking(payload.thinking);
            setThinkingBudget(payload.thinkingBudget);
            setPromptOptimization(payload.promptOptimization);
            setDisableLog(payload.disableLog);
            setRedactPii(payload.redactPii);
            setGuardrailsMode(payload.guardrailsMode);
            setGuardrailsInstruction(payload.guardrailsInstruction);
            setResponseFormatType(payload.responseFormatType);
            setSchemaName(payload.schemaName);
            setStrictSchema(payload.strictSchema);
            setSchemaContent(payload.schemaContent);
            window.history.replaceState({}, '', '/conversations');
            void submitMessageRef.current?.(payload.prompt, {
              provider: payload.provider,
              model: payload.model,
              temperature: payload.temperature,
              maxTokens: payload.maxTokens,
              stream: payload.stream,
              thinking: payload.thinking,
              thinkingBudget: payload.thinkingBudget,
              promptOptimization: payload.promptOptimization,
              disableLog: payload.disableLog,
              redactPii: payload.redactPii,
              guardrailsMode: payload.guardrailsMode,
              guardrailsInstruction: payload.guardrailsInstruction,
              responseFormatType: payload.responseFormatType,
              schemaName: payload.schemaName,
              strictSchema: payload.strictSchema,
              schemaContent: payload.schemaContent,
            });
          } else {
            window.history.replaceState({}, '', '/conversations');
          }
        }
      } catch (err) {
        console.error('Failed to load initial conversation state:', err);
      }
    };

    const listPromise = loadConversationsList();
    void Promise.allSettled([listPromise, restoreRoute(listPromise)]);
    return () => {
      cancelled = true;
    };
  }, [
    authLoading,
    apiKey,
    accessToken,
    activeOrganizationId,
    selectConversation,
    loadHash,
  ]);

  const handleToggleConversationSidebar = useCallback(() => {
    setIsConversationSidebarOpen((prev) => !prev);
  }, []);

  const handleNewConversation = useCallback(() => {
    if (loading && abortControllerRef.current) {
      abortControllerRef.current.abort();
    }
    activeConversationIdRef.current = null;
    setActiveConversationId(null);
    setMessages([]);
    setPrompt('');
    setEditingMessageId(null);
    setEditingDraft('');
    setEditError(null);
    window.history.replaceState({}, '', '/conversations');
  }, [loading]);

  const handleDeleteConversation = useCallback(
    async (conversationId: string) => {
      await deleteConversation(
        conversationId,
        apiKey,
        accessToken,
        activeOrganizationId
      );
      setConversations((prev) => prev.filter((c) => c.id !== conversationId));
      if (activeConversationId === conversationId) {
        handleNewConversation();
      }
    },
    [
      apiKey,
      accessToken,
      activeOrganizationId,
      activeConversationId,
      handleNewConversation,
    ]
  );

  const handleRenameConversation = useCallback(
    async (conversationId: string, newTitle: string) => {
      const updated = await updateConversationTitle(
        conversationId,
        newTitle,
        apiKey,
        accessToken,
        activeOrganizationId
      );
      setConversations((prev) =>
        prev.map((c) => (c.id === conversationId ? updated : c))
      );
    },
    [apiKey, accessToken, activeOrganizationId]
  );

  const handleStopStreaming = () => {
    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
      abortControllerRef.current = null;
      setLoading(false);
      setMessages((prev) =>
        prev.map((m) => (m.isStreaming ? { ...m, isStreaming: false } : m))
      );
    }
  };

  const submitMessage = async (
    rawText: string,
    overrides: SubmitOverrides = {}
  ) => {
    const userText = rawText.trim();
    if (!userText || loading) return;

    const effectiveProvider =
      overrides.provider ??
      (activeProvider && activeProvider !== AUTO_PROVIDER_ID
        ? activeProvider
        : '');
    const effectiveModel = overrides.model ?? activeModel;
    if (!effectiveModel) return;

    const effectiveTemperature = overrides.temperature ?? temperature;
    const effectiveMaxTokens = clampMaxTokens(overrides.maxTokens ?? maxTokens);
    const effectiveStream = overrides.stream ?? stream;
    const effectiveThinking = overrides.thinking ?? thinking;
    const effectiveThinkingBudget = overrides.thinkingBudget ?? thinkingBudget;
    const effectivePromptOptimization =
      overrides.promptOptimization ?? promptOptimization;
    const effectiveDisableLog = overrides.disableLog ?? disableLog;
    const effectiveRedactPii = overrides.redactPii ?? redactPii;
    const effectiveGuardrailsMode = overrides.guardrailsMode ?? guardrailsMode;
    const effectiveGuardrailsInstruction =
      overrides.guardrailsInstruction ?? guardrailsInstruction;
    const effectiveResponseFormatType =
      overrides.responseFormatType ?? responseFormatType;
    const effectiveSchemaName = overrides.schemaName ?? schemaName;
    const effectiveStrictSchema = overrides.strictSchema ?? strictSchema;
    const effectiveSchemaContent = overrides.schemaContent ?? schemaContent;
    const replaceFromIndex = overrides.replaceFromIndex;
    const replaceFromMessageId = overrides.replaceFromMessageId;
    const bypassCache = Boolean(overrides.bypassCache);
    const rollbackMessages = overrides.rollbackMessages;

    setLoading(true);
    setEditingMessageId(null);
    setEditingDraft('');
    setEditError(null);

    let currentConvId = activeConversationId;
    if (!currentConvId) {
      try {
        const title =
          userText.length > 35 ? userText.slice(0, 35) + '...' : userText;
        const newConv = await createConversation(
          title,
          apiKey,
          accessToken,
          activeOrganizationId
        );
        currentConvId = newConv.id;
        activeConversationIdRef.current = currentConvId;
        setActiveConversationId(currentConvId);
        setConversations((prev) => [newConv, ...prev]);
        window.history.replaceState(
          {},
          '',
          `/conversations?c=${currentConvId}`
        );
      } catch (err) {
        console.error('Failed to auto-create conversation:', err);
      }
    }

    const userMsgId = replaceFromMessageId ?? 'user-' + Date.now();
    const userMsg: ChatTurnMessage = {
      id: userMsgId,
      role: 'user',
      content: userText,
      createdAt: new Date().toISOString(),
      persisted: Boolean(replaceFromMessageId),
    };

    const assistantMsgId = 'assistant-' + Date.now();
    const assistantMsg: ChatTurnMessage = {
      id: assistantMsgId,
      role: 'assistant',
      content: '',
      reasoningContent: '',
      modelUsed: effectiveModel,
      isStreaming: effectiveStream,
      isThinkingOpen: true,
      createdAt: new Date().toISOString(),
      persisted: false,
      retryReplaceFromId: replaceFromMessageId,
      rollbackMessages,
    };

    setMessages((prev) =>
      replaceFromIndex !== undefined
        ? [...prev.slice(0, replaceFromIndex), userMsg, assistantMsg]
        : [...prev, userMsg, assistantMsg]
    );

    const startTime = performance.now();
    const abortController = new AbortController();
    abortControllerRef.current = abortController;
    let requestRouting: RoutingDiagnostics | null = null;
    let turnSucceeded = false;

    const syncTailMessageIds = async (convId: string) => {
      try {
        const conv = await getConversation(
          convId,
          apiKey,
          accessToken,
          activeOrganizationId
        );
        if (activeConversationIdRef.current !== convId) return;
        const dbMsgs = conv.messages;
        if (dbMsgs.length < 2) {
          throw new Error('Persisted conversation has no recent turn to sync');
        }
        const dbUser = dbMsgs[dbMsgs.length - 2];
        const dbAssistant = dbMsgs[dbMsgs.length - 1];
        if (dbUser.role !== 'user' || dbAssistant.role !== 'assistant') {
          throw new Error(
            'Persisted conversation tail is not a user/assistant pair'
          );
        }

        setMessages((prev) =>
          prev.map((m) => {
            if (m.id === userMsgId) {
              return {
                ...m,
                id: dbUser.id,
                createdAt: dbUser.created_at,
                persisted: true,
              };
            }
            if (m.id === assistantMsgId) {
              return {
                ...m,
                id: dbAssistant.id,
                createdAt: dbAssistant.created_at,
                persisted: true,
                retryReplaceFromId: undefined,
                rollbackMessages: undefined,
              };
            }
            return m;
          })
        );
      } catch (syncErr) {
        console.error('Failed to sync persisted message IDs:', syncErr);
        setMessages((prev) =>
          prev.map((m) => {
            if (m.id === userMsgId) {
              return { ...m, persisted: false };
            }
            if (m.id === assistantMsgId) {
              return {
                ...m,
                persisted: false,
                retryReplaceFromId: undefined,
                rollbackMessages: undefined,
              };
            }
            return m;
          })
        );
      }
    };

    try {
      const headers: Record<string, string> = {
        'Content-Type': 'application/json',
        ...buildAuthHeaders(apiKey, accessToken, activeOrganizationId),
        ...(bypassCache ? { 'X-EchoGate-Cache': 'bypass' } : {}),
      };

      const guardrailsPayload = buildGuardrailsPayload(
        effectiveGuardrailsMode,
        effectiveGuardrailsInstruction
      );
      const bodyPayload: Record<string, unknown> = {
        ...(effectiveProvider && effectiveProvider !== AUTO_PROVIDER_ID
          ? { service_name: effectiveProvider }
          : {}),
        model: effectiveModel,
        message: userText,
        temperature: effectiveTemperature,
        max_tokens: effectiveMaxTokens,
        stream: effectiveStream,
        thinking: effectiveThinking,
        thinking_budget: effectiveThinking
          ? effectiveThinkingBudget
          : undefined,
        prompt_optimization: effectivePromptOptimization,
        disable_log: effectiveDisableLog,
        redact_pii: effectiveRedactPii,
        ...(replaceFromMessageId && currentConvId
          ? { replace_from_message_id: replaceFromMessageId }
          : {}),
        ...(guardrailsPayload !== undefined
          ? { guardrails: guardrailsPayload }
          : {}),
      };

      if (effectiveResponseFormatType === 'json_object') {
        bodyPayload.response_format = { type: 'json_object' };
      } else if (effectiveResponseFormatType === 'json_schema') {
        let parsedSchema: Record<string, unknown>;
        try {
          parsedSchema = JSON.parse(effectiveSchemaContent);
        } catch {
          setMessages((prev) =>
            prev.map((m) =>
              m.id === assistantMsgId
                ? {
                    ...m,
                    content:
                      'Error: Invalid JSON Schema syntax. Please correct schema in Settings.',
                    isStreaming: false,
                    isError: true,
                    retryReplaceFromId: replaceFromMessageId,
                    rollbackMessages,
                  }
                : m
            )
          );
          setLoading(false);
          return;
        }
        bodyPayload.response_format = {
          type: 'json_schema',
          json_schema: {
            name: effectiveSchemaName.trim() || 'structured_response',
            strict: effectiveStrictSchema,
            schema: parsedSchema,
          },
        };
      }

      const endpoint = currentConvId
        ? `${API_ROOT}/api/v1/conversations/${currentConvId}/chat`
        : `${API_ROOT}/api/v1/chat/completions`;

      const reqPayload = currentConvId
        ? bodyPayload
        : {
            ...bodyPayload,
            messages: [{ role: 'user', content: userText }],
          };

      const res = await fetch(endpoint, {
        method: 'POST',
        headers,
        body: JSON.stringify(reqPayload),
        signal: abortController.signal,
      });

      setQuota((prev) => applyQuotaHeaders(prev, res.headers));
      const routed = parseRoutingHeaders(res.headers);
      if (routed) {
        requestRouting = routed;
      }
      const cacheHeader = res.headers.get('X-Cache');
      const optSavings = res.headers.get('X-EchoGate-Prompt-Savings');

      if (!res.ok) {
        let errorMsg = `HTTP ${res.status}`;
        try {
          const errData = await res.json();
          errorMsg = errorMessageFrom(errData, errorMsg);
        } catch {
          // ignore
        }
        errorMsg = enrichErrorWithDiagnostics(
          errorMsg,
          res.status,
          res.headers
        );
        throw new Error(errorMsg);
      }

      const contentType = res.headers.get('content-type') || '';
      if (
        effectiveStream &&
        contentType.includes('text/event-stream') &&
        res.body
      ) {
        const reader = res.body.getReader();
        const decoder = new TextDecoder('utf-8');
        let buffer = '';
        let accumulatedText = '';
        let accumulatedReasoning = '';
        let latestCacheInfo: CacheInfoType | null = null;
        let latestCacheStatus = cacheHeader;

        // Coalesce high-frequency SSE chunks into one React update (and one
        // layout/scroll pass) per animation frame so large streams stay smooth.
        let pendingStreamFrame: number | null = null;
        let pendingStreamSnapshot: {
          content: string;
          reasoningContent: string;
          cacheStatus: string | null;
          cacheInfo: CacheInfoType | null;
          routing: RoutingDiagnostics | null;
        } | null = null;

        const flushStreamUpdate = () => {
          pendingStreamFrame = null;
          const snapshot = pendingStreamSnapshot;
          pendingStreamSnapshot = null;
          if (!snapshot) return;
          setMessages((prev) =>
            prev.map((m) =>
              m.id === assistantMsgId
                ? {
                    ...m,
                    content: snapshot.content,
                    reasoningContent: snapshot.reasoningContent,
                    cacheStatus: snapshot.cacheStatus,
                    cacheInfo: snapshot.cacheInfo,
                    routing: snapshot.routing,
                  }
                : m
            )
          );
        };

        const scheduleStreamUpdate = () => {
          pendingStreamSnapshot = {
            content: accumulatedText,
            reasoningContent: accumulatedReasoning,
            cacheStatus: latestCacheStatus,
            cacheInfo: latestCacheInfo,
            routing: requestRouting,
          };
          if (pendingStreamFrame !== null) return;
          pendingStreamFrame = requestAnimationFrame(flushStreamUpdate);
        };

        try {
          while (true) {
            const { done, value } = await reader.read();
            if (done) break;

            buffer += decoder.decode(value, { stream: true });
            const lines = buffer.split('\n');
            buffer = lines.pop() ?? '';

            for (const line of lines) {
              const trimmed = line.trim();
              if (!trimmed || !trimmed.startsWith('data:')) continue;

              const payloadStr = trimmed.slice(5).trim();
              if (payloadStr === '[DONE]') {
                break;
              }

              let chunk: Record<string, unknown>;
              try {
                chunk = JSON.parse(payloadStr) as Record<string, unknown>;
              } catch {
                // Ignore malformed chunk
                continue;
              }

              if (chunk.error && typeof chunk.error === 'object') {
                const streamErr = chunk.error as Record<string, unknown>;
                const streamRouting = parseRoutingFromErrorPayload(chunk);
                if (streamRouting) requestRouting = streamRouting;
                throw new Error(
                  typeof streamErr.message === 'string' &&
                    streamErr.message.trim()
                    ? streamErr.message
                    : 'Stream error'
                );
              }

              {
                const typedChunk = chunk as {
                  cache_info?: CacheInfoType & { cache_hit?: boolean };
                  choices?: Array<{
                    delta?: {
                      reasoning_content?: string;
                      content?: string;
                    };
                  }>;
                };

                if (typedChunk.cache_info) {
                  latestCacheInfo = typedChunk.cache_info;
                  latestCacheStatus = typedChunk.cache_info.cache_hit
                    ? 'HIT'
                    : 'MISS';
                }

                const delta = typedChunk.choices?.[0]?.delta;
                if (delta) {
                  if (delta.reasoning_content) {
                    accumulatedReasoning += delta.reasoning_content;
                  }
                  if (delta.content) {
                    accumulatedText += delta.content;

                    if (accumulatedText.startsWith(' thinking')) {
                      const closeIndex = accumulatedText.indexOf('</think>');
                      if (closeIndex !== -1) {
                        accumulatedReasoning = accumulatedText
                          .slice(7, closeIndex)
                          .trim();
                        accumulatedText = accumulatedText
                          .slice(closeIndex + 8)
                          .trim();
                      }
                    }
                  }

                  scheduleStreamUpdate();
                }
              }
            }
          }
        } finally {
          if (pendingStreamFrame !== null) {
            cancelAnimationFrame(pendingStreamFrame);
            pendingStreamFrame = null;
          }
          pendingStreamSnapshot = null;
        }

        const endTime = performance.now();
        const finalLatency = Math.round(endTime - startTime);
        setMessages((prev) =>
          prev.map((m) =>
            m.id === assistantMsgId
              ? {
                  ...m,
                  content: accumulatedText,
                  reasoningContent: accumulatedReasoning,
                  cacheStatus: latestCacheStatus,
                  cacheInfo: latestCacheInfo,
                  routing: requestRouting,
                  latency: finalLatency,
                  promptSavings: optSavings,
                  isStreaming: false,
                }
              : m
          )
        );
        setLastLatency(finalLatency);
        if (accumulatedText) {
          turnSucceeded = true;
        }
      } else {
        // Non-streaming response
        const data = await res.json();
        const endTime = performance.now();
        const latencyMs = Math.round(endTime - startTime);

        const respObj = data.response ?? data;
        let assistantContent = '';
        let assistantReasoning = '';
        let respCacheInfo: CacheInfoType | null = null;
        let respCacheStatus = cacheHeader;

        if (respObj.choices && respObj.choices.length > 0) {
          const msg = respObj.choices[0].message;
          const rawText = msg.content || '';
          assistantReasoning = msg.reasoning_content || '';

          if (rawText.startsWith(' thinking')) {
            const closeIndex = rawText.indexOf('</think>');
            if (closeIndex !== -1) {
              assistantReasoning = rawText.slice(7, closeIndex).trim();
              assistantContent = rawText.slice(closeIndex + 8).trim();
            } else {
              assistantContent = rawText;
            }
          } else {
            assistantContent = rawText;
          }
        }

        if (respObj.cache_info) {
          respCacheInfo = respObj.cache_info;
          respCacheStatus = respObj.cache_info.cache_hit ? 'HIT' : 'MISS';
        }

        setMessages((prev) =>
          prev.map((m) =>
            m.id === assistantMsgId
              ? {
                  ...m,
                  content: assistantContent,
                  reasoningContent: assistantReasoning,
                  cacheStatus: respCacheStatus,
                  cacheInfo: respCacheInfo,
                  routing: requestRouting,
                  latency: latencyMs,
                  promptSavings: optSavings,
                  isStreaming: false,
                }
              : m
          )
        );
        setLastLatency(latencyMs);
        if (assistantContent) {
          turnSucceeded = true;
        }
      }

      if (turnSucceeded) {
        setMessages((prev) =>
          prev.map((m) =>
            m.id === assistantMsgId
              ? {
                  ...m,
                  retryReplaceFromId: undefined,
                  rollbackMessages: undefined,
                }
              : m
          )
        );
      }
      if (turnSucceeded && currentConvId && !effectiveDisableLog) {
        await syncTailMessageIds(currentConvId);
      }
    } catch (err: unknown) {
      const errorMsg =
        err instanceof Error
          ? err.name === 'AbortError'
            ? 'Generation stopped by user.'
            : err.message
          : String(err);

      setMessages((prev) =>
        prev.map((m) =>
          m.id === assistantMsgId
            ? {
                ...m,
                content: m.content ? m.content : `Error: ${errorMsg}`,
                routing: requestRouting ?? m.routing,
                isStreaming: false,
                isError: true,
                retryReplaceFromId: replaceFromMessageId,
                rollbackMessages,
              }
            : m
        )
      );
    } finally {
      setLoading(false);
      abortControllerRef.current = null;
    }
  };

  useEffect(() => {
    submitMessageRef.current = submitMessage;
  });

  const handleSubmit = async () => {
    if (loading || !activeModel) return;
    const userText = prompt.trim();
    if (!userText) return;
    setPrompt('');
    await submitMessage(userText);
  };

  const handleStartEdit = (msg: ChatTurnMessage) => {
    if (loading) return;
    setEditingMessageId(msg.id);
    setEditingDraft(msg.content);
    setEditError(null);
  };

  const handleCancelEdit = () => {
    setEditingMessageId(null);
    setEditingDraft('');
    setEditError(null);
  };

  const handleSaveAssistantEdit = async (msg: ChatTurnMessage) => {
    const nextText = editingDraft.trim();
    if (
      !nextText ||
      loading ||
      !activeConversationId ||
      !msg.persisted ||
      disableLog
    ) {
      return;
    }
    setLoading(true);
    setEditError(null);
    try {
      const updated = await updateConversationMessage(
        activeConversationId,
        msg.id,
        nextText,
        apiKey,
        accessToken,
        activeOrganizationId
      );
      setMessages((prev) =>
        prev.map((m) =>
          m.id === msg.id
            ? {
                ...m,
                content: updated.content,
                createdAt: updated.created_at,
              }
            : m
        )
      );
      setEditingMessageId(null);
      setEditingDraft('');
    } catch (err: unknown) {
      setEditError(
        err instanceof Error ? err.message : 'Failed to update message'
      );
    } finally {
      setLoading(false);
    }
  };

  const handleApplyEdit = async (msg: ChatTurnMessage, msgIndex: number) => {
    const nextText = editingDraft.trim();
    if (!nextText || loading || !activeModel) return;
    const existingNext = messages[msgIndex + 1];
    const replaceFromMessageId = msg.persisted ? msg.id : undefined;
    const rollbackMessages = replaceFromMessageId
      ? (existingNext?.rollbackMessages ?? messages)
      : undefined;

    await submitMessage(nextText, {
      replaceFromIndex: msgIndex,
      replaceFromMessageId,
      bypassCache: true,
      rollbackMessages,
    });
  };

  const handleRetryAssistant = async (
    assistantMsg: ChatTurnMessage,
    assistantIndex: number
  ) => {
    if (loading || !activeModel) return;
    let userIndex = -1;
    for (let i = assistantIndex - 1; i >= 0; i -= 1) {
      if (messages[i].role === 'user') {
        userIndex = i;
        break;
      }
    }
    if (userIndex === -1) return;
    const userMsg = messages[userIndex];
    const replaceFromMessageId =
      assistantMsg.retryReplaceFromId ??
      (userMsg.persisted ? userMsg.id : undefined);
    const rollbackMessages =
      assistantMsg.rollbackMessages ??
      (replaceFromMessageId ? messages : undefined);

    await submitMessage(userMsg.content, {
      replaceFromIndex: userIndex,
      replaceFromMessageId,
      bypassCache: true,
      rollbackMessages,
    });
  };

  const handleRestoreMessages = (snapshot: ChatTurnMessage[]) => {
    if (loading) return;
    setEditingMessageId(null);
    setEditingDraft('');
    setEditError(null);
    setMessages(snapshot);
  };

  const isJsonText = (text: string) => {
    if (!text) return false;
    const trimmed = text.trim();
    if (!(
      (trimmed.startsWith('{') && trimmed.endsWith('}')) ||
      (trimmed.startsWith('[') && trimmed.endsWith(']'))
    )) {
      return false;
    }
    try {
      JSON.parse(trimmed);
      return true;
    } catch {
      return false;
    }
  };

  const formatJson = (text: string) => {
    try {
      return JSON.stringify(JSON.parse(text.trim()), null, 2);
    } catch {
      return text;
    }
  };

  return (
    <div className="flex-1 relative flex h-full overflow-hidden bg-background">
      {/* 1. Left Conversation History Sidebar */}
      <ConversationSidebar
        isOpen={isSidebarReady && isConversationSidebarOpen}
        onToggle={handleToggleConversationSidebar}
        conversations={conversations}
        activeConversationId={activeConversationId}
        onSelectConversation={selectConversation}
        onNewConversation={handleNewConversation}
        onDeleteConversation={handleDeleteConversation}
        onRenameConversation={handleRenameConversation}
        loading={loadingConversations}
      />

      {/* Main Chat View */}
      <main className="flex-1 flex flex-col h-full relative bg-background overflow-hidden min-w-0">
        {/* Conversations Top Bar */}
        <header className="h-10 md:h-11 border-b border-border bg-card/40 backdrop-blur-xs px-2 sm:px-2.5 flex items-center justify-between shrink-0 select-none">
          <div className="flex items-center gap-2 min-w-0">
            <button
              type="button"
              onClick={handleToggleConversationSidebar}
              className={cn(
                'p-1.5 rounded-lg border transition-colors flex items-center gap-1.5 text-xs font-medium cursor-pointer',
                isConversationSidebarOpen
                  ? 'bg-muted border-border/80 text-foreground'
                  : 'bg-card border-border/80 hover:bg-muted text-foreground'
              )}
              title={
                isConversationSidebarOpen
                  ? 'Collapse Conversations'
                  : 'Show Conversations'
              }
            >
              {isConversationSidebarOpen ? (
                <PanelLeftClose className="w-4 h-4 text-primary" />
              ) : (
                <PanelLeftOpen className="w-4 h-4" />
              )}
              <span className="hidden sm:inline">Chats</span>
            </button>
            <div className="flex items-center gap-2 min-w-0">
              <MessagesSquare className="w-4 h-4 text-primary shrink-0" />
              <span className="font-semibold text-sm text-foreground truncate max-w-[180px] sm:max-w-xs md:max-w-md">
                {conversations.find((c) => c.id === activeConversationId)
                  ?.title || 'New Conversation'}
              </span>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <div className="hidden sm:flex items-center gap-1.5 text-xs text-muted-foreground">
              <span className="font-mono px-2 py-0.5 rounded bg-muted/60 border border-border/60 text-[11px] text-foreground font-medium">
                {activeProvider && activeModel
                  ? `${formatProviderLabel(activeProvider)} / ${activeModel}`
                  : isLoadingModels
                    ? 'Loading models...'
                    : 'No models available'}
              </span>
              {contextUsage && (
                <span
                  title={`Estimated conversation context: ~${contextUsage.estimatedTokens.toLocaleString()} / ${contextUsage.contextWindow.toLocaleString()} tokens (${contextUsage.percent}%)`}
                  className={cn(
                    'font-mono px-2 py-0.5 rounded border text-[11px] font-medium flex items-center gap-1',
                    contextUsage.level === 'critical'
                      ? 'bg-destructive/10 text-destructive border-destructive/30'
                      : contextUsage.level === 'warning'
                        ? 'bg-warning-surface text-warning border-warning-border'
                        : 'bg-muted/60 text-muted-foreground border-border/60'
                  )}
                >
                  {contextUsage.level !== 'normal' && (
                    <AlertTriangle className="w-3 h-3 shrink-0" />
                  )}
                  ~{formatTokenCount(contextUsage.estimatedTokens)} /{' '}
                  {formatTokenCount(contextUsage.contextWindow)} ctx (
                  {contextUsage.percent}%)
                </span>
              )}
              <CallerQuotaBadge quota={quota} />
              {promptOptimization && (
                <span className="px-1.5 py-0.5 rounded bg-success-surface text-success border border-success-border text-[10px] font-medium flex items-center gap-1">
                  <Sparkles className="w-3 h-3" /> Opt
                </span>
              )}
            </div>

            {(loading || lastLatency !== null) && (
              <span
                className={cn(
                  'hidden sm:inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-medium',
                  loading
                    ? 'border-primary/30 bg-primary/10 text-primary'
                    : 'border-success-border bg-success-surface text-success'
                )}
                aria-live="polite"
                aria-atomic="true"
              >
                {loading ? (
                  <>
                    <span className="h-2 w-2 animate-pulse rounded-full bg-primary" />
                    Generating… {(elapsed / 1000).toFixed(1)}s
                  </>
                ) : (
                  <>
                    <span className="h-2 w-2 rounded-full bg-emerald-500" />
                    Complete · {lastLatency}ms
                  </>
                )}
              </span>
            )}

            <button
              type="button"
              onClick={() => setIsSettingsOpen(!isSettingsOpen)}
              className={cn(
                'px-2.5 py-1.5 rounded-lg border text-xs font-medium transition-all flex items-center gap-1.5 cursor-pointer',
                isSettingsOpen
                  ? 'bg-primary text-primary-foreground border-primary shadow-xs'
                  : 'bg-card border-border/80 hover:bg-muted text-foreground'
              )}
              title="Toggle Parameters"
            >
              <Settings2 className="w-4 h-4" />
              <span className="hidden sm:inline">Parameters</span>
            </button>
          </div>
        </header>

        {loading && (
          <div className="h-0.5 w-full overflow-hidden bg-primary/15">
            <motion.div
              className="h-full w-2/5 bg-primary"
              animate={{ x: ['-100%', '250%'] }}
              transition={{
                repeat: Infinity,
                duration: 1.3,
                ease: 'easeInOut',
              }}
            />
          </div>
        )}

        {/* Message Feed */}
        <div
          ref={feedRef}
          className="flex-1 overflow-y-auto px-2 py-2 sm:px-3 md:px-4 md:py-2.5 space-y-2.5 min-w-0"
          aria-busy={loading}
        >
          {messages.length === 0 && !loading && (
            <motion.div
              initial={{ opacity: 0, scale: 0.95 }}
              animate={{ opacity: 1, scale: 1 }}
              className="h-full min-h-[50vh] flex flex-col items-center justify-center text-center max-w-full md:max-w-md mx-auto space-y-2"
            >
              <div className="w-12 h-12 rounded-xl bg-primary/10 flex items-center justify-center text-primary mb-1 shadow-inner">
                <Sparkles className="w-6 h-6" />
              </div>
              <h2 className="text-xl font-bold">How can I help you?</h2>
              <p className="text-muted-foreground text-sm leading-normal">
                Send a message to start a multi-turn conversation. Echo Gate
                dynamically optimizes prompt tokens and leverages semantic
                caching.
              </p>
            </motion.div>
          )}

          <div className="max-w-5xl mx-auto space-y-2.5">
            {messages.map((msg, msgIndex) => {
              if (msg.role === 'user') {
                const isEditing = editingMessageId === msg.id;
                const hasLaterMessages = msgIndex < messages.length - 1;
                const canEditUser =
                  !disableLog &&
                  (Boolean(msg.persisted) ||
                    !activeConversationId ||
                    Boolean(messages[msgIndex + 1]?.isError));
                return (
                  <motion.div
                    key={msg.id}
                    initial={{ opacity: 0, y: 10 }}
                    animate={{ opacity: 1, y: 0 }}
                    className="flex flex-col items-end gap-1 min-w-0"
                  >
                    {isEditing ? (
                      <div className="w-full max-w-[96%] sm:max-w-[90%] rounded-lg rounded-tr-sm border border-primary/40 bg-card p-2 shadow-sm space-y-1.5">
                        <textarea
                          value={editingDraft}
                          onChange={(e) => setEditingDraft(e.target.value)}
                          onKeyDown={(e) => {
                            if (e.key === 'Escape') {
                              e.preventDefault();
                              handleCancelEdit();
                            } else if (
                              e.key === 'Enter' &&
                              (e.metaKey || e.ctrlKey)
                            ) {
                              e.preventDefault();
                              void handleApplyEdit(msg, msgIndex);
                            }
                          }}
                          rows={Math.min(
                            10,
                            Math.max(2, editingDraft.split('\n').length)
                          )}
                          autoFocus
                          aria-label="Edit prompt"
                          className="w-full resize-y rounded-lg border border-border bg-background px-2.5 py-1.5 text-sm text-foreground outline-none focus:ring-1 focus:ring-primary/50 leading-normal"
                        />
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="text-[11px] text-muted-foreground">
                            {hasLaterMessages
                              ? 'Bypasses cache · replaces later turns on success'
                              : 'Bypasses cache'}
                          </span>
                          <div className="flex items-center gap-1.5">
                            <button
                              type="button"
                              onClick={handleCancelEdit}
                              className="px-2.5 py-1 rounded-md border border-border text-xs font-medium text-muted-foreground hover:bg-muted hover:text-foreground transition-colors cursor-pointer"
                            >
                              Cancel
                            </button>
                            <button
                              type="button"
                              onClick={() =>
                                void handleApplyEdit(msg, msgIndex)
                              }
                              disabled={
                                loading || !activeModel || !editingDraft.trim()
                              }
                              className={cn(
                                'inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md text-xs font-medium transition-colors',
                                !loading && activeModel && editingDraft.trim()
                                  ? 'bg-primary text-primary-foreground hover:bg-primary/90 cursor-pointer'
                                  : 'bg-muted text-muted-foreground cursor-not-allowed'
                              )}
                            >
                              <Send className="w-3 h-3" />
                              Save &amp; Send
                            </button>
                          </div>
                        </div>
                      </div>
                    ) : (
                      <>
                        <div className="bg-primary text-primary-foreground px-3 py-1.5 sm:py-2 rounded-lg rounded-tr-sm max-w-[92%] sm:max-w-[88%] min-w-0 text-sm sm:text-base shadow-sm leading-normal whitespace-pre-wrap break-words [overflow-wrap:anywhere]">
                          {msg.content}
                        </div>
                        <div className="flex items-center gap-1">
                          {canEditUser && (
                            <button
                              type="button"
                              onClick={() => handleStartEdit(msg)}
                              disabled={loading}
                              title="Edit and replay prompt"
                              className="inline-flex items-center gap-1 rounded-md border border-transparent bg-transparent px-1.5 py-0.5 text-[11px] font-medium text-muted-foreground transition-colors hover:bg-muted hover:text-foreground disabled:opacity-50 disabled:cursor-not-allowed cursor-pointer"
                            >
                              <Pencil className="w-3 h-3" />
                              <span>Edit</span>
                            </button>
                          )}
                          <CopyButton
                            text={msg.content}
                            label="Copy prompt"
                            title="Copy prompt"
                            className="border-transparent bg-transparent px-1.5 py-0.5"
                          />
                        </div>
                      </>
                    )}
                  </motion.div>
                );
              }

              // Assistant message
              const isJson = isJsonText(msg.content);
              const formatted = isJson ? formatJson(msg.content) : null;
              const isRaw = rawViewMap[msg.id] ?? false;
              let precedingUser: ChatTurnMessage | undefined;
              for (let i = msgIndex - 1; i >= 0; i -= 1) {
                if (messages[i].role === 'user') {
                  precedingUser = messages[i];
                  break;
                }
              }
              const hasPrecedingUser = Boolean(precedingUser);
              const canRetryAssistant =
                !disableLog &&
                hasPrecedingUser &&
                (Boolean(msg.isError) ||
                  !activeConversationId ||
                  Boolean(msg.retryReplaceFromId) ||
                  Boolean(precedingUser?.persisted));
              const canEditAssistant = Boolean(
                msg.persisted &&
                !msg.isError &&
                !msg.isStreaming &&
                !disableLog &&
                activeConversationId
              );
              const isEditingAssistant = editingMessageId === msg.id;

              return (
                <motion.div
                  key={msg.id}
                  initial={{ opacity: 0, y: 10 }}
                  animate={{ opacity: 1, y: 0 }}
                  className="flex justify-start w-full"
                >
                  <div
                    className={cn(
                      'bg-card border px-2.5 py-2 sm:px-3 sm:py-2.5 rounded-lg rounded-tl-sm shadow-sm w-full min-w-0 space-y-2',
                      msg.isError ? 'border-destructive/40' : 'border-border'
                    )}
                  >
                    {/* Metadata Header Badges */}
                    {(msg.cacheStatus ||
                      msg.latency !== null ||
                      msg.promptSavings ||
                      msg.modelUsed) && (
                      <div className="flex flex-wrap items-center gap-1.5 text-xs font-medium pb-1.5 border-b border-border/50">
                        {msg.cacheStatus && (
                          <div
                            className={cn(
                              'px-2 py-0.5 rounded-md flex items-center gap-1.5 border',
                              msg.cacheStatus === 'HIT' ||
                                msg.cacheStatus === 'DB RECOVERED'
                                ? 'bg-success-surface text-success border-success-border'
                                : 'bg-warning-surface text-warning border-warning-border'
                            )}
                          >
                            <span
                              className={cn(
                                'w-1.5 h-1.5 rounded-full',
                                msg.cacheStatus === 'HIT' ||
                                  msg.cacheStatus === 'DB RECOVERED'
                                  ? 'bg-emerald-500'
                                  : 'bg-amber-500'
                              )}
                            />
                            {msg.cacheStatus === 'HIT'
                              ? 'CACHE HIT'
                              : msg.cacheStatus === 'DB RECOVERED'
                                ? 'DB RECOVERED'
                                : 'CACHE MISS'}
                          </div>
                        )}

                        {msg.latency !== undefined && msg.latency !== null && (
                          <div className="px-2 py-0.5 rounded-md bg-info-surface text-info border border-info-border flex items-center gap-1">
                            <Clock className="w-3 h-3" />
                            {msg.latency}ms
                          </div>
                        )}

                        {msg.promptSavings && (
                          <div
                            title={msg.promptSavings}
                            className="px-2 py-0.5 rounded-md bg-warning-surface text-warning border border-warning-border flex items-center gap-1"
                          >
                            <Sparkles className="w-3 h-3" />
                            {msg.promptSavings}
                          </div>
                        )}

                        {msg.modelUsed && (
                          <div className="px-2 py-0.5 rounded-md bg-violet-surface text-violet border border-violet-border">
                            {msg.modelUsed}
                          </div>
                        )}
                      </div>
                    )}

                    {/* Semantic Match Metadata Box */}
                    {msg.cacheInfo &&
                      (msg.cacheStatus === 'HIT' ||
                        msg.cacheStatus === 'DB RECOVERED') && (
                        <div className="bg-muted/50 rounded-lg p-2 text-xs border border-border/50">
                          <div className="flex items-center gap-1 text-muted-foreground font-semibold mb-1 uppercase tracking-wider text-[10px]">
                            <Tag className="w-3.5 h-3.5" /> Semantic Cache Match
                          </div>
                          <div className="grid grid-cols-2 gap-1.5 text-muted-foreground text-[11px]">
                            <div>
                              <span className="opacity-70">Intent:</span>{' '}
                              <span className="text-foreground">
                                {msg.cacheInfo.intent || 'N/A'}
                              </span>
                            </div>
                            <div>
                              <span className="opacity-70">Score:</span>{' '}
                              <span className="text-foreground">
                                {msg.cacheInfo.score
                                  ? msg.cacheInfo.score.toFixed(4)
                                  : 'Exact'}
                              </span>
                            </div>
                          </div>
                        </div>
                      )}

                    <RoutingDiagnosticsBox
                      routing={msg.routing ?? null}
                      className="mb-2"
                    />

                    {/* Thinking / Reasoning Accordion */}
                    {msg.reasoningContent && (
                      <div className="rounded-xl border border-violet-border bg-violet-surface overflow-hidden">
                        <button
                          type="button"
                          onClick={() => {
                            setMessages((prev) =>
                              prev.map((m) =>
                                m.id === msg.id
                                  ? {
                                      ...m,
                                      isThinkingOpen: !(
                                        m.isThinkingOpen ?? true
                                      ),
                                    }
                                  : m
                              )
                            );
                          }}
                          className="w-full px-2.5 py-1.5 flex items-center justify-between text-xs text-violet hover:bg-violet-surface transition-colors cursor-pointer select-none"
                        >
                          <div className="flex items-center gap-2">
                            <Brain className="w-4 h-4 text-violet" />
                            <span className="font-medium">
                              Thinking Process
                            </span>
                          </div>
                          <div className="flex items-center gap-1.5 text-violet text-[11px]">
                            <span>
                              {
                                msg.reasoningContent
                                  .trim()
                                  .split(/\s+/)
                                  .filter(Boolean).length
                              }{' '}
                              words
                            </span>
                            <ChevronDown
                              className={cn(
                                'w-3.5 h-3.5 transition-transform',
                                (msg.isThinkingOpen ?? true) && 'rotate-180'
                              )}
                            />
                          </div>
                        </button>

                        <AnimatePresence initial={false}>
                          {(msg.isThinkingOpen ?? true) && (
                            <motion.div
                              initial={{ height: 0, opacity: 0 }}
                              animate={{ height: 'auto', opacity: 1 }}
                              exit={{ height: 0, opacity: 0 }}
                              transition={{ duration: 0.2 }}
                            >
                              <div className="px-2.5 py-2 border-t border-violet-border text-xs text-violet whitespace-pre-wrap font-mono leading-normal bg-violet-surface max-h-56 overflow-y-auto">
                                {msg.reasoningContent}
                                {msg.isStreaming && (
                                  <motion.span
                                    animate={{ opacity: [1, 0, 1] }}
                                    transition={{
                                      repeat: Infinity,
                                      duration: 0.8,
                                    }}
                                    className="inline-block w-1.5 h-3.5 ml-1 bg-violet-400 align-middle rounded-xs"
                                  />
                                )}
                              </div>
                            </motion.div>
                          )}
                        </AnimatePresence>
                      </div>
                    )}

                    {/* Assistant Content Output */}
                    {isEditingAssistant ? (
                      <div className="space-y-2">
                        <textarea
                          value={editingDraft}
                          onChange={(e) => setEditingDraft(e.target.value)}
                          onKeyDown={(e) => {
                            if (e.key === 'Escape') {
                              e.preventDefault();
                              handleCancelEdit();
                            } else if (
                              e.key === 'Enter' &&
                              (e.metaKey || e.ctrlKey)
                            ) {
                              e.preventDefault();
                              void handleSaveAssistantEdit(msg);
                            }
                          }}
                          rows={Math.min(
                            12,
                            Math.max(3, editingDraft.split('\n').length)
                          )}
                          autoFocus
                          aria-label="Edit response"
                          className="w-full resize-y rounded-lg border border-border bg-background px-2.5 py-1.5 text-sm text-foreground outline-none focus:ring-1 focus:ring-primary/50 leading-normal"
                        />
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="text-[11px] text-muted-foreground">
                            Saves this response in place without re-running the
                            model
                          </span>
                          <div className="flex items-center gap-1.5">
                            <button
                              type="button"
                              onClick={handleCancelEdit}
                              className="px-2.5 py-1 rounded-md border border-border text-xs font-medium text-muted-foreground hover:bg-muted hover:text-foreground transition-colors cursor-pointer"
                            >
                              Cancel
                            </button>
                            <button
                              type="button"
                              onClick={() => void handleSaveAssistantEdit(msg)}
                              disabled={loading || !editingDraft.trim()}
                              className={cn(
                                'inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md text-xs font-medium transition-colors',
                                !loading && editingDraft.trim()
                                  ? 'bg-primary text-primary-foreground hover:bg-primary/90 cursor-pointer'
                                  : 'bg-muted text-muted-foreground cursor-not-allowed'
                              )}
                            >
                              <Check className="w-3 h-3" />
                              Save
                            </button>
                          </div>
                        </div>
                        {editError && (
                          <p className="text-xs text-destructive">
                            {editError}
                          </p>
                        )}
                      </div>
                    ) : msg.isStreaming && !msg.content ? (
                      <div className="flex gap-1.5 items-center text-muted-foreground py-2">
                        <motion.div
                          animate={{ opacity: [0.4, 1, 0.4] }}
                          transition={{ repeat: Infinity, duration: 1.2 }}
                          className="w-2 h-2 rounded-full bg-primary/60"
                        />
                        <motion.div
                          animate={{ opacity: [0.4, 1, 0.4] }}
                          transition={{
                            repeat: Infinity,
                            duration: 1.2,
                            delay: 0.2,
                          }}
                          className="w-2 h-2 rounded-full bg-primary/60"
                        />
                        <motion.div
                          animate={{ opacity: [0.4, 1, 0.4] }}
                          transition={{
                            repeat: Infinity,
                            duration: 1.2,
                            delay: 0.4,
                          }}
                          className="w-2 h-2 rounded-full bg-primary/60"
                        />
                      </div>
                    ) : isJson && !isRaw && formatted ? (
                      <div className="space-y-2">
                        <div className="flex items-center justify-between text-xs pb-1 border-b border-border/50">
                          <span className="text-muted-foreground flex items-center gap-1 font-medium">
                            <Braces className="w-3.5 h-3.5 text-primary" />{' '}
                            Structured JSON
                          </span>
                          <div className="flex items-center gap-1">
                            {!msg.isStreaming && msg.rollbackMessages && (
                              <button
                                type="button"
                                onClick={() =>
                                  handleRestoreMessages(msg.rollbackMessages!)
                                }
                                disabled={loading}
                                title="Restore previous messages from before failed replay"
                                className="px-2 py-0.5 rounded bg-muted/70 hover:bg-muted text-[11px] text-foreground flex items-center gap-1 disabled:opacity-50 disabled:cursor-not-allowed cursor-pointer"
                              >
                                <RotateCcw className="w-3 h-3" />
                                Restore
                              </button>
                            )}
                            {canEditAssistant && (
                              <button
                                type="button"
                                onClick={() => handleStartEdit(msg)}
                                disabled={loading}
                                title="Edit saved response"
                                className="px-2 py-0.5 rounded bg-muted/70 hover:bg-muted text-[11px] text-foreground flex items-center gap-1 disabled:opacity-50 disabled:cursor-not-allowed cursor-pointer"
                              >
                                <Pencil className="w-3 h-3" />
                                Edit
                              </button>
                            )}
                            {canRetryAssistant && (
                              <button
                                type="button"
                                onClick={() =>
                                  void handleRetryAssistant(msg, msgIndex)
                                }
                                disabled={loading || !activeModel}
                                title="Retry with current provider/model (bypasses cache)"
                                className="px-2 py-0.5 rounded bg-muted/70 hover:bg-muted text-[11px] text-foreground flex items-center gap-1 disabled:opacity-50 disabled:cursor-not-allowed cursor-pointer"
                              >
                                <RefreshCw className="w-3 h-3" />
                                Retry
                              </button>
                            )}
                            <button
                              type="button"
                              onClick={() =>
                                setRawViewMap((prev) => ({
                                  ...prev,
                                  [msg.id]: !isRaw,
                                }))
                              }
                              className="px-2 py-0.5 rounded bg-muted/70 hover:bg-muted text-[11px] text-foreground flex items-center gap-1"
                            >
                              <Code2 className="w-3 h-3" />
                              Raw
                            </button>
                            <CopyButton
                              text={formatted}
                              label="Copy"
                              title="Copy response"
                              className="px-2 py-0.5"
                            />
                          </div>
                        </div>
                        <pre className="p-2.5 rounded-lg bg-muted/40 border border-border/60 font-mono text-xs overflow-x-auto text-success whitespace-pre">
                          <code>{formatted}</code>
                          {msg.isStreaming && (
                            <motion.span
                              animate={{ opacity: [1, 0, 1] }}
                              transition={{ repeat: Infinity, duration: 0.8 }}
                              className="inline-block w-1.5 h-3.5 ml-1 bg-emerald-300 align-middle rounded-xs"
                            />
                          )}
                        </pre>
                      </div>
                    ) : (
                      <div className="relative group/msg min-w-0">
                        <MessageContent
                          content={msg.content}
                          isStreaming={msg.isStreaming}
                        />
                        {!msg.isStreaming && msg.content && (
                          <div className="mt-1.5 flex flex-wrap items-center justify-end gap-1">
                            {msg.rollbackMessages && (
                              <button
                                type="button"
                                onClick={() =>
                                  handleRestoreMessages(msg.rollbackMessages!)
                                }
                                disabled={loading}
                                title="Restore previous messages from before failed replay"
                                className="inline-flex items-center gap-1 rounded-md border border-transparent bg-transparent px-1.5 py-0.5 text-[11px] font-medium text-muted-foreground transition-colors hover:bg-muted hover:text-foreground disabled:opacity-50 disabled:cursor-not-allowed cursor-pointer"
                              >
                                <RotateCcw className="w-3 h-3" />
                                <span>Restore previous</span>
                              </button>
                            )}
                            {canEditAssistant && (
                              <button
                                type="button"
                                onClick={() => handleStartEdit(msg)}
                                disabled={loading}
                                title="Edit saved response"
                                className="inline-flex items-center gap-1 rounded-md border border-transparent bg-transparent px-1.5 py-0.5 text-[11px] font-medium text-muted-foreground transition-colors hover:bg-muted hover:text-foreground disabled:opacity-50 disabled:cursor-not-allowed cursor-pointer"
                              >
                                <Pencil className="w-3 h-3" />
                                <span>Edit</span>
                              </button>
                            )}
                            {canRetryAssistant && (
                              <button
                                type="button"
                                onClick={() =>
                                  void handleRetryAssistant(msg, msgIndex)
                                }
                                disabled={loading || !activeModel}
                                title="Retry with current provider/model (bypasses cache)"
                                className={cn(
                                  'inline-flex items-center gap-1 rounded-md border px-1.5 py-0.5 text-[11px] font-medium transition-colors disabled:opacity-50 disabled:cursor-not-allowed cursor-pointer',
                                  msg.isError
                                    ? 'border-destructive/30 bg-destructive/10 text-destructive hover:bg-destructive/15'
                                    : 'border-transparent bg-transparent text-muted-foreground hover:bg-muted hover:text-foreground'
                                )}
                              >
                                <RefreshCw className="w-3 h-3" />
                                <span>Retry</span>
                              </button>
                            )}
                            <CopyButton
                              text={msg.content}
                              label="Copy response"
                              title="Copy response"
                              className="border-transparent bg-transparent px-1.5 py-0.5"
                            />
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                </motion.div>
              );
            })}
            <div ref={messagesEndRef} />
          </div>
        </div>

        {/* Stop Generating Button */}
        {loading && stream && (
          <div className="px-2 pt-1 flex justify-center">
            <button
              onClick={handleStopStreaming}
              className="flex items-center gap-2 px-3 py-1.5 rounded-full bg-card border border-border shadow-md hover:bg-muted text-xs font-medium text-foreground transition-all cursor-pointer"
            >
              <Square className="w-3 h-3 fill-destructive text-destructive" />
              <span>Stop Generating</span>
            </button>
          </div>
        )}

        {/* Jump to latest */}
        {!isNearBottom && (
          <div className="px-2 pt-1 flex justify-center">
            <button
              type="button"
              onClick={() => jumpToBottom('smooth')}
              className="flex items-center gap-1.5 px-3 py-1.5 rounded-full bg-primary text-primary-foreground shadow-md text-xs font-medium transition-all cursor-pointer"
            >
              ↓ Jump to latest
            </button>
          </div>
        )}

        {/* Input Bar */}
        <div className="px-2 pb-[calc(0.375rem+env(safe-area-inset-bottom))] pt-1 sm:px-3 md:px-4 bg-gradient-to-t from-background via-background/95 to-transparent">
          <div className="max-w-5xl mx-auto">
            {showContextWarning && contextUsage && (
              <div
                className={cn(
                  'mb-1.5 px-3 py-2 rounded-lg border text-xs flex items-start justify-between gap-2 shadow-sm',
                  contextUsage.level === 'critical'
                    ? 'bg-destructive/10 border-destructive/30 text-destructive'
                    : 'bg-warning-surface border-warning-border text-warning'
                )}
              >
                <div className="flex items-start gap-2 leading-normal">
                  <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                  <div>
                    <span className="font-semibold">
                      {contextUsage.level === 'critical'
                        ? 'Approaching model context limit'
                        : 'Large conversation context'}
                    </span>{' '}
                    (~{formatTokenCount(contextUsage.estimatedTokens)} /{' '}
                    {formatTokenCount(contextUsage.contextWindow)} tokens,{' '}
                    {contextUsage.percent}% of {activeModel}&apos;s context
                    window).{' '}
                    {contextUsage.level === 'critical'
                      ? 'Next messages are much more likely to hallucinate, lose instructions, or be truncated.'
                      : 'As threads grow this large, LLMs are more prone to hallucinations or missing earlier details.'}
                  </div>
                </div>
                <div className="flex items-center gap-1.5 shrink-0">
                  <button
                    type="button"
                    onClick={handleNewConversation}
                    className={cn(
                      'px-2.5 py-1 rounded-md border text-[11px] font-medium transition-colors cursor-pointer whitespace-nowrap',
                      contextUsage.level === 'critical'
                        ? 'border-destructive/40 hover:bg-destructive/15 text-destructive'
                        : 'border-warning-border hover:bg-warning-surface text-warning'
                    )}
                  >
                    New Chat
                  </button>
                  {contextUsage.level === 'warning' && (
                    <button
                      type="button"
                      onClick={() => setDismissedWarningKey(warningScopeKey)}
                      className="p-1 rounded-md hover:bg-warning-surface text-warning hover:text-warning cursor-pointer"
                      title="Dismiss warning"
                    >
                      <X className="w-3.5 h-3.5" />
                    </button>
                  )}
                </div>
              </div>
            )}

            <ChatComposer
              value={prompt}
              onChange={setPrompt}
              onSubmit={handleSubmit}
              onStop={handleStopStreaming}
              loading={loading}
              disabled={!activeModel}
              placeholder="Message Echo Gate..."
              tokenCount={
                prompt.trim() ? Math.ceil(prompt.trim().length / 4) : undefined
              }
              autoFocus={!loading}
              hint={
                loading
                  ? 'Stop generating to send a new message'
                  : 'Enter to send · Shift+Enter for newline'
              }
            />

            <div className="flex flex-wrap items-center justify-between mt-1 px-0.5 gap-x-3 gap-y-0.5">
              <span className="text-[11px] text-muted-foreground">
                Echo Gate multi-turn conversation with semantic caching and
                prompt token reduction.
              </span>
              <div className="flex items-center gap-3 shrink-0">
                {contextUsage && (
                  <span
                    className={cn(
                      'sm:hidden font-mono text-[11px]',
                      contextUsage.level === 'critical'
                        ? 'text-destructive font-medium'
                        : contextUsage.level === 'warning'
                          ? 'text-warning font-medium'
                          : 'text-muted-foreground'
                    )}
                  >
                    ~{formatTokenCount(contextUsage.estimatedTokens)} /{' '}
                    {formatTokenCount(contextUsage.contextWindow)} (
                    {contextUsage.percent}%)
                  </span>
                )}
                {promptOptimization && (
                  <span className="text-[11px] text-warning flex items-center gap-1 font-medium">
                    <Sparkles className="w-3 h-3" />
                    Optimization active
                  </span>
                )}
              </div>
            </div>
          </div>
        </div>
      </main>

      {/* Parameters Inspector (Right Panel) */}
      <AnimatePresence>
        {isSettingsOpen && (
          <>
            <motion.div
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
              exit={{ opacity: 0 }}
              onClick={() => setIsSettingsOpen(false)}
              className="lg:hidden fixed inset-0 z-40 bg-background/70 backdrop-blur-xs"
              aria-hidden="true"
            />
            <motion.aside
              initial={
                isDesktopParams
                  ? { width: 0, opacity: 0 }
                  : { x: '100%', opacity: 0 }
              }
              animate={
                isDesktopParams
                  ? { width: 280, opacity: 1 }
                  : { x: 0, opacity: 1 }
              }
              exit={
                isDesktopParams
                  ? { width: 0, opacity: 0 }
                  : { x: '100%', opacity: 0 }
              }
              transition={{ duration: 0.2 }}
              role="dialog"
              aria-modal={!isDesktopParams}
              aria-label="Conversation parameters"
              className="flex flex-col border-l border-border bg-card shrink-0 h-full overflow-hidden fixed inset-y-0 right-0 z-50 w-[min(100vw,380px)] shadow-2xl lg:relative lg:inset-auto lg:z-auto lg:w-[280px] lg:shadow-none"
            >
              <div className="h-11 border-b border-border px-3 flex items-center justify-between shrink-0">
                <div className="flex items-center gap-2 font-semibold text-sm text-foreground">
                  <Settings2 className="w-4 h-4 text-primary" />
                  <span>Parameters</span>
                </div>
                <button
                  onClick={() => setIsSettingsOpen(false)}
                  className="p-1.5 rounded-md hover:bg-muted text-muted-foreground hover:text-foreground transition-colors cursor-pointer"
                  title="Close parameters"
                  aria-label="Close parameters"
                >
                  <X className="w-4 h-4" />
                </button>
              </div>

              <div className="flex-1 overflow-y-auto p-3 pb-[calc(0.75rem+env(safe-area-inset-bottom))] space-y-4">
                <div>
                  <div className="space-y-3">
                    {modelsError ? (
                      <div className="p-3 rounded-lg bg-destructive/10 border border-destructive/20 text-destructive text-xs space-y-2">
                        <div className="flex items-start gap-2">
                          <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" />
                          <span>{modelsError}</span>
                        </div>
                        <button
                          type="button"
                          onClick={reloadModels}
                          className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md border border-destructive/30 hover:bg-destructive/15 text-[11px] font-medium cursor-pointer"
                        >
                          <RefreshCw className="w-3 h-3" />
                          <span>Retry loading models</span>
                        </button>
                      </div>
                    ) : isLoadingModels && providers.length === 0 ? (
                      <div className="p-3 rounded-lg border border-border/60 bg-muted/30 text-xs text-muted-foreground flex items-center gap-2">
                        <RefreshCw className="w-3.5 h-3.5 animate-spin text-primary" />
                        <span>Loading models from gateway...</span>
                      </div>
                    ) : providers.length === 0 ? (
                      <div className="p-3 rounded-lg border border-warning-border bg-warning-surface text-xs text-warning">
                        No enabled providers/models returned by the gateway.
                      </div>
                    ) : (
                      <>
                        <Flex direction="column" gap="1">
                          <Text as="label" size="2" weight="bold">
                            Provider
                          </Text>
                          <Select.Root
                            value={activeProvider}
                            onValueChange={(val) => {
                              setSelectedProvider(val);
                              const nextModels = modelsByProvider[val] ?? [];
                              if (nextModels.length > 0) {
                                setSelectedModel(nextModels[0]);
                              }
                            }}
                          >
                            <Select.Trigger className="w-full" />
                            <Select.Content>
                              {providers.map((p) => (
                                <Select.Item key={p} value={p}>
                                  {formatProviderLabel(p)}
                                </Select.Item>
                              ))}
                            </Select.Content>
                          </Select.Root>
                        </Flex>

                        <Flex direction="column" gap="1">
                          <Flex justify="between" align="center">
                            <Text as="label" size="2" weight="bold">
                              Model
                            </Text>
                            {activeModel && modelMetadata[activeModel] && (
                              <Text size="1" color="gray" className="font-mono">
                                {Math.round(
                                  modelMetadata[activeModel].context_window /
                                    1000
                                )}
                                k ctx
                              </Text>
                            )}
                          </Flex>
                          <Select.Root
                            value={activeModel}
                            onValueChange={setSelectedModel}
                          >
                            <Select.Trigger className="w-full" />
                            <Select.Content>
                              {availableModels.map((m) => (
                                <Select.Item key={m} value={m}>
                                  {m}
                                </Select.Item>
                              ))}
                            </Select.Content>
                          </Select.Root>
                        </Flex>
                      </>
                    )}

                    {!apiKey && !user && (
                      <div className="p-2 rounded-lg border border-border/70 bg-muted/30 text-[11px] text-muted-foreground leading-normal">
                        Anonymous access is limited to free-tier providers
                        (Groq, OpenRouter).{' '}
                        <Link
                          href="/login"
                          className="text-primary font-medium hover:underline"
                        >
                          Sign in
                        </Link>{' '}
                        or{' '}
                        <Link
                          href="/signup"
                          className="text-primary font-medium hover:underline"
                        >
                          sign up
                        </Link>{' '}
                        to unlock OpenAI, Claude, and Gemini.
                      </div>
                    )}

                    <Box>
                      <Flex justify="between" mb="1">
                        <Text as="label" size="2" weight="bold">
                          Temperature
                        </Text>
                        <Text size="1" color="gray">
                          {temperature}
                        </Text>
                      </Flex>
                      <Slider
                        min={0}
                        max={2}
                        step={0.1}
                        value={[temperature]}
                        onValueChange={(val) => setTemperature(val[0])}
                      />
                    </Box>

                    <MaxTokensField
                      value={maxTokens}
                      onChange={setMaxTokens}
                      modelContextWindow={activeModelContextWindow}
                    />

                    <Flex align="center" gap="2" pt="1">
                      <Checkbox
                        checked={stream}
                        onCheckedChange={(val) => setStream(Boolean(val))}
                        id="stream-check"
                      />
                      <Text
                        as="label"
                        size="2"
                        weight="bold"
                        htmlFor="stream-check"
                        className="cursor-pointer select-none"
                      >
                        Stream Responses (SSE)
                      </Text>
                    </Flex>

                    <Flex align="center" gap="2" pt="1">
                      <Checkbox
                        checked={promptOptimization}
                        onCheckedChange={(val) =>
                          setPromptOptimization(Boolean(val))
                        }
                        id="opt-check"
                      />
                      <Text
                        as="label"
                        size="2"
                        weight="bold"
                        htmlFor="opt-check"
                        className="cursor-pointer select-none flex items-center gap-1.5"
                      >
                        <Sparkles className="w-4 h-4 text-warning" />
                        Prompt Token Optimization
                      </Text>
                    </Flex>

                    <PrivacyDirectivesField
                      disableLog={disableLog}
                      onDisableLogChange={setDisableLog}
                      redactPii={redactPii}
                      onRedactPiiChange={setRedactPii}
                      guardrailsMode={guardrailsMode}
                      onGuardrailsModeChange={setGuardrailsMode}
                      guardrailsInstruction={guardrailsInstruction}
                      onGuardrailsInstructionChange={setGuardrailsInstruction}
                      idPrefix="conv"
                    />

                    <Flex align="center" gap="2" pt="1">
                      <Checkbox
                        checked={thinking}
                        onCheckedChange={(val) => setThinking(Boolean(val))}
                        id="thinking-check"
                      />
                      <Text
                        as="label"
                        size="2"
                        weight="bold"
                        htmlFor="thinking-check"
                        className="cursor-pointer select-none flex items-center gap-1.5"
                      >
                        <Brain className="w-4 h-4 text-violet" />
                        Thinking / Reasoning Mode
                      </Text>
                    </Flex>

                    {thinking && (
                      <div className="pl-6 space-y-2 pt-1 pb-1">
                        <Flex justify="between">
                          <Text size="1" color="gray">
                            Reasoning Budget (Tokens)
                          </Text>
                          <Text size="1" weight="bold">
                            {thinkingBudget}
                          </Text>
                        </Flex>
                        <Slider
                          value={[thinkingBudget]}
                          onValueChange={(val) => setThinkingBudget(val[0])}
                          min={1024}
                          max={16384}
                          step={512}
                        />
                      </div>
                    )}

                    <Flex direction="column" gap="1" pt="2">
                      <Text as="label" size="2" weight="bold">
                        Response Format
                      </Text>
                      <Select.Root
                        value={responseFormatType}
                        onValueChange={(val) =>
                          setResponseFormatType(
                            val as 'text' | 'json_object' | 'json_schema'
                          )
                        }
                      >
                        <Select.Trigger className="w-full" />
                        <Select.Content>
                          <Select.Item value="text">Text (Default)</Select.Item>
                          <Select.Item value="json_object">
                            JSON Object
                          </Select.Item>
                          <Select.Item value="json_schema">
                            Strict JSON Schema
                          </Select.Item>
                        </Select.Content>
                      </Select.Root>
                    </Flex>

                    {responseFormatType === 'json_schema' && (
                      <div className="space-y-3 pt-2">
                        <Flex direction="column" gap="1">
                          <Text as="label" size="2" weight="bold">
                            Schema Preset
                          </Text>
                          <Select.Root
                            value={schemaName}
                            onValueChange={(val) => {
                              setSchemaName(val);
                              const preset = SCHEMA_PRESETS.find(
                                (p) => p.schemaName === val
                              );
                              if (preset) {
                                setSchemaContent(
                                  JSON.stringify(preset.schema, null, 2)
                                );
                                setSchemaError(null);
                              }
                            }}
                          >
                            <Select.Trigger className="w-full" />
                            <Select.Content>
                              {SCHEMA_PRESETS.map((preset) => (
                                <Select.Item
                                  key={preset.schemaName}
                                  value={preset.schemaName}
                                >
                                  {preset.name}
                                </Select.Item>
                              ))}
                            </Select.Content>
                          </Select.Root>
                        </Flex>

                        <Flex align="center" gap="2">
                          <Checkbox
                            checked={strictSchema}
                            onCheckedChange={(val) =>
                              setStrictSchema(Boolean(val))
                            }
                            id="strict-schema-check"
                          />
                          <Text
                            as="label"
                            size="2"
                            htmlFor="strict-schema-check"
                            className="cursor-pointer select-none"
                          >
                            Strict Schema Enforcement
                          </Text>
                        </Flex>

                        <Flex direction="column" gap="1">
                          <Flex justify="between" align="center">
                            <Text as="label" size="2" weight="bold">
                              JSON Schema
                            </Text>
                            <button
                              type="button"
                              onClick={formatSchema}
                              className="text-[11px] text-primary hover:underline cursor-pointer"
                            >
                              Prettify
                            </button>
                          </Flex>
                          <TextArea
                            value={schemaContent}
                            onChange={(e) => handleSchemaChange(e.target.value)}
                            rows={8}
                            className="font-mono text-xs"
                            placeholder="Enter valid JSON Schema..."
                          />
                          {schemaError ? (
                            <span className="text-[11px] text-danger">
                              ⚠ {schemaError}
                            </span>
                          ) : (
                            <span className="text-[11px] text-success flex items-center gap-1">
                              ✓ Valid JSON Schema
                            </span>
                          )}
                        </Flex>
                      </div>
                    )}
                  </div>
                </div>
              </div>
            </motion.aside>
          </>
        )}
      </AnimatePresence>
    </div>
  );
}
