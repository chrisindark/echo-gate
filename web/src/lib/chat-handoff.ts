export interface ChatHandoffPayload {
  prompt: string;
  provider?: string;
  model?: string;
  temperature: number;
  maxTokens: number;
  stream: boolean;
  thinking: boolean;
  thinkingBudget: number;
  promptOptimization: boolean;
  disableLog: boolean;
  redactPii: boolean;
  guardrailsMode: 'off' | 'block' | 'inject';
  guardrailsInstruction: string;
  responseFormatType: 'text' | 'json_object' | 'json_schema';
  schemaName: string;
  strictSchema: boolean;
  schemaContent: string;
}

const CHAT_HANDOFF_STORAGE_KEY = 'echo_gate_playground_handoff';

export function saveChatHandoff(payload: ChatHandoffPayload): void {
  try {
    sessionStorage.setItem(CHAT_HANDOFF_STORAGE_KEY, JSON.stringify(payload));
  } catch {
    // sessionStorage may be unavailable (private mode or sandboxed iframe).
  }
}

export function takeChatHandoff(): ChatHandoffPayload | null {
  try {
    const raw = sessionStorage.getItem(CHAT_HANDOFF_STORAGE_KEY);
    sessionStorage.removeItem(CHAT_HANDOFF_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<ChatHandoffPayload>;
    if (!parsed || typeof parsed.prompt !== 'string' || !parsed.prompt.trim()) {
      return null;
    }
    return {
      prompt: parsed.prompt,
      provider:
        typeof parsed.provider === 'string' && parsed.provider
          ? parsed.provider
          : undefined,
      model: typeof parsed.model === 'string' ? parsed.model : undefined,
      temperature:
        typeof parsed.temperature === 'number' ? parsed.temperature : 0.7,
      maxTokens:
        typeof parsed.maxTokens === 'number' ? parsed.maxTokens : 1024,
      stream: parsed.stream !== false,
      thinking: parsed.thinking === true,
      thinkingBudget:
        typeof parsed.thinkingBudget === 'number' ? parsed.thinkingBudget : 2048,
      promptOptimization: parsed.promptOptimization !== false,
      disableLog: parsed.disableLog === true,
      redactPii: parsed.redactPii === true,
      guardrailsMode:
        parsed.guardrailsMode === 'block' ||
        parsed.guardrailsMode === 'inject' ||
        parsed.guardrailsMode === 'off'
          ? parsed.guardrailsMode
          : 'off',
      guardrailsInstruction:
        typeof parsed.guardrailsInstruction === 'string'
          ? parsed.guardrailsInstruction
          : '',
      responseFormatType:
        parsed.responseFormatType === 'json_object' ||
        parsed.responseFormatType === 'json_schema' ||
        parsed.responseFormatType === 'text'
          ? parsed.responseFormatType
          : 'text',
      schemaName:
        typeof parsed.schemaName === 'string' && parsed.schemaName
          ? parsed.schemaName
          : 'summary_response',
      strictSchema: parsed.strictSchema !== false,
      schemaContent:
        typeof parsed.schemaContent === 'string' ? parsed.schemaContent : '',
    };
  } catch {
    return null;
  }
}
