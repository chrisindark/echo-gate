import Link from 'next/link';

export default function NotFound() {
  return (
    <main className="flex min-h-[60vh] flex-col items-center justify-center gap-4 px-6 text-center">
      <h1 className="text-2xl font-semibold">Page not found</h1>
      <p className="max-w-md text-sm opacity-80">
        The page you requested does not exist or may have been moved.
      </p>
      <Link
        href="/"
        className="rounded-md border px-4 py-2 text-sm font-medium hover:opacity-80"
      >
        Go home
      </Link>
    </main>
  );
}
