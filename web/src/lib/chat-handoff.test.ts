import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  saveChatHandoff,
  takeChatHandoff,
  type ChatHandoffPayload,
} from './chat-handoff';

const STORAGE_KEY = 'echo_gate_playground_handoff';

function createFakeStorage(): Storage {
  const store = new Map<string, string>();
  return {
    get length() {
      return store.size;
    },
    clear() {
      store.clear();
    },
    getItem(key: string) {
      return store.has(key) ? store.get(key)! : null;
    },
    key(index: number) {
      return Array.from(store.keys())[index] ?? null;
    },
    removeItem(key: string) {
      store.delete(key);
    },
    setItem(key: string, value: string) {
      store.set(key, String(value));
    },
  };
}

const fullPayload: ChatHandoffPayload = {
  prompt: 'Explain semantic caching',
  provider: 'groq',
  model: 'llama-3.3-70b-versatile',
  temperature: 0.25,
  maxTokens: 4096,
  stream: false,
  thinking: true,
  thinkingBudget: 1536,
  promptOptimization: false,
  disableLog: true,
  redactPii: true,
  guardrailsMode: 'inject',
  guardrailsInstruction: 'Stay factual',
  responseFormatType: 'json_schema',
  schemaName: 'custom_response',
  strictSchema: false,
  schemaContent: '{ "type": "object" }',
};

