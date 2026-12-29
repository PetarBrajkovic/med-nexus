import { cleanup, fireEvent, render, screen } from "@solidjs/testing-library";
import { flush } from "solid-js";
import { afterEach, expect, it, vi } from "vitest";
import { LoginForm, RegisterForm, type AccountFormProps } from "./AccountForms";

const address = "Reader@Example.org";
const unicodeAddress = "读者@example.org";
const examplePassword = "  café🙂 phrase  ";
const registrationGuidance = "Use 12–128 characters.";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function setup(mode: "login" | "register" = "login") {
  const onSubmit = vi.fn<AccountFormProps["onSubmit"]>().mockResolvedValue(undefined);
  const Component = mode === "login" ? LoginForm : RegisterForm;
  render(() => <Component onSubmit={onSubmit} />);
  const action = mode === "login" ? "Log in" : "Create account";
  return {
    onSubmit,
    form: screen.getByRole<HTMLFormElement>("form", { name: action }),
    email: screen.getByLabelText<HTMLInputElement>("Email"),
    password: screen.getByLabelText<HTMLInputElement>("Password"),
    button: screen.getByRole<HTMLButtonElement>("button", { name: action }),
  };
}

function input(field: HTMLInputElement, value: string) {
  fireEvent.input(field, { target: { value } });
  flush();
}

async function settle() {
  await Promise.resolve();
  flush();
}

function alertText() {
  return screen.getByRole("alert").textContent;
}

function statusText() {
  return screen.getByRole("status").textContent;
}

it.each([
  ["login", "current-password"],
  ["register", "new-password"],
] as const)("exposes labeled, required %s fields and a native submit button, with no role field", (mode, autocomplete) => {
  const { form, email, password, button } = setup(mode);
  expect(email.type).toBe("text");
  expect(email.inputMode).toBe("email");
  expect(email.autocomplete).toBe("username");
  expect(password.type).toBe("password");
  expect(password.autocomplete).toBe(autocomplete);
  expect(email.required && password.required).toBe(true);
  expect([...form.elements]).toEqual([email, password, button]);
  expect(button.type).toBe("submit");
  if (mode === "register") {
    expect(document.getElementById(password.getAttribute("aria-describedby")!)?.textContent)
      .toBe(registrationGuidance);
  }
});

it.each([
  ["login", "ASCII", address],
  ["register", "ASCII", address],
  ["login", "seeded Unicode", unicodeAddress],
  ["register", "seeded Unicode", unicodeAddress],
] as const)("accepts the native %s submit path used by Enter for a %s address without serializing credentials", async (mode, _, value) => {
  const { form, email, password, button, onSubmit } = setup(mode);
  const url = location.href;
  const cookie = document.cookie;
  const store = vi.spyOn(Storage.prototype, "setItem");
  input(email, value);
  input(password, examplePassword);
  password.focus();
  expect(document.activeElement).toBe(password);
  expect(form.method).toBe("post");
  expect([...new FormData(form)]).toEqual([]);

  const submit = vi.fn((event: SubmitEvent) => event);
  form.addEventListener("submit", submit);
  form.requestSubmit(button);
  await settle();

  expect(submit).toHaveBeenCalledOnce();
  expect(submit.mock.results[0].value.defaultPrevented).toBe(true);
  expect(onSubmit).toHaveBeenCalledExactlyOnceWith({ email: value, password: examplePassword });
  expect(location.href).toBe(url);
  expect(document.cookie).toBe(cookie);
  expect(localStorage.length).toBe(0);
  expect(sessionStorage.length).toBe(0);
  expect(store).not.toHaveBeenCalled();
  expect(form.textContent).not.toContain(value);
  expect(form.textContent).not.toContain(examplePassword);
  expect(email.value).toBe("");
  expect(password.value).toBe("");
  expect(statusText()).toBe(mode === "login" ? "Logged in." : "Account created.");
});

