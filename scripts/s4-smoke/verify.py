import argparse
from dataclasses import dataclass
import importlib.util
from pathlib import Path
import secrets
import sys
import tempfile
from time import monotonic
from traceback import extract_tb

import httpx
from playwright.sync_api import expect, sync_playwright
from pymysql.cursors import DictCursor

S3 = Path(__file__).resolve().parents[1] / "s3-smoke"
sys.path.insert(0, str(S3))
spec = importlib.util.spec_from_file_location("s3_smoke", S3 / "verify.py")
s3 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(s3)
s1, s2, require = s3.s1, s3.s2, s3.require
BASE = s1.BASE
ORIGIN = {"Origin": BASE}
FOREIGN = {"Origin": "https://other.example.org"}
COOKIE = "mednexus_session"
PMID = s3.PMID
PDF_NAME = s3.PDF_NAME


@dataclass
class Inventory:
    documents: dict
    sections: dict
    jobs: tuple
    users: tuple
    uploads: dict
    points: dict


def inventory(stack):
    with stack.database() as db, db.cursor(DictCursor) as cursor:
        cursor.execute("SELECT BIN_TO_UUID(id) AS uuid, documents.* FROM documents")
        documents = {row["uuid"]: row for row in cursor.fetchall()}
        cursor.execute("SELECT BIN_TO_UUID(document_id) AS uuid, section_summaries.* FROM section_summaries")
        sections = {(row["uuid"], row["section_index"]): row for row in cursor.fetchall()}
        cursor.execute("SELECT * FROM ingest_jobs ORDER BY id")
        jobs = tuple(cursor.fetchall())
        cursor.execute("SELECT id, email, role FROM users ORDER BY id")
        users = tuple(cursor.fetchall())
    uploads = {path.name: path.read_bytes() for path in (stack.work / "data/uploads").iterdir() if path.is_file()}
    points = {point["id"]: point["payload"] for point in s3.scroll(stack)}
    return Inventory(documents, sections, jobs, users, uploads, points)


def verify_deletion(before, after, target, survivor):
    require(target != survivor and target in before.documents and survivor in before.documents,
            "Missing target or unrelated MySQL document before deletion")
    require(any(key[0] == target for key in before.sections), "Missing target MySQL sections before deletion")
    require(f"{target}.pdf" in before.uploads, "Missing target PDF on disk before deletion")
    require({target, survivor} <= {chunk["document_id"] for chunk in before.points.values()},
            "Missing target or unrelated Qdrant chunks before deletion")
    require(after.documents == {key: row for key, row in before.documents.items() if key != target},
            "MySQL did not remove only the target document")
    require(after.sections == {key: row for key, row in before.sections.items() if key[0] != target},
            "MySQL did not remove only the target sections")
    require(after.jobs == before.jobs and after.users == before.users, "Deletion changed jobs or users")
    require(after.uploads == {key: data for key, data in before.uploads.items() if key != f"{target}.pdf"},
            "Disk did not remove only the target PDF")
    require(after.points == {key: chunk for key, chunk in before.points.items() if chunk["document_id"] != target},
            "Qdrant did not remove only the target chunks")


def button_request(page, button, method, path, status):
    started = monotonic()
    with page.expect_response(lambda r: r.url == BASE + path and r.request.method == method) as incoming:
        button.click()
    response = incoming.value
    require(response.status == status, f"{method} {path}: HTTP {response.status}, expected {status}")
    print(f"{method} {path}: HTTP {status} in {monotonic() - started:.2f}s")


def submit_account(page, action, path, credentials, status):
    form = page.get_by_role("form", name=action)
    form.get_by_label("Email").fill(credentials["email"])
    form.get_by_label("Password", exact=True).fill(credentials["password"])
    button_request(page, form.get_by_role("button", name=action), "POST", path, status)


def session_cookie(page):
    return next((cookie for cookie in page.context.cookies(BASE + "/api/me") if cookie["name"] == COOKIE), None)


def session_row(stack, value):
    with stack.database() as db, db.cursor() as cursor:
        cursor.execute("SELECT data, expires_at FROM sessions WHERE id = %s", (value,))
        return cursor.fetchone()


