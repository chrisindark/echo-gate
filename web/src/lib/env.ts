import { z } from 'zod';

const publicEnvSchema = z.object({
  NEXT_PUBLIC_API_BASE_URL: z.string().url().optional(),
  NEXT_PUBLIC_APP_URL: z.string().url().optional(),
  NEXT_PUBLIC_SUPABASE_URL: z.string().url().optional(),
  NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY: z.string().min(1).optional(),
  NEXT_PUBLIC_SUPABASE_OAUTH_PROVIDERS: z.string().optional(),
  NEXT_PUBLIC_SENTRY_DSN: z.string().url().optional(),
  NEXT_PUBLIC_PRIVACY_EMAIL: z.string().optional(),
});

export type PublicEnv = z.infer<typeof publicEnvSchema>;

/**
 * Validates `NEXT_PUBLIC_*` environment variables with `zod`.
 * Empty strings are treated as unset while malformed URLs fail fast.
 */
export function parsePublicEnv(
  raw: Record<string, string | undefined> = {
    NEXT_PUBLIC_API_BASE_URL: process.env.NEXT_PUBLIC_API_BASE_URL || undefined,
    NEXT_PUBLIC_APP_URL: process.env.NEXT_PUBLIC_APP_URL || undefined,
    NEXT_PUBLIC_SUPABASE_URL: process.env.NEXT_PUBLIC_SUPABASE_URL || undefined,
    NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY:
      process.env.NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY || undefined,
    NEXT_PUBLIC_SUPABASE_OAUTH_PROVIDERS:
      process.env.NEXT_PUBLIC_SUPABASE_OAUTH_PROVIDERS || undefined,
    NEXT_PUBLIC_SENTRY_DSN: process.env.NEXT_PUBLIC_SENTRY_DSN || undefined,
    NEXT_PUBLIC_PRIVACY_EMAIL:
      process.env.NEXT_PUBLIC_PRIVACY_EMAIL || undefined,
  }
): PublicEnv {
  const result = publicEnvSchema.safeParse(raw);
  if (!result.success) {
    const issues = result.error.issues
      .map((i) => `${i.path.join('.') || 'env'}: ${i.message}`)
      .join('; ');
    throw new Error(`Invalid public environment configuration: ${issues}`);
  }
  return result.data;
}

export const publicEnv = parsePublicEnv();
