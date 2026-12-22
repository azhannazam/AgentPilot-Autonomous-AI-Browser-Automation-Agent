export function ErrorBanner({ message }: { message: string }) {
  return (
    <p role="alert" className="rounded border border-red-300 bg-red-50 px-3 py-2 text-sm text-red-900">
      <span aria-hidden="true">✕ </span>
      {message}
    </p>
  );
}
