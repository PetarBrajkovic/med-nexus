import { createSignal, createUniqueId } from "solid-js";
import "./account-forms.css";

export type AccountCredentials = { email: string; password: string };
export type AccountFormProps = {
  onSubmit: (credentials: AccountCredentials) => Promise<void>;
};

const maxEmailLength = 254;
const minPasswordLength = 12;
const maxPasswordLength = 128;
const passwordGuidance = `Use ${minPasswordLength}–${maxPasswordLength} characters.`;

const copy = {
  login: {
    action: "Log in",
    pending: "Logging in…",
    success: "Logged in.",
    failure: "Wrong email or password",
    autocomplete: "current-password",
  },
  register: {
    action: "Create account",
    pending: "Creating account…",
    success: "Account created.",
    failure: "Could not create the account. Try again.",
    autocomplete: "new-password",
  },
} as const;

type Field = "email" | "password";
type Feedback =
  | { kind: "idle" | "pending" | "success" | "failed" }
  | { kind: "invalid"; field: Field; message: string };

export function LoginForm(props: AccountFormProps) {
  return <AccountForm mode="login" onSubmit={props.onSubmit} />;
}

export function RegisterForm(props: AccountFormProps) {
  return <AccountForm mode="register" onSubmit={props.onSubmit} />;
}

function AccountForm(props: AccountFormProps & { mode: keyof typeof copy }) {
  const text = copy[props.mode];
  const isRegistration = props.mode === "register";
  const id = createUniqueId();
  const emailId = `${id}-email`;
  const passwordId = `${id}-password`;
  const guidanceId = `${id}-guidance`;
  const errorId = `${id}-error`;
  let emailInput!: HTMLInputElement;
  let passwordInput!: HTMLInputElement;
  let inFlight = false;
  const [feedback, setFeedback] = createSignal<Feedback>({ kind: "idle" });
  const pending = () => feedback().kind === "pending";
  const invalid = (field: Field) => {
    const current = feedback();
    return current.kind === "invalid" && current.field === field;
  };
  const passwordDescription = () =>
    [isRegistration && guidanceId, invalid("password") && errorId].filter(Boolean).join(" ") || undefined;
  const error = () => {
    const current = feedback();
    if (current.kind === "invalid") return current.message;
    return current.kind === "failed" ? text.failure : "";
  };

  function invalidField(field: Field, message: string) {
    setFeedback({ kind: "invalid", field, message });
    (field === "email" ? emailInput : passwordInput).focus();
  }

  function clearFeedback() {
    if (!inFlight) setFeedback({ kind: "idle" });
  }

  async function submit(event: SubmitEvent) {
    event.preventDefault();
    if (inFlight) return;

    const email = emailInput.value;
    const password = passwordInput.value;
    const emailForValidation = email.replace(/^\p{White_Space}+|\p{White_Space}+$/gu, "").toLowerCase();
    if (!emailForValidation) return invalidField("email", "Enter your email address.");
    if (
      Array.from(emailForValidation).length > maxEmailLength ||
      /[\p{White_Space}\p{Cc}]/u.test(emailForValidation) ||
      !/^[^@]+@[^@]+$/u.test(emailForValidation)
    ) {
      return invalidField("email", "Enter a valid email address.");
    }
    if (!password) return invalidField("password", "Enter your password.");
    if (isRegistration) {
      const length = Array.from(password).length;
      if (length < minPasswordLength || length > maxPasswordLength) {
        return invalidField("password", passwordGuidance);
      }
    }

    inFlight = true;
    setFeedback({ kind: "pending" });
    try {
      await props.onSubmit({ email, password });
      emailInput.value = "";
      passwordInput.value = "";
      setFeedback({ kind: "success" });
    } catch {
      setFeedback({ kind: "failed" });
    } finally {
      inFlight = false;
    }
  }

  return (
    <form class="account-form" aria-label={text.action} method="post" novalidate onSubmit={submit}>
      <div class="account-field">
        <label for={emailId}>Email</label>
        <input id={emailId} ref={emailInput} type="text" inputmode="email" autocomplete="username" required
          readonly={pending()} onInput={clearFeedback} aria-invalid={invalid("email") ? "true" : undefined}
          aria-describedby={invalid("email") ? errorId : undefined} />
      </div>
      <div class="account-field">
        <label for={passwordId}>Password</label>
        <input id={passwordId} ref={passwordInput} type="password" autocomplete={text.autocomplete} required
          readonly={pending()} onInput={clearFeedback} aria-invalid={invalid("password") ? "true" : undefined}
          aria-describedby={passwordDescription()} />
        {isRegistration && <p id={guidanceId}>{passwordGuidance}</p>}
      </div>
      <button type="submit" disabled={pending()}>{text.action}</button>
      <p id={errorId} role="alert" class="error">{error()}</p>
      <p role="status">{pending() ? text.pending : feedback().kind === "success" ? text.success : ""}</p>
    </form>
  );
}
