import { isRecord, requestApi } from "./api";

export type AccountCredentials = { email: string; password: string };
export type Identity = { email: string; role: "user" | "admin" };

async function identity(response: Response): Promise<Identity> {
  const body: unknown = await response.json();
  if (!isRecord(body) || typeof body.email !== "string" || !body.email.trim() ||
      (body.role !== "user" && body.role !== "admin")) {
    throw new Error("Invalid session response");
  }
  return { email: body.email, role: body.role };
}

export async function readSession(signal: AbortSignal) {
  return identity(await requestApi("me", { signal }));
}

function sendCredentials(path: "login" | "register", { email, password }: AccountCredentials) {
  return requestApi(path, {
    method: "POST",
    signal: AbortSignal.timeout(15_000),
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, password }),
  });
}

export async function login(credentials: AccountCredentials) {
  return identity(await sendCredentials("login", credentials));
}

export async function register(credentials: AccountCredentials) {
  await sendCredentials("register", credentials);
}

export async function logout() {
  await requestApi("logout", { method: "POST", signal: AbortSignal.timeout(15_000) });
}