def profile(page, credentials, role):
    response = page.request.get(BASE + "/api/me")
    require(response.status == 200 and response.json() == {"email": credentials["email"], "role": role},
            f"Expected /api/me to identify the {role} session")


def denial(label, status, body, expected, code):
    require(status == expected and body.get("error", {}).get("code") == code,
            f"{label}: HTTP {status}, expected HTTP {expected} ({code})")


def sign_in(stack, reader, admin, credentials):
    guest = reader.request.get(BASE + "/api/me")
    denial("Guest profile", guest.status, guest.json(), 401, "unauthorized")
    reader.goto(BASE + "/register")
    submit_account(reader, "Create account", "/api/register", credentials, 201)
    expect(reader.get_by_role("heading", name="Log in", exact=True)).to_be_visible()
    require(session_cookie(reader) is None, "Registration signed in automatically")
    wrong = credentials | {"password": secrets.token_hex(24)}
    submit_account(reader, "Log in", "/api/login", wrong, 401)
    expect(reader.get_by_role("alert")).to_have_text("Wrong email or password")
    require(session_cookie(reader) is None, "Wrong password created a session cookie")
    submit_account(reader, "Log in", "/api/login", credentials, 200)
    expect(reader.get_by_role("heading", name="Evidence search")).to_be_visible()
    profile(reader, credentials, "user")
    cookie = session_cookie(reader)
    require(cookie and cookie["httpOnly"] and cookie["sameSite"] == "Lax" and cookie["path"] == "/api",
            "Reader session cookie does not match the browser contract")
    require(session_row(stack, cookie["value"]) is not None, "Reader cookie missing from MySQL sessions")
    admin.goto(BASE + "/login")
    submit_account(admin, "Log in", "/api/login", stack.admin, 200)
    profile(admin, stack.admin, "admin")
    require(session_cookie(admin)["value"] != cookie["value"], "Reader and admin must have distinct sessions")


def check_rejected(stack, page, method, path, code, *, headers=ORIGIN, **body):
    stack.check_running()
    before = inventory(stack)
    if code == "untrusted_origin":
        cookie = session_cookie(page)["value"]
        session = session_row(stack, cookie)
        require(session is not None, "Missing active session before foreign write")
    started = monotonic()
    response = page.request.fetch(BASE + path, method=method, headers=headers, **body)
    denial(f"{method} {path}", response.status, response.json(), 403, code)
    elapsed = monotonic() - started
    require(inventory(stack) == before, f"Denied {method} {path} changed stored data")
    if code == "untrusted_origin":
        require(session_row(stack, cookie) == session and session_cookie(page)["value"] == cookie,
                f"Foreign {method} {path} changed the session")
    print(f"{method} {path}: HTTP 403 {code} in {elapsed:.2f}s; stores unchanged")


def denied_writes(stack, reader, admin, credentials, job_id, promote, delete):
    for path in ("/import", "/admin"):
        reader.goto(BASE + path)
        expect(reader.get_by_role("heading", name="Access denied")).to_be_visible()
    cases = (
        ("POST", "/api/imports/pubmed", {"data": {"pmids": [PMID]}}),
        ("POST", promote, {}),
        ("DELETE", delete, {}),
    )
    reader_cookie = session_cookie(reader)["value"]
    admin_cookie = session_cookie(admin)["value"]
    for method, path, body in cases:
        check_rejected(stack, reader, method, path, "forbidden", **body)
        check_rejected(stack, admin, method, path, "untrusted_origin", headers=FOREIGN, **body)
    check_rejected(stack, reader, "POST", "/api/documents/pdf", "untrusted_origin", headers=FOREIGN,
                   multipart={"file": {"name": "rejected.pdf", "mimeType": "application/pdf",
                                       "buffer": s3.pdf_bytes()}})
    check_rejected(stack, reader, "POST", "/api/logout", "untrusted_origin", headers=FOREIGN)
    require(session_cookie(reader)["value"] == reader_cookie and session_cookie(admin)["value"] == admin_cookie,
            "A denied write changed an active browser cookie")
    profile(reader, credentials, "user")
    profile(admin, stack.admin, "admin")
    job = reader.request.get(f"{BASE}/api/imports/{job_id}")
    require(job.status == 200 and job.json()["kind"] == "pdf", "Reader could not read the PDF job")


