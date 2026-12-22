/** Status shown with an icon AND text, never colour alone (spec 8.4). */
const STYLES: Record<string, { icon: string; cls: string }> = {
  ok: { icon: "✓", cls: "bg-green-100 text-green-900" },
  warn: { icon: "!", cls: "bg-amber-100 text-amber-900" },
  error: { icon: "✕", cls: "bg-red-100 text-red-900" },
};

export function StatusChip({ label, tone }: { label: string; tone: "ok" | "warn" | "error" }) {
  const s = STYLES[tone];
  return (
    <span className={`inline-flex items-center gap-1 rounded px-2 py-0.5 text-xs font-medium ${s.cls}`}>
      <span aria-hidden="true">{s.icon}</span>
      {label}
    </span>
  );
}
