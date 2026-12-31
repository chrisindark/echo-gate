import { describe, expect, it } from 'vitest';
import type { ConversationItem } from '@/lib/conversations';
import { groupConversationsByDate } from './conversation-sidebar';

function makeConversation(
  id: string,
  overrides: Partial<ConversationItem> = {}
): ConversationItem {
  return {
    id,
    user_id: 'user-1',
    title: id,
    created_at: new Date(2026, 0, 1).toISOString(),
    updated_at: new Date(2026, 0, 1).toISOString(),
    ...overrides,
  };
}

function localIso(
  y: number,
  monthIndex: number,
  day: number,
  hours = 0,
  minutes = 0,
  seconds = 0,
  ms = 0
): string {
  return new Date(y, monthIndex, day, hours, minutes, seconds, ms).toISOString();
}

describe('groupConversationsByDate', () => {
  const y = 2026;
  const m = 5; // June (no DST transitions nearby in common timezones)
  const d = 15;
  const nowMs = new Date(y, m, d, 12, 30, 0).getTime();

  it('returns an empty array for empty input', () => {
    expect(groupConversationsByDate([], nowMs)).toEqual([]);
    expect(groupConversationsByDate([], null)).toEqual([]);
    expect(groupConversationsByDate([], 0)).toEqual([]);
  });

  describe('null or zero clock', () => {
    const first = makeConversation('first');
    const second = makeConversation('second');

    it.each([null, 0])(
      'returns a single Conversations group with all items in order for nowMs=%j',
      (clock) => {
        expect(groupConversationsByDate([first, second], clock)).toEqual([
          { label: 'Conversations', items: [first, second] },
        ]);
      }
    );

    it.each([null, 0])(
      'returns [] for empty input with nowMs=%j',
      (clock) => {
        expect(groupConversationsByDate([], clock)).toEqual([]);
      }
    );
  });

  describe('date boundaries', () => {
    it('places items at or after today local midnight in Today', () => {
      const atMidnight = makeConversation('today-midnight', {
        updated_at: localIso(y, m, d, 0, 0, 0, 0),
      });
      const laterToday = makeConversation('today-later', {
        updated_at: localIso(y, m, d, 9, 45, 0, 0),
      });

      expect(groupConversationsByDate([atMidnight, laterToday], nowMs)).toEqual([
        { label: 'Today', items: [atMidnight, laterToday] },
      ]);
    });

    it('places 1ms before today local midnight in Yesterday', () => {
      const justBeforeToday = makeConversation('just-before-today', {
        updated_at: new Date(
          new Date(y, m, d, 0, 0, 0, 0).getTime() - 1
        ).toISOString(),
      });

      expect(groupConversationsByDate([justBeforeToday], nowMs)).toEqual([
        { label: 'Yesterday', items: [justBeforeToday] },
      ]);
    });

    it('places items exactly at yesterday local midnight in Yesterday', () => {
      const yesterdayMidnight = makeConversation('yesterday-midnight', {
        updated_at: localIso(y, m, d - 1, 0, 0, 0, 0),
      });

      expect(groupConversationsByDate([yesterdayMidnight], nowMs)).toEqual([
        { label: 'Yesterday', items: [yesterdayMidnight] },
      ]);
    });

    it('places 1ms before yesterday local midnight in Previous 7 Days', () => {
      const justBeforeYesterday = makeConversation('just-before-yesterday', {
        updated_at: new Date(
          new Date(y, m, d - 1, 0, 0, 0, 0).getTime() - 1
        ).toISOString(),
      });

      expect(groupConversationsByDate([justBeforeYesterday], nowMs)).toEqual([
        { label: 'Previous 7 Days', items: [justBeforeYesterday] },
      ]);
    });

    it('places items exactly at today minus 7 days local midnight in Previous 7 Days', () => {
      const sevenDaysAgoMidnight = makeConversation('seven-days-ago', {
        updated_at: localIso(y, m, d - 7, 0, 0, 0, 0),
      });

      expect(groupConversationsByDate([sevenDaysAgoMidnight], nowMs)).toEqual([
        { label: 'Previous 7 Days', items: [sevenDaysAgoMidnight] },
      ]);
    });

    it('places items older than 7 days in Older', () => {
      const older = makeConversation('older', {
        updated_at: new Date(
          new Date(y, m, d - 7, 0, 0, 0, 0).getTime() - 1
        ).toISOString(),
      });

      expect(groupConversationsByDate([older], nowMs)).toEqual([
        { label: 'Older', items: [older] },
      ]);
    });
  });

  describe('grouping and ordering', () => {
    it('omits empty groups while preserving group and item order', () => {
      const older = makeConversation('older', {
        updated_at: localIso(y, m, d - 10),
      });
      const todayA = makeConversation('today-a', {
        updated_at: localIso(y, m, d, 8),
      });
      const previousA = makeConversation('previous-a', {
        updated_at: localIso(y, m, d - 3),
      });
      const todayB = makeConversation('today-b', {
        updated_at: localIso(y, m, d, 11),
      });
      const previousB = makeConversation('previous-b', {
        updated_at: localIso(y, m, d - 5),
      });

      expect(
        groupConversationsByDate(
          [older, todayA, previousA, todayB, previousB],
          nowMs
        )
      ).toEqual([
        { label: 'Today', items: [todayA, todayB] },
        { label: 'Previous 7 Days', items: [previousA, previousB] },
        { label: 'Older', items: [older] },
      ]);
    });

    it('keeps all four groups in order when populated', () => {
      const today = makeConversation('today', {
        updated_at: localIso(y, m, d, 8),
      });
      const yesterday = makeConversation('yesterday', {
        updated_at: localIso(y, m, d - 1, 8),
      });
      const previous = makeConversation('previous', {
        updated_at: localIso(y, m, d - 4, 8),
      });
      const older = makeConversation('older', {
        updated_at: localIso(y, m, d - 20, 8),
      });

      expect(
        groupConversationsByDate(
          [older, previous, yesterday, today],
          nowMs
        ).map((group) => group.label)
      ).toEqual(['Today', 'Yesterday', 'Previous 7 Days', 'Older']);
    });

    it('falls back to created_at when updated_at is missing', () => {
      const createdToday = makeConversation('created-today', {
        created_at: localIso(y, m, d, 7),
        updated_at: undefined as unknown as string,
      });
      const createdOlder = makeConversation('created-older', {
        created_at: localIso(y, m, d - 10),
        updated_at: undefined as unknown as string,
      });

      expect(
        groupConversationsByDate([createdOlder, createdToday], nowMs)
      ).toEqual([
        { label: 'Today', items: [createdToday] },
        { label: 'Older', items: [createdOlder] },
      ]);
    });
  });
});