def confirm(page, control, method, path, prompt):
    dialogs = []

    def accept(dialog):
        dialogs.append(dialog.message == prompt and dialog.type == "confirm")
        if dialogs[-1]:
            dialog.accept()
        else:
            dialog.dismiss()

    page.once("dialog", accept)
    button_request(page, control, method, path, 204)
    require(dialogs == [True], "Missing or incorrect admin confirmation")


def promote_and_logout(stack, reader, admin, credentials, promote, delete):
    reader_cookie = session_cookie(reader)["value"]
    admin.goto(BASE + "/admin")
    row = admin.get_by_role("region", name="Users").get_by_role("listitem").filter(has_text=credentials["email"])
    confirm(admin, row.get_by_role("button", name="Promote to admin"), "POST", promote,
            f"Promote {credentials['email']} to admin?")
    require(session_cookie(reader)["value"] == reader_cookie, "Promotion changed reader cookie before /api/me")
    profile(reader, credentials, "admin")
    require(session_cookie(reader)["value"] == reader_cookie and session_row(stack, reader_cookie) is not None,
            "Promoted admin was not using the existing MySQL session")
    reader.reload()
    expect(reader.get_by_role("heading", name="Administration")).to_be_visible()
    expect(reader.get_by_role("link", name="PubMed import")).to_be_visible()
    print("Promotion: next request returned admin on the same cookie; admin UI visible after reload")

    before = inventory(stack)
    require(session_cookie(reader)["value"] == reader_cookie and session_row(stack, reader_cookie) is not None,
            "Cookie selected for replay is not the live session being logged out")
    button_request(reader, reader.get_by_role("button", name="Log out"), "POST", "/api/logout", 204)
    expect(reader.get_by_role("heading", name="Log in", exact=True)).to_be_visible()
    require(session_cookie(reader) is None and session_row(stack, reader_cookie) is None,
            "Logout did not clear the cookie and remove the MySQL session")
    replay = ORIGIN | {"Cookie": f"{COOKIE}={reader_cookie}"}
    started = monotonic()
    with httpx.Client(trust_env=False, timeout=5) as client:
        for method, path in (("GET", "/api/me"), ("DELETE", delete)):
            response = client.request(method, BASE + path, headers=replay)
            denial(f"Revoked {method}", response.status_code, response.json(), 401, "unauthorized")
    require(session_row(stack, reader_cookie) is None and inventory(stack) == before,
            "Logout or replay changed the domain stores or revived the session")
    profile(admin, stack.admin, "admin")
    print(f"Logout: cookie and MySQL session gone; both replays HTTP 401 in {monotonic() - started:.2f}s; "
          "other admin session and domain stores unchanged")


