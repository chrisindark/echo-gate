import { describe, expect, it } from 'vitest';
import {
  clampMaxTokens,
  evaluateContextUsage,
  estimateMessageTokens,
  formatTokenCount,
} from './tokens';

describe('clampMaxTokens', () => {
  it('returns the default for non-finite inputs', () => {
    expect(clampMaxTokens(Number.NaN)).toBe(8192);
    expect(clampMaxTokens(Number.POSITIVE_INFINITY)).toBe(8192);
    expect(clampMaxTokens(Number.NEGATIVE_INFINITY)).toBe(8192);
  });

  it('clamps values below 1 to 1', () => {
    expect(clampMaxTokens(0)).toBe(1);
    expect(clampMaxTokens(-100)).toBe(1);
  });

  it('clamps values above the hard cap to 2_000_000', () => {
    expect(clampMaxTokens(2_000_001)).toBe(2_000_000);
    expect(clampMaxTokens(10_000_000)).toBe(2_000_000);
  });

  it('truncates fractional values toward zero', () => {
    expect(clampMaxTokens(12.9)).toBe(12);
    expect(clampMaxTokens(0.9)).toBe(1);
  });

  it('passes through a normal in-range value unchanged', () => {
    expect(clampMaxTokens(1024)).toBe(1024);
  });
});

describe('formatTokenCount', () => {
  it('renders zero and negative inputs as 0', () => {
    expect(formatTokenCount(0)).toBe('0');
    expect(formatTokenCount(-500)).toBe('0');
  });

  it('renders sub-1000 values as integer strings', () => {
    expect(formatTokenCount(12)).toBe('12');
    expect(formatTokenCount(999)).toBe('999');
  });

  it('renders thousands with a k suffix', () => {
    expect(formatTokenCount(1000)).toBe('1k');
    expect(formatTokenCount(1500)).toBe('1.5k');
    expect(formatTokenCount(2000)).toBe('2k');
  });

  it('rounds values >= 100_000 to an integer with k', () => {
    expect(formatTokenCount(123_456)).toBe('123k');
  });

  it('renders millions with an M suffix', () => {
    expect(formatTokenCount(1_000_000)).toBe('1M');
    expect(formatTokenCount(1_500_000)).toBe('1.5M');
  });

  it('trims non-integer millions to at most two decimals', () => {
    expect(formatTokenCount(1_234_567)).toBe('1.23M');
  });
});

describe('estimateMessageTokens', () => {
  it('returns 0 for an empty messages array with no draft', () => {
    expect(estimateMessageTokens([])).toBe(0);
    expect(estimateMessageTokens([], '')).toBe(0);
    expect(estimateMessageTokens([], '   \n\t  ')).toBe(0);
  });

  it('counts priming, message overhead, role chars, and content chars for one message', () => {
    // priming (3) + overhead (4) + ceil("user".length / 4) (1) + ceil("hi".length / 4) (1)
    expect(estimateMessageTokens([{ role: 'user', content: 'hi' }])).toBe(9);
  });

  it('sums per-message costs across multiple messages', () => {
    // priming 3
    // user + "hello": 4 + ceil(4/4)=1 + ceil(5/4)=2 -> 7
    // assistant + "world!": 4 + ceil(9/4)=3 + ceil(6/4)=2 -> 9
    expect(
      estimateMessageTokens([
        { role: 'user', content: 'hello' },
        { role: 'assistant', content: 'world!' },
      ])
    ).toBe(19);
  });

  it('adds message overhead, 1, and ceil(trimmedDraft.length / 4) for a draft', () => {
    // priming 3 + overhead 4 + 1 + ceil("hello".length / 4)=2
    expect(estimateMessageTokens([], '  hello  ')).toBe(10);
  });

  it('adds the drafted prompt cost on top of message costs', () => {
    // single message cost (9) + overhead 4 + 1 + ceil("hey".length / 4)=1 -> 15
    expect(estimateMessageTokens([{ role: 'user', content: 'hi' }], '  hey  ')).toBe(
      15
    );
  });

  it('counts a 16-char draft as 4 tokens plus overhead', () => {
    // priming 3 + overhead 4 + 1 + ceil(16/4)=4
    expect(estimateMessageTokens([], 'a'.repeat(16))).toBe(12);
  });
});

describe('evaluateContextUsage', () => {
  it('returns null when the context window is missing or invalid', () => {
    expect(evaluateContextUsage(100)).toBeNull();
    expect(evaluateContextUsage(100, 0)).toBeNull();
    expect(evaluateContextUsage(100, -1000)).toBeNull();
  });

  it('reports ratio, percent, and normal level below the warning threshold', () => {
    expect(evaluateContextUsage(500, 1000)).toEqual({
      estimatedTokens: 500,
      contextWindow: 1000,
      ratio: 0.5,
      percent: 50,
      level: 'normal',
    });
  });

  it('reports warning at the exact 0.7 threshold', () => {
    expect(evaluateContextUsage(700, 1000)).toEqual({
      estimatedTokens: 700,
      contextWindow: 1000,
      ratio: 0.7,
      percent: 70,
      level: 'warning',
    });
  });

  it('reports warning above 0.7 and below 0.9', () => {
    expect(evaluateContextUsage(800, 1000)).toEqual({
      estimatedTokens: 800,
      contextWindow: 1000,
      ratio: 0.8,
      percent: 80,
      level: 'warning',
    });
  });

  it('reports critical at the exact 0.9 threshold', () => {
    expect(evaluateContextUsage(900, 1000)).toEqual({
      estimatedTokens: 900,
      contextWindow: 1000,
      ratio: 0.9,
      percent: 90,
      level: 'critical',
    });
  });

  it('reports critical when estimated tokens exceed the context window', () => {
    expect(evaluateContextUsage(1200, 1000)).toEqual({
      estimatedTokens: 1200,
      contextWindow: 1000,
      ratio: 1.2,
      percent: 120,
      level: 'critical',
    });
  });
});
