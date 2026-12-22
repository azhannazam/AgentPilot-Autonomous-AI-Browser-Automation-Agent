import { Link } from "react-router-dom";
import type { User } from "../types/api";

/** Phone "More" tab (spec 8.1): the destinations that do not fit in the bottom bar. */
export function MorePage({ user, onLogout }: { user: User; onLogout: () => void }) {
  const item = "flex items-center gap-3 rounded border bg-white px-4 py-3";
  return (
    <div className="mx-auto max-w-md space-y-2">
      <h1 className="text-xl font-semibold">More</h1>
      <Link to="/evaluation" className={item}>
        <span aria-hidden="true">◎</span> Evaluation
      </Link>
      <Link to="/audit" className={item}>
        <span aria-hidden="true">⛓</span> Audit log
      </Link>
      {user.role === "admin" && (
        <Link to="/settings" className={item}>
          <span aria-hidden="true">⚙</span> Settings
        </Link>
      )}
      <p className="px-1 text-sm text-slate-600">
        Signed in as {user.display_name} ({user.role})
      </p>
      <button className={`${item} w-full text-left`} onClick={onLogout}>
        <span aria-hidden="true">⎋</span> Sign out
      </button>
    </div>
  );
}
