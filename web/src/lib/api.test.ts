import { describe, expect, it } from 'vitest';
import { errorMessageFrom } from './api';

const FALLBACK = 'fallback message';

describe('errorMessageFrom', () => {
  it('returns a plain string body verbatim', () => {
    expect(errorMessageFrom('  provider unavailable  ', FALLBACK)).toBe(
      '  provider unavailable  '
    );
  });

  it('returns the fallback for a blank string body', () => {
    expect(errorMessageFrom('', FALLBACK)).toBe(FALLBACK);
    expect(errorMessageFrom('   ', FALLBACK)).toBe(FALLBACK);
  });

  it('returns a FastAPI string detail', () => {
    expect(errorMessageFrom({ detail: 'quota exceeded' }, FALLBACK)).toBe(
      'quota exceeded'
    );
  });

  it('returns the first usable msg from a validation-style detail array', () => {
    expect(
      errorMessageFrom(
        {
          detail: [
            { loc: ['body', 'prompt'], msg: 'field required' },
            { loc: ['body', 'model'], msg: 'second error' },
          ],
        },
        FALLBACK
      )
    ).toBe('field required');
  });

  it('returns the fallback when a detail array has no usable msg', () => {
    expect(errorMessageFrom({ detail: [] }, FALLBACK)).toBe(FALLBACK);
    expect(errorMessageFrom({ detail: [{ loc: ['body'] }] }, FALLBACK)).toBe(
      FALLBACK
    );
    expect(errorMessageFrom({ detail: [{ msg: '   ' }] }, FALLBACK)).toBe(
      FALLBACK
    );
  });

  it('returns message from an object detail', () => {
    expect(
      errorMessageFrom(
        { detail: { message: 'provider failed', error_code: 'upstream' } },
        FALLBACK
      )
    ).toBe('provider failed');
  });

  it('returns error_message from an object detail when message is absent', () => {
    expect(
      errorMessageFrom({ detail: { error_message: 'rate limited' } }, FALLBACK)
    ).toBe('rate limited');
  });

  it('returns the fallback when an object detail has no message', () => {
    expect(
      errorMessageFrom({ detail: { error_code: 'upstream' } }, FALLBACK)
    ).toBe(FALLBACK);
  });

  it('returns the message from an error object when detail is absent', () => {
    expect(
      errorMessageFrom(
        { error: { message: 'upstream timeout', type: 'timeout' } },
        FALLBACK
      )
    ).toBe('upstream timeout');
  });

  it('returns top-level error_message, message, or string error', () => {
    expect(errorMessageFrom({ error_message: 'top error' }, FALLBACK)).toBe(
      'top error'
    );
    expect(errorMessageFrom({ message: 'top message' }, FALLBACK)).toBe(
      'top message'
    );
    expect(errorMessageFrom({ error: 'top string error' }, FALLBACK)).toBe(
      'top string error'
    );
  });

  it('returns the fallback for nullish, primitive, or empty bodies', () => {
    expect(errorMessageFrom(null, FALLBACK)).toBe(FALLBACK);
    expect(errorMessageFrom(undefined, FALLBACK)).toBe(FALLBACK);
    expect(errorMessageFrom(42, FALLBACK)).toBe(FALLBACK);
    expect(errorMessageFrom({}, FALLBACK)).toBe(FALLBACK);
  });

  it('does not fall through from a blank nested detail message to top-level message', () => {
    expect(
      errorMessageFrom(
        { detail: { message: '   ' }, message: 'ignored' },
        FALLBACK
      )
    ).toBe(FALLBACK);
  });
});
