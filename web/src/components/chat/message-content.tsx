/* eslint-disable @typescript-eslint/no-unused-vars */
'use client';

import { cn } from '@/lib/utils';
import { memo } from 'react';
import ReactMarkdown, { type Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';

interface MessageContentProps {
  content: string;
  className?: string;
  isStreaming?: boolean;
}

const markdownComponents: Components = {
  a: ({ node, ...props }) => (
    <a
      {...props}
      target="_blank"
      rel="noreferrer noopener"
      className="text-primary underline underline-offset-2 hover:text-primary/80"
    />
  ),
  pre: ({ node, ...props }) => (
    <pre
      {...props}
      className="my-1.5 overflow-x-auto rounded-lg bg-muted/40 border border-border/60 p-2.5 font-mono text-xs leading-normal"
    />
  ),
  code: ({ node, className, children, ...props }) => {
    const isBlock = Boolean(className?.includes('language-'));
    if (isBlock) {
      return (
        <code {...props} className={cn('font-mono text-success', className)}>
          {children}
        </code>
      );
    }
    return (
      <code
        {...props}
        className="rounded bg-muted/60 px-1 py-px font-mono text-[0.85em] text-foreground"
      >
        {children}
      </code>
    );
  },
  p: ({ node, ...props }) => (
    <p {...props} className="my-1.5 first:mt-0 last:mb-0" />
  ),
  ul: ({ node, ...props }) => (
    <ul {...props} className="my-1.5 list-disc pl-4 space-y-0.5" />
  ),
  ol: ({ node, ...props }) => (
    <ol {...props} className="my-1.5 list-decimal pl-4 space-y-0.5" />
  ),
  h1: ({ node, ...props }) => (
    <h1 {...props} className="mt-2 mb-0.5 text-lg font-semibold" />
  ),
  h2: ({ node, ...props }) => (
    <h2 {...props} className="mt-2 mb-0.5 text-base font-semibold" />
  ),
  h3: ({ node, ...props }) => (
    <h3 {...props} className="mt-1.5 mb-0.5 text-sm font-semibold" />
  ),
  blockquote: ({ node, ...props }) => (
    <blockquote
      {...props}
      className="my-1.5 border-l-2 border-border pl-2.5 text-muted-foreground italic"
    />
  ),
  table: ({ node, ...props }) => (
    <div className="my-1.5 overflow-x-auto">
      <table {...props} className="w-full border-collapse text-xs" />
    </div>
  ),
  th: ({ node, ...props }) => (
    <th
      {...props}
      className="border border-border/60 bg-muted/40 px-1.5 py-0.5 text-left font-semibold"
    />
  ),
  td: ({ node, ...props }) => (
    <td {...props} className="border border-border/60 px-1.5 py-0.5" />
  ),
  hr: ({ node, ...props }) => (
    <hr {...props} className="my-2 border-border/60" />
  ),
};

export const MessageContent = memo(function MessageContent({
  content,
  className,
  isStreaming = false,
}: MessageContentProps) {
  return (
    <div
      className={cn(
        'prose-chat leading-normal break-words [overflow-wrap:anywhere] text-sm sm:text-base',
        className
      )}
    >
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={markdownComponents}
      >
        {content}
      </ReactMarkdown>
      {isStreaming && (
        <span className="ml-0.5 inline-block h-3.5 w-1.5 animate-pulse rounded-xs bg-primary align-middle" />
      )}
    </div>
  );
});