it.each(["login", "register"] as const)("validates missing and malformed fields before %s and focuses the field to correct", mode => {
  const { email, password, button, onSubmit } = setup(mode);
  fireEvent.click(button);
  flush();
  expect(alertText()).toBe("Enter your email address.");
  expect(document.activeElement).toBe(email);
  expect(email.getAttribute("aria-invalid")).toBe("true");
  expect(email.getAttribute("aria-describedby")).toBe(screen.getByRole("alert").id);

  input(email, "not-an-email");
  expect(alertText()).toBe("");
  expect(email.hasAttribute("aria-invalid")).toBe(false);
  fireEvent.click(button);
  flush();
  expect(alertText()).toBe("Enter a valid email address.");
  expect(document.activeElement).toBe(email);

  input(email, address);
  fireEvent.click(button);
  flush();
  expect(alertText()).toBe("Enter your password.");
  expect(document.activeElement).toBe(password);
  expect(password.getAttribute("aria-invalid")).toBe("true");
  expect(password.getAttribute("aria-describedby")?.split(" ")).toContain(screen.getByRole("alert").id);
  expect(onSubmit).not.toHaveBeenCalled();
});

it.each(["login", "register"] as const)("rejects malformed addresses in %s", mode => {
  const { email, password, button, onSubmit } = setup(mode);
  input(password, examplePassword);
  for (const value of [
    "reader@@example.org",
    "@example.org",
    "reader@",
    "read er@example.org",
    "reader@exam\u0085ple.org",
    "reader\u007f@example.org",
    `${"🙂".repeat(241)}İ@EXAMPLE.ORG`,
  ]) {
    input(email, value);
    fireEvent.click(button);
    flush();
    expect(alertText(), `email ${JSON.stringify(value)}`).toBe("Enter a valid email address.");
    expect(document.activeElement).toBe(email);
    expect(onSubmit).not.toHaveBeenCalled();
  }
});

it.each(["login", "register"] as const)("accepts a 254-code-point normalized email in %s but submits the original", async mode => {
  const { email, password, button, onSubmit } = setup(mode);
  const value = ` \u0085${"🙂".repeat(240)}İ@EXAMPLE.ORG\u00a0 `;
  input(email, value);
  input(password, examplePassword);
  fireEvent.click(button);
  await settle();
  expect(onSubmit).toHaveBeenCalledExactlyOnceWith({ email: value, password: examplePassword });
  expect(alertText()).toBe("");
});

it.each([11, 129])("rejects %i Unicode code points for registration", length => {
  const { email, password, button, onSubmit } = setup("register");
  input(email, address);
  input(password, "🙂".repeat(length));
  fireEvent.click(button);
  flush();
  expect(alertText()).toBe(registrationGuidance);
  expect(document.activeElement).toBe(password);
  expect(onSubmit).not.toHaveBeenCalled();
});

it.each([12, 128])("accepts %i Unicode code points for registration without composition rules or truncation", async length => {
  const { email, password, button, onSubmit } = setup("register");
  const value = "🙂".repeat(length);
  input(email, address);
  input(password, value);
  fireEvent.click(button);
  await settle();
  expect(onSubmit).toHaveBeenCalledExactlyOnceWith({ email: address, password: value });
  expect(alertText()).toBe("");
});

it.each([
  ["login", "Logging in…", "Could not log in. Try again.", "Logged in."],
  ["register", "Creating account…", "Could not create the account. Try again.", "Account created."],
] as const)("blocks duplicate %s attempts while pending, hides rejection details, and lets the user retry", async (mode, pending, error, success) => {
  const { form, email, password, button, onSubmit } = setup(mode);
  let fail!: (error: Error) => void;
  onSubmit.mockReturnValueOnce(new Promise((_, reject) => { fail = reject; }));
  const firstPassword = mode === "login" ? "old" : examplePassword;
  input(email, address);
  input(password, firstPassword);
  form.requestSubmit(button);
  fireEvent.submit(form);
  flush();
  expect(onSubmit).toHaveBeenCalledExactlyOnceWith({ email: address, password: firstPassword });
  expect(statusText()).toBe(pending);
  expect(button.disabled && email.readOnly && password.readOnly).toBe(true);
  expect(alertText()).toBe("");

  fail(new Error(`Internal error with ${address} and ${firstPassword}`));
  await settle();
  expect(alertText()).toBe(error);
  expect(statusText()).toBe("");
  expect(button.disabled || email.readOnly || password.readOnly).toBe(false);
  expect(email.value).toBe(address);
  expect(password.value).toBe(firstPassword);
  expect(onSubmit).toHaveBeenCalledTimes(1);

  input(password, " updated phrase ");
  fireEvent.click(button);
  await settle();
  expect(onSubmit).toHaveBeenCalledTimes(2);
  expect(onSubmit).toHaveBeenLastCalledWith({ email: address, password: " updated phrase " });
  expect(alertText()).toBe("");
  expect(statusText()).toBe(success);
});
