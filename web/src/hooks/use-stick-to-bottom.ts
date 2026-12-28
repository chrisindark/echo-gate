'use client';

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { RefObject } from 'react';

const NEAR_BOTTOM_PX = 80;

export function useStickToBottom(dependencies: ReadonlyArray<unknown>): {
  containerRef: RefObject<HTMLDivElement | null>;
  isNearBottom: boolean;
  jumpToBottom: (behavior?: ScrollBehavior) => void;
} {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [isNearBottom, setIsNearBottom] = useState(true);
  const followingRef = useRef(true);
  const lastScrollTopRef = useRef(0);

  const scrollToBottom = useCallback((behavior: ScrollBehavior = 'auto') => {
    const el = containerRef.current;
    if (!el) return;
    const top = el.scrollHeight - el.clientHeight;
    if (behavior === 'smooth') {
      el.scrollTo({ top, behavior: 'smooth' });
    } else {
      el.scrollTop = top;
    }
  }, []);

  const jumpToBottom = useCallback(
    (behavior: ScrollBehavior = 'smooth') => {
      followingRef.current = true;
      lastScrollTopRef.current = containerRef.current?.scrollTop ?? 0;
      setIsNearBottom(true);
      scrollToBottom(behavior);
    },
    [scrollToBottom]
  );

  // Track whether the user is near the bottom. A scroll event that moves the
  // viewport upward is the user escaping the bottom; downward movement is
  // either the user returning to the bottom or our own auto-scroll keeping up
  // with streamed content. Content growth itself does not fire `scroll`, so a
  // streamed chunk can never flip `followingRef` off before we scroll to it.
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    lastScrollTopRef.current = el.scrollTop;
    const onScroll = () => {
      const distance = el.scrollHeight - el.scrollTop - el.clientHeight;
      const near = distance <= NEAR_BOTTOM_PX;
      const movedUp = el.scrollTop < lastScrollTopRef.current - 1;
      lastScrollTopRef.current = el.scrollTop;

      if (near) {
        followingRef.current = true;
      } else if (movedUp) {
        followingRef.current = false;
      }
      setIsNearBottom(near || followingRef.current);
    };
    el.addEventListener('scroll', onScroll, { passive: true });
    onScroll();
    return () => el.removeEventListener('scroll', onScroll);
  }, []);

  // Follow content growth in the same frame as the DOM mutation, before the
  // browser paints, so streamed chunks never visibly lag behind the viewport.
  useLayoutEffect(() => {
    const el = containerRef.current;
    if (!el || !followingRef.current) return;
    el.scrollTop = el.scrollHeight - el.clientHeight;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, dependencies);

  // Catch layout changes that do not depend on the React dependency list
  // (markdown blocks, images, code blocks expanding) and child swaps such as
  // the empty state being replaced by the message list.
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const stick = () => {
      if (!followingRef.current) return;
      el.scrollTop = el.scrollHeight - el.clientHeight;
    };

    const resizeObserver = new ResizeObserver(stick);
    resizeObserver.observe(el);

    const observedChildren = new Set<Element>();
    const observeChildren = () => {
      for (const child of observedChildren) {
        if (!el.contains(child)) {
          resizeObserver.unobserve(child);
          observedChildren.delete(child);
        }
      }
      for (const child of Array.from(el.children)) {
        if (observedChildren.has(child)) continue;
        observedChildren.add(child);
        resizeObserver.observe(child);
      }
    };
    observeChildren();

    const mutationObserver = new MutationObserver(() => {
      observeChildren();
      stick();
    });
    mutationObserver.observe(el, {
      childList: true,
      subtree: true,
      characterData: true,
    });

    return () => {
      resizeObserver.disconnect();
      mutationObserver.disconnect();
    };
  }, []);

  return { containerRef, isNearBottom, jumpToBottom };
}