def checks(stack, reader, admin):
    credentials = {"email": "smoke-reader@example.org", "password": secrets.token_hex(24)}
    sign_in(stack, reader, admin, credentials)
    receipt, started = s3.upload(reader, PDF_NAME)
    expect(reader.get_by_role("region", name="Generated summaries")).to_be_visible(timeout=180_000)
    target = receipt["document_id"]
    summary = admin.request.get(f"{BASE}/api/documents/{target}/summary")
    require(summary.status == 200 and summary.json() == s3.persisted_summary(stack, receipt),
            "Admin cannot read the regular user's persisted PDF summary")
    s3.verify_search(admin, target)
    print(f"PDF: indexed and visible to the other account in {monotonic() - started:.2f}s")

    initial = inventory(stack)
    (user,) = [row for row in initial.users if row["email"] == credentials["email"]]
    require(initial.documents[target]["uploaded_by"] == user["id"]
            and initial.uploads.get(f"{target}.pdf") == s3.pdf_bytes(),
            "PDF did not originate from the regular user's real upload")
    promote = f"/api/admin/users/{user['id']}/promote"
    delete = f"/api/admin/documents/{target}"
    denied_writes(stack, reader, admin, credentials, receipt["job_id"], promote, delete)

    job_id, started = s1.submit(admin, [PMID], 0)
    region = admin.get_by_role("region", name="Ingest job")
    completed = region.get_by_role("heading", name=f"Job {job_id}: completed")
    interrupted = region.get_by_role("heading", name=f"Job {job_id}: interrupted")
    expect(completed.or_(interrupted)).to_be_visible(timeout=150_000)
    response = admin.request.get(f"{BASE}/api/imports/{job_id}")
    require(response.status == 200, "Admin could not read the PubMed job")
    job = response.json()
    require((job["kind"], job["status"], job["indexed"], job["failed"], job["skipped"])
            == ("pubmed", "completed", 1, 0, 0),
            f"Admin PubMed import did not index the expected abstract (HTTP 200, "
            f"{job['status']}, indexed={job['indexed']}, failed={job['failed']}, skipped={job['skipped']})")
    print(f"Admin PubMed import: one abstract indexed in {monotonic() - started:.2f}s")
    denied = reader.request.get(f"{BASE}/api/imports/{job_id}")
    denial("Reader PubMed status", denied.status, denied.json(), 403, "forbidden")

    promote_and_logout(stack, reader, admin, credentials, promote, delete)
    before = inventory(stack)
    (survivor,) = [uuid for uuid, row in before.documents.items() if row["pmid"] == PMID and row["status"] == "indexed"]
    title = before.documents[survivor]["title"]
    pdf_title = f"{PDF_NAME} ({target})"
    documents = admin.get_by_role("region", name="Documents")
    row = documents.get_by_role("listitem").filter(has=admin.get_by_role("heading", name=pdf_title, exact=True))
    confirm(admin, row.get_by_role("button", name="Delete document"), "DELETE", delete,
            f"Delete {pdf_title} from the shared knowledge base?")
    expect(documents.get_by_text(f"{pdf_title} is no longer in the shared knowledge base.")).to_be_visible()
    verify_deletion(before, inventory(stack), target, survivor)
    require(admin.request.get(f"{BASE}/api/documents/{target}/summary").status == 404,
            "Deleted PDF's summary is still reachable")
    status, body, _ = s1.search(admin, title)
    original = {chunk["text"] for chunk in before.points.values() if chunk["document_id"] == survivor}
    require(status == 200 and any(row["document_id"] == survivor and row["pmid"] == PMID and row["text"] in original
                                  for row in body["results"])
            and all(row["document_id"] != target for row in body["results"]),
            "Search did not return unchanged PubMed evidence without the deleted PDF")
    print("Deletion: document and sections, exact uploaded file and target points gone; PubMed evidence unchanged")


def main():
    parser = argparse.ArgumentParser()
    for name in ("mysql-bin", "qdrant", "backend", "ollama", "model-cache"):
        parser.add_argument(f"--{name}", type=lambda value: Path(value).resolve(), required=True)
    parser.add_argument("--headed", action="store_true")
    args = parser.parse_args()
    started = monotonic()
    for path in (args.mysql_bin / "mysqld.exe", args.qdrant, args.backend, args.ollama):
        require(path.is_file(), f"Missing executable: {path.name}")
    s1.verify_ports()
    with s2.reserve_ollama_port():
        pass
    require((s1.ROOT / "frontend/dist/index.html").is_file(), "Build the frontend first")
    with httpx.Client(trust_env=False, timeout=5) as client:
        work = Path(tempfile.mkdtemp(prefix="mednexus-s4-"))
        stack = s2.Stack(args, work, client)
        with s1.cleanup_after(stack.clean):
            s2.copy_model(args.model_cache, work / "models")
            stack.start_stores()
            stack.start_ollama()
            stack.start_python()
            stack.start_rust()
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(channel="msedge", headless=not args.headed)
                with s1.cleanup_after(browser.close):
                    print(f"Edge {browser.version}; headed={args.headed}")
                    checks(stack, browser.new_page(), browser.new_page())
    print(f"PASS S4 browser sessions, roles and cross-store deletion in {monotonic() - started:.2f}s including cleanup")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        if isinstance(exc, s1.SmokeFailure):
            print(f"FAIL S4: {exc}")
        else:
            frames = [frame for frame in extract_tb(exc.__traceback__)
                      if Path(frame.filename).resolve().is_relative_to(s1.ROOT / "scripts")]
            site = f"{frames[-1].name}:{frames[-1].lineno}" if frames else "startup"
            print(f"FAIL S4: {type(exc).__name__} at {site} (raw diagnostic suppressed)")
        raise SystemExit(1) from None
