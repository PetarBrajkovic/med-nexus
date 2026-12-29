import { createContext, createSignal, onCleanup } from "solid-js";
import { ApiRequestError } from "./api";
import { login, logout, readSession, register, type AccountCredentials, type Identity } from "./auth";

type SessionState =
  | { kind: "checking" }
  | { kind: "unavailable"; message: string }
  | { kind: "guest"; notice?: string }
  | { kind: "signed-in"; identity: Identity };

function unauthorized(error: unknown) {
  return error instanceof ApiRequestError && error.status === 401;
}

export function createSession() {
  const [state, setState] = createSignal<SessionState>({ kind: "checking" });
  const controller = new AbortController();
  let mutating = false;
  onCleanup(() => controller.abort());

  async function restore() {
    try {
      const identity = await readSession(AbortSignal.any([controller.signal, AbortSignal.timeout(15_000)]));
      if (!controller.signal.aborted) setState({ kind: "signed-in", identity });
    } catch (error) {
      if (controller.signal.aborted) return;
      if (unauthorized(error)) {
        setState({ kind: "guest" });
      } else {
        const message = error instanceof ApiRequestError && error.status === 403
          ? error.message : "Could not check your session.";
        setState({ kind: "unavailable", message });
      }
    }
  }

  function identity() {
    const current = state();
    return current.kind === "signed-in" ? current.identity : undefined;
  }

  function expire(user: Identity) {
    if (identity() === user) {
      setState({ kind: "guest", notice: "Your session expired. Log in again." });
    }
  }

  async function submit(mode: "login" | "register", credentials: AccountCredentials) {
    if (mutating) throw new Error("Account request already in progress");
    mutating = true;
    try {
      if (mode === "login") {
        setState({ kind: "signed-in", identity: await login(credentials) });
      } else {
        await register(credentials);
        setState({ kind: "guest", notice: "Account created. Log in to continue." });
      }
    } finally {
      mutating = false;
    }
  }

  async function signOut() {
    if (mutating) throw new Error("Account request already in progress");
    mutating = true;
    try {
      await logout();
    } catch (error) {
      if (!unauthorized(error)) throw error;
    } finally {
      mutating = false;
    }
    setState({ kind: "guest" });
  }

  function retryRestore() {
    setState({ kind: "checking" });
    void restore();
  }

  void restore();
  return { state, identity, retryRestore, expire, submit, signOut };
}

export const Session = createContext<ReturnType<typeof createSession>>();