describe('chat-handoff', () => {
  beforeEach(() => {
    vi.stubGlobal('sessionStorage', createFakeStorage());
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  describe('saveChatHandoff', () => {
    it('writes JSON under the handoff storage key', () => {
      saveChatHandoff(fullPayload);

      expect(sessionStorage.getItem(STORAGE_KEY)).toBe(
        JSON.stringify(fullPayload),
      );
    });

    it('does not throw when sessionStorage.setItem throws', () => {
      vi.spyOn(sessionStorage, 'setItem').mockImplementation(() => {
        throw new Error('storage disabled');
      });

      expect(() => saveChatHandoff(fullPayload)).not.toThrow();
      expect(sessionStorage.getItem(STORAGE_KEY)).toBeNull();
    });
  });

  describe('takeChatHandoff', () => {
    it('returns null when no key is stored', () => {
      expect(takeChatHandoff()).toBeNull();
    });

    it('returns null when stored JSON is invalid and removes the item', () => {
      sessionStorage.setItem(STORAGE_KEY, '{not-json');
      const removeSpy = vi.spyOn(sessionStorage, 'removeItem');

      expect(takeChatHandoff()).toBeNull();
      expect(removeSpy).toHaveBeenCalledWith(STORAGE_KEY);
      expect(sessionStorage.getItem(STORAGE_KEY)).toBeNull();
    });

    it.each([
      ['null', 'null'],
      ['a string', '"hello"'],
      ['a number', '42'],
      ['a boolean', 'true'],
      ['missing prompt', JSON.stringify({ model: 'llama' })],
      ['non-string prompt', JSON.stringify({ prompt: 123 })],
      ['whitespace-only prompt', JSON.stringify({ prompt: '   \n\t ' })],
    ])('returns null for %s and removes the item', (_label, raw) => {
      sessionStorage.setItem(STORAGE_KEY, raw);
      const removeSpy = vi.spyOn(sessionStorage, 'removeItem');

      expect(takeChatHandoff()).toBeNull();
      expect(removeSpy).toHaveBeenCalledWith(STORAGE_KEY);
      expect(sessionStorage.getItem(STORAGE_KEY)).toBeNull();
    });

    it('removes the stored item on every successful call', () => {
      sessionStorage.setItem(STORAGE_KEY, JSON.stringify(fullPayload));
      const removeSpy = vi.spyOn(sessionStorage, 'removeItem');

      expect(takeChatHandoff()).toEqual(fullPayload);
      expect(removeSpy).toHaveBeenCalledWith(STORAGE_KEY);
      expect(sessionStorage.getItem(STORAGE_KEY)).toBeNull();
      expect(takeChatHandoff()).toBeNull();
      expect(removeSpy).toHaveBeenCalledTimes(2);
    });

    it('returns null without throwing when getItem throws', () => {
      vi.spyOn(sessionStorage, 'getItem').mockImplementation(() => {
        throw new Error('storage disabled');
      });

      expect(() => takeChatHandoff()).not.toThrow();
      expect(takeChatHandoff()).toBeNull();
    });

    it('returns null without throwing when removeItem throws', () => {
      sessionStorage.setItem(STORAGE_KEY, JSON.stringify(fullPayload));
      vi.spyOn(sessionStorage, 'removeItem').mockImplementation(() => {
        throw new Error('storage disabled');
      });

      expect(() => takeChatHandoff()).not.toThrow();
      expect(takeChatHandoff()).toBeNull();
    });

    it('returns the expected normalized payload for a full valid payload', () => {
      sessionStorage.setItem(STORAGE_KEY, JSON.stringify(fullPayload));

      expect(takeChatHandoff()).toEqual(fullPayload);
    });

    it('applies defaults for a minimal payload', () => {
      sessionStorage.setItem(
        STORAGE_KEY,
        JSON.stringify({ prompt: 'hello' }),
      );

      expect(takeChatHandoff()).toEqual({
        prompt: 'hello',
        provider: undefined,
        model: undefined,
        temperature: 0.7,
        maxTokens: 1024,
        stream: true,
        thinking: false,
        thinkingBudget: 2048,
        promptOptimization: true,
        disableLog: false,
        redactPii: false,
        guardrailsMode: 'off',
        guardrailsInstruction: '',
        responseFormatType: 'text',
        schemaName: 'summary_response',
        strictSchema: true,
        schemaContent: '',
      });
    });

    it('preserves explicit false values for stream, promptOptimization, and strictSchema', () => {
      sessionStorage.setItem(
        STORAGE_KEY,
        JSON.stringify({
          prompt: 'hello',
          stream: false,
          promptOptimization: false,
          strictSchema: false,
        }),
      );

      const result = takeChatHandoff();

      expect(result?.stream).toBe(false);
      expect(result?.promptOptimization).toBe(false);
      expect(result?.strictSchema).toBe(false);
    });

    it('normalizes blank provider, unknown guardrails/response formats, and blank schemaName', () => {
      sessionStorage.setItem(
        STORAGE_KEY,
        JSON.stringify({
          prompt: 'hello',
          provider: '',
          guardrailsMode: 'unknown-mode',
          guardrailsInstruction: 123,
          responseFormatType: 'unknown-format',
          schemaName: '',
          schemaContent: 42,
        }),
      );

      expect(takeChatHandoff()).toEqual({
        prompt: 'hello',
        provider: undefined,
        model: undefined,
        temperature: 0.7,
        maxTokens: 1024,
        stream: true,
        thinking: false,
        thinkingBudget: 2048,
        promptOptimization: true,
        disableLog: false,
        redactPii: false,
        guardrailsMode: 'off',
        guardrailsInstruction: '',
        responseFormatType: 'text',
        schemaName: 'summary_response',
        strictSchema: true,
        schemaContent: '',
      });
    });

    it.each([
      ['off', 'off'],
      ['block', 'block'],
      ['inject', 'inject'],
      ['bogus', 'off'],
    ])('normalizes guardrailsMode %s', (input, expected) => {
      sessionStorage.setItem(
        STORAGE_KEY,
        JSON.stringify({ prompt: 'hello', guardrailsMode: input }),
      );

      expect(takeChatHandoff()?.guardrailsMode).toBe(expected);
    });

    it.each([123, true, null])(
      'normalizes non-string guardrailsMode %s to off',
      (guardrailsMode) => {
        sessionStorage.setItem(
          STORAGE_KEY,
          JSON.stringify({ prompt: 'hello', guardrailsMode }),
        );

        expect(takeChatHandoff()?.guardrailsMode).toBe('off');
      },
    );

    it.each([
      ['text', 'text'],
      ['json_object', 'json_object'],
      ['json_schema', 'json_schema'],
      ['bogus', 'text'],
    ])('normalizes responseFormatType %s', (input, expected) => {
      sessionStorage.setItem(
        STORAGE_KEY,
        JSON.stringify({ prompt: 'hello', responseFormatType: input }),
      );

      expect(takeChatHandoff()?.responseFormatType).toBe(expected);
    });

    it.each([123, true, null])(
      'normalizes non-string responseFormatType %s to text',
      (responseFormatType) => {
        sessionStorage.setItem(
          STORAGE_KEY,
          JSON.stringify({ prompt: 'hello', responseFormatType }),
        );

        expect(takeChatHandoff()?.responseFormatType).toBe('text');
      },
    );
  });
});
