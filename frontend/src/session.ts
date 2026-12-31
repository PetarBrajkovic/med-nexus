import { createContext, createSignal, flush, onCleanup } from "solid-js";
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
  let channel: BroadcastChannel | undefined = new BroadcastChannel("mednexus:session");
  let restoring: AbortController | undefined;
  let mutating = false;
  onCleanup(() => {
    restoring?.abort();
    channel?.close();
    channel = undefined;
  });

  async function restore() {
    restoring?.abort();
    const controller = new AbortController();
    restoring = controller;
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
    } finally {
      if (restoring === controller) restoring = undefined;
    }
  }

  function sessionChanged(next: SessionState) {
    restoring?.abort();
    setState(next);
    channel?.postMessage(null);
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

  function revokeAdminAccess(user: Identity) {
    if (user.role === "admin" && identity() === user) {
      setState({ kind: "signed-in", identity: { ...user, role: "user" } });
    }
  }

  async function submit(mode: "login" | "register", credentials: AccountCredentials) {
    if (mutating) throw new Error("Account request already in progress");
    mutating = true;
    try {
      if (mode === "login") {
        sessionChanged({ kind: "signed-in", identity: await login(credentials) });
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
    sessionChanged({ kind: "guest" });
  }

  function retryRestore() {
    setState({ kind: "checking" });
    flush();
    void restore();
  }

  channel.onmessage = retryRestore;
  void restore();
  return { state, identity, retryRestore, expire, revokeAdminAccess, submit, signOut };
}

export const Session = createContext<ReturnType<typeof createSession>>();
