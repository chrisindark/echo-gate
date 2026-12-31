import { describe, expect, it } from 'vitest';
import { buildGuardrailsPayload } from './privacy-directives-field';

describe('buildGuardrailsPayload', () => {
  describe('off mode', () => {
    it.each(['', '   ', 'Be strict', 'multi\nline'])(
      'returns undefined regardless of instruction %j',
      (instruction) => {
        expect(buildGuardrailsPayload('off', instruction)).toBeUndefined();
      }
    );
  });

  describe('block mode', () => {
    it.each(['', '   ', 'Be strict', 'multi\nline'])(
      'returns "block" regardless of instruction %j',
      (instruction) => {
        expect(buildGuardrailsPayload('block', instruction)).toBe('block');
      }
    );
  });

  describe('inject mode', () => {
    it.each(['', '   ', '\n\t  '])(
      'returns "inject" for empty or whitespace-only instruction %j',
      (instruction) => {
        expect(buildGuardrailsPayload('inject', instruction)).toBe('inject');
      }
    );

    it('trims leading and trailing whitespace from the instruction', () => {
      expect(buildGuardrailsPayload('inject', '  Be strict.  ')).toEqual({
        enabled: true,
        mode: 'inject',
        instruction: 'Be strict.',
      });
    });

    it('preserves internal whitespace and newlines in the instruction', () => {
      expect(
        buildGuardrailsPayload('inject', '\n  Line one.\n\tLine two.  \n')
      ).toEqual({
        enabled: true,
        mode: 'inject',
        instruction: 'Line one.\n\tLine two.',
      });
    });
  });
});
