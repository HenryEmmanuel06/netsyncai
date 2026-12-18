"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";

import { getSupabaseBrowser, supabaseConfigured } from "@/lib/supabase";
import { Spinner } from "@/components/ui";

/** Landing page for Supabase password-recovery emails. The link carries a
 *  recovery code/token — the browser client exchanges it for a session
 *  (detectSessionInUrl), which lets updateUser set the new password. */
export default function ResetPasswordPage() {
  const router = useRouter();
  const [checking, setChecking] = useState(true);
  const [ready, setReady] = useState(false);
  const [pw1, setPw1] = useState("");
  const [pw2, setPw2] = useState("");
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);

  useEffect(() => {
    const sb = getSupabaseBrowser();
    if (!sb) { setChecking(false); return; }
    let mounted = true;
    const { data: sub } = sb.auth.onAuthStateChange((event, session) => {
      if (!mounted) return;
      if (event === "PASSWORD_RECOVERY" || session) {
        setReady(true);
        setChecking(false);
      }
    });
    sb.auth.getSession().then(({ data }) => {
      if (!mounted) return;
      if (data.session) setReady(true);
      setChecking(false);
    });
    return () => { mounted = false; sub.subscription.unsubscribe(); };
  }, []);

  if (!supabaseConfigured) {
    return (
      <main className="flex min-h-screen items-center justify-center p-8">
        <div className="card max-w-md p-6 text-sm text-[var(--color-text-dim)]">
          Supabase is not configured.
        </div>
      </main>
    );
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    const supabase = getSupabaseBrowser();
    if (!supabase) return;
    if (pw1 !== pw2) {
      setMessage("Passwords don't match.");
      return;
    }
    setBusy(true);
    setMessage(null);
    const { error } = await supabase.auth.updateUser({ password: pw1 });
    if (error) {
      setBusy(false);
      setMessage(error.message);
      return;
    }
    setDone(true);
    // end the recovery session — the next sign-in proves the new password
    await supabase.auth.signOut();
    setTimeout(() => router.replace("/login"), 2000);
  }

  return (
    <main className="flex min-h-screen items-center justify-center p-8">
      <form onSubmit={submit} className="card w-full max-w-sm space-y-4 p-7">
        <Link href="/" className="flex items-center gap-2.5">
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src="/icons/netsync.png" alt="NetSync AI" className="h-9 w-9 rounded-xl" />
          <span className="font-semibold">NetSync AI</span>
        </Link>
        <h1 className="pt-2 text-xl font-semibold">Set a new password</h1>

        {checking ? (
          <div className="flex items-center gap-2 text-sm text-[var(--color-text-dim)]">
            <Spinner size={15} /> Checking your reset link…
          </div>
        ) : done ? (
          <p className="text-sm text-[var(--color-online)]">
            Password updated — taking you to sign in…
          </p>
        ) : !ready ? (
          <div className="space-y-3">
            <p className="text-sm text-[var(--color-text-dim)]">
              This reset link is invalid or expired — links work once and
              only for a short time. Request a fresh one from the sign-in page.
            </p>
            <Link href="/login" className="btn btn-primary w-full justify-center !py-2.5">
              Back to sign in
            </Link>
          </div>
        ) : (
          <>
            <input
              type="password"
              required
              minLength={8}
              placeholder="New password (min 8 chars)"
              value={pw1}
              onChange={(e) => setPw1(e.target.value)}
              className="input w-full"
            />
            <input
              type="password"
              required
              minLength={8}
              placeholder="Confirm new password"
              value={pw2}
              onChange={(e) => setPw2(e.target.value)}
              className="input w-full"
            />
            {message && (
              <p className="text-sm text-[var(--color-text-dim)]">{message}</p>
            )}
            <button type="submit" disabled={busy}
              className="btn btn-primary w-full justify-center !py-2.5">
              {busy ? <Spinner size={15} /> : "Update password"}
            </button>
          </>
        )}
      </form>
    </main>
  );
}
