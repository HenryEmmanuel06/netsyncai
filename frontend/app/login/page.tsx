"use client";

import { useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";

import { getSupabaseBrowser, supabaseConfigured } from "@/lib/supabase";
import { Spinner } from "@/components/ui";

export default function LoginPage() {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [mode, setMode] = useState<"signin" | "signup">("signin");
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  if (!supabaseConfigured) {
    return (
      <main className="flex min-h-screen items-center justify-center p-8">
        <div className="card max-w-md p-6 text-sm text-[var(--color-text-dim)]">
          Supabase is not configured. Set
          <code className="mx-1">NEXT_PUBLIC_SUPABASE_URL</code> and
          <code className="mx-1">NEXT_PUBLIC_SUPABASE_ANON_KEY</code>
          in <code>.env.local</code>.
        </div>
      </main>
    );
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    const supabase = getSupabaseBrowser();
    if (!supabase) return;
    setBusy(true);
    setMessage(null);
    const { error } =
      mode === "signin"
        ? await supabase.auth.signInWithPassword({ email, password })
        : await supabase.auth.signUp({ email, password });
    setBusy(false);
    if (error) {
      setMessage(error.message);
    } else if (mode === "signup") {
      setMessage("Check your email to verify your account, then sign in.");
    } else {
      router.push("/dashboard");
    }
  }

  async function forgot() {
    const supabase = getSupabaseBrowser();
    if (!supabase) return;
    if (!email) {
      setMessage("Enter your email first, then tap Forgot password.");
      return;
    }
    setBusy(true);
    setMessage(null);
    const { error } = await supabase.auth.resetPasswordForEmail(email, {
      redirectTo: `${window.location.origin}/reset-password`,
    });
    setBusy(false);
    setMessage(error
      ? error.message
      : "Reset link sent — check your email (and spam).");
  }

  return (
    <main className="flex min-h-screen items-center justify-center p-8">
      <form onSubmit={submit} className="card w-full max-w-sm space-y-4 p-7">
        <Link href="/" className="flex items-center gap-2.5">
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src="/icons/netsync.png" alt="NetSync AI" className="h-9 w-9 rounded-xl" />
          <span className="font-semibold">NetSync AI</span>
        </Link>
        <h1 className="pt-2 text-xl font-semibold">
          {mode === "signin" ? "Welcome back" : "Create your account"}
        </h1>
        <input
          type="email"
          required
          placeholder="Email"
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          className="input w-full"
        />
        <input
          type="password"
          required
          minLength={8}
          placeholder="Password (min 8 chars)"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          className="input w-full"
        />
        {mode === "signin" && (
          <div className="-mt-1 text-right">
            <button type="button" onClick={forgot}
              className="text-xs text-[var(--color-text-dim)] hover:text-[var(--color-accent)]">
              Forgot password?
            </button>
          </div>
        )}
        {message && (
          <p className="text-sm text-[var(--color-text-dim)]">{message}</p>
        )}
        <button type="submit" disabled={busy}
          className="btn btn-primary w-full justify-center !py-2.5">
          {busy ? <Spinner size={15} /> : mode === "signin" ? "Sign in" : "Sign up"}
        </button>
        <button
          type="button"
          onClick={() => setMode(mode === "signin" ? "signup" : "signin")}
          className="w-full text-sm text-[var(--color-text-dim)] hover:text-[var(--color-text)]"
        >
          {mode === "signin"
            ? "Need an account? Sign up"
            : "Have an account? Sign in"}
        </button>
      </form>
    </main>
  );
}
