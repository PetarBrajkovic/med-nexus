import argparse
import importlib.util
import json
from pathlib import Path
import secrets
import sys
import tempfile
from time import monotonic
from traceback import extract_tb

import httpx
from playwright.sync_api import expect, sync_playwright
from pymysql.cursors import DictCursor

S4 = Path(__file__).resolve().parents[1] / "s4-smoke" / "verify.py"
spec = importlib.util.spec_from_file_location("s4_smoke", S4)
s4 = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = s4
spec.loader.exec_module(s4)
s1, s2, s3, require = s4.s1, s4.s2, s4.s3, s4.require
BASE, ORIGIN = s4.BASE, s4.ORIGIN
PMID = s2.PMIDS[0]
HISTORY, AUDIT = "/api/history", "/api/audit"


def request(page, method, path, status=200, code=None):
    response = page.request.fetch(BASE + path, method=method, headers=ORIGIN, timeout=10_000)
    if code:
        s4.denial(f"{method} {path}", response.status, response.json(), status, code)
    else:
        require(response.status == status, f"{method} {path}: HTTP {response.status}, expected {status}")
    return response.json() if status == 200 else None


def import_abstract(admin):
    job_id, started = s1.submit(admin, [PMID], 0)
    region = admin.get_by_role("region", name="Ingest job")
    completed = region.get_by_role("heading", name=f"Job {job_id}: completed")
    interrupted = region.get_by_role("heading", name=f"Job {job_id}: interrupted")
    expect(completed.or_(interrupted)).to_be_visible(timeout=150_000)
    job = request(admin, "GET", f"/api/imports/{job_id}")
    require((job["kind"], job["status"], job["total"], job["indexed"], job["failed"], job["skipped"])
            == ("pubmed", "completed", 1, 1, 0, 0), "The expected PubMed abstract was not indexed")
    print(f"PubMed: PMID {PMID} indexed in {monotonic() - started:.2f}s")
    return job_id


def pdf_answer_panel(page, answer, originals):
    require(answer.get("abstained") is False, "Expected a supported PDF answer")
    expect(page.get_by_role("region", name="Answer and evidence").get_by_role("status")).to_have_text("Answer ready.")
    text = page.locator(".answer-text")
    expect(text).to_be_visible()
    require(text.text_content() == answer["answer"], "Rendered PDF answer differs from the response")
    rows = s2.evidence_rows(page, "Original evidence", answer["chunks"], originals)
    for marker, key in s3.page_three_markers(answer, originals):
        row = rows[key]
        expect(row.get_by_text("Page: 3", exact=True)).to_be_visible()
        heading = row.get_by_role("heading", name=s3.PDF_NAME, exact=True)
        links = text.get_by_role("link", name=f"View evidence {marker}", exact=True)
        require(links.count() > 0, "Page 3 marker is not an inline link")
        for link in links.all():
            expect(link).to_have_attribute("href", f"#{heading.get_attribute('id')}")
            link.click()
            expect(heading).to_be_focused()


def verify_snapshot(detail, item, response):
    require(detail == (item | {"response": response}), "Saved answer differs from the live response or list metadata")


def own_history(page, question, response):
    listing = request(page, "GET", HISTORY)
    require(not listing["has_more"] and len(listing["items"]) == 1, "Expected exactly one owner entry in history")
    (item,) = listing["items"]
    require(item["question"] == question and item["kind"] == "answer" and item["abstained"] is False
            and "response" not in item, "History list does not contain only the owner's answer metadata")
    verify_snapshot(request(page, "GET", f"{HISTORY}/{item['id']}"), item, response)
    page.get_by_role("link", name="Search history", exact=True).click()
    expect(page.get_by_role("heading", name="Search history")).to_be_visible()
    links = page.get_by_role("main").get_by_role("link")
    expect(links).to_have_count(1)
    expect(links).to_have_text(question)
    expect(links).to_have_attribute("href", f"/history/{item['id']}")
    return item


def deny_foreign_history(page, item):
    path = f"{HISTORY}/{item['id']}"
    for method in ("GET", "DELETE"):
        request(page, method, path, 404, "not_found")
    page.goto(BASE + f"/history/{item['id']}")
    expect(page.get_by_role("alert")).to_have_text("This history entry is not available. It may have been deleted.")
    expect(page.get_by_text(item["question"], exact=True)).to_have_count(0)
    expect(page.locator("blockquote")).to_have_count(0)
    expect(page.get_by_role("button", name="Delete history entry")).to_have_count(0)


def stored_audit(stack):
    with stack.database() as db, db.cursor(DictCursor) as cursor:
        cursor.execute("SET SESSION time_zone = %s", ("+00:00",))
        cursor.execute("SELECT id, actor_user_id, action, target_type, target_id, details, created_at "
                       "FROM audit_log ORDER BY created_at DESC, id DESC")
        return [row | {"details": json.loads(row["details"])} for row in cursor.fetchall()]


def verify_audit_events(rows, events):
    recorded = {(row["action"], row["actor_user_id"], row["target_type"], row["target_id"]): row["details"]
                for row in rows}
    require(len(recorded) == len(rows) and recorded == events,
            "Stored audit events differ from the smoke actions, actors, targets or allowed details")


def verify_retention(before, after):
    current = {row["id"]: row for row in after}
    require(all(current.get(row["id"]) == row for row in before),
            "History deletion removed or changed earlier audit events")


def verify_audit_response(body, rows, events):
    verify_audit_events(rows, events)
    expected = [{"id": str(row["id"]), "action": row["action"],
                 "actor_user_id": str(row["actor_user_id"]) if row["actor_user_id"] is not None else None,
                 "target_type": row["target_type"], "target_id": row["target_id"],
                 "created_at": row["created_at"].isoformat() + "Z"} for row in rows]
    require(body == {"items": expected, "has_more": False},
            "Admin audit response is incomplete, out of order or exposes unexpected fields")


def deny_audit(page, status, code, message):
    response = page.request.get(BASE + AUDIT, headers=ORIGIN, timeout=10_000)
    require(response.status == status and response.json() == {"error": {"code": code, "message": message}},
            f"Audit denial: expected HTTP {status} with only the {code} error envelope")


def audit_browser(admin, reader, guest, rows, events):
    deny_audit(guest, 401, "unauthorized", "Sign in required.")
    deny_audit(reader, 403, "forbidden", "Admin role required.")
    guest.goto(BASE + "/audit")
    expect(guest.get_by_role("heading", name="Log in", exact=True)).to_be_visible()
    reader.goto(BASE + "/audit")
    expect(reader.get_by_role("heading", name="Access denied")).to_be_visible()
    for page in (guest, reader):
        expect(page.get_by_role("list", name="Audit events")).to_have_count(0)

    with admin.expect_response(lambda r: r.url.startswith(BASE + AUDIT + "?") and r.request.method == "GET") as incoming:
        admin.get_by_role("link", name="Audit log", exact=True).click()
    response = incoming.value
    require(response.status == 200, "Admin browser could not read the audit log")
    body = response.json()
    verify_audit_response(body, rows, events)
    items = admin.get_by_role("list", name="Audit events").get_by_role("listitem")
    expect(items).to_have_count(len(rows))
    for i, item in enumerate(body["items"]):
        expected = [item["action"], item["created_at"], f"Actor ID: {item['actor_user_id'] or '—'}",
                    f"Target type: {item['target_type'] or '—'}", f"Target ID: {item['target_id'] or '—'}"]
        fields = items.nth(i).locator(":scope > *").all_text_contents()
        require(fields == expected, "Audit page omitted safe fields or rendered unexpected content")


def checks(stack, reader, admin, guest):
    started = monotonic()
    credentials = {"email": "smoke-reader@example.org", "password": secrets.token_hex(24)}
    s4.sign_in(stack, reader, admin, credentials)
    print(f"Identity: reader and admin in isolated sessions, failed login had no cookie ({monotonic() - started:.2f}s)")
    import_job = import_abstract(admin)
    receipt, started = s3.upload(reader, s3.PDF_NAME)
    expect(reader.get_by_role("region", name="Generated summaries")).to_be_visible(timeout=180_000)
    pdf = receipt["document_id"]
    require(request(reader, "GET", f"/api/documents/{pdf}/summary") == s3.persisted_summary(stack, receipt),
            "Stored PDF summary differs from the browser API")
    before = s4.inventory(stack)
    (pubmed,) = [uid for uid, row in before.documents.items() if row["pmid"] == PMID and row["status"] == "indexed"]
    (reader_id,) = [row["id"] for row in before.users if row["email"] == credentials["email"]]
    (admin_id,) = [row["id"] for row in before.users if row["email"] == stack.admin["email"]]
    require(before.documents[pdf]["uploaded_by"] == reader_id and before.uploads.get(f"{pdf}.pdf") == s3.pdf_bytes(),
            "The PDF was not saved from the reader's actual upload")
    s3.pdf_inventory([{"id": uid, "payload": row} for uid, row in before.points.items()
                      if row["document_id"] == pdf], pdf)
    originals = {s2.identity(row): row for row in before.points.values()}
    documents = {uid: (row["pmid"], row["title"]) for uid, row in before.documents.items()}
    print(f"PDF: indexed, summary persisted and page text verified in {monotonic() - started:.2f}s")

    stack.check_health(True)
    status, article_answer = s2.answer(admin, s2.SUPPORTED)
    s2.cited_answer(admin, status, article_answer, documents, originals)
    status, pdf_answer = s2.answer(reader, s3.QUESTION)
    require(status == 200, f"PDF answer HTTP {status}, expected 200")
    pdf_answer_panel(reader, pdf_answer, originals)
    print("PDF answer: inline marker focused the exact original Page 3 quote")

    started = monotonic()
    admin_item = own_history(admin, s2.SUPPORTED, article_answer)
    reader_item = own_history(reader, s3.QUESTION, pdf_answer)
    audit = stored_audit(stack)
    deny_foreign_history(admin, reader_item)
    deny_foreign_history(reader, admin_item)
    require(stored_audit(stack) == audit, "Cross-owner DELETE changed the audit log")
    for page, item, answer in ((admin, admin_item, article_answer), (reader, reader_item, pdf_answer)):
        verify_snapshot(request(page, "GET", f"{HISTORY}/{item['id']}"), item, answer)
    print(f"Isolation: both lists private, both foreign GET and DELETE return 404, snapshots unchanged "
          f"({monotonic() - started:.2f}s)")

    started = monotonic()
    admin.goto(BASE + "/admin")
    title = f"{s3.PDF_NAME} ({pdf})"
    document = admin.get_by_role("listitem").filter(has=admin.get_by_role("heading", name=title, exact=True))
    s4.confirm(admin, document.get_by_role("button", name="Delete document"), "DELETE",
               f"/api/admin/documents/{pdf}", f"Delete {title} from the shared knowledge base?")
    s4.verify_deletion(before, s4.inventory(stack), pdf, pubmed)
    reader.get_by_role("link", name="Back to search history").click()
    reader.get_by_role("link", name=s3.QUESTION, exact=True).click()
    expect(reader.get_by_role("heading", name="Saved history entry")).to_be_visible()
    reader_path = f"{HISTORY}/{reader_item['id']}"
    verify_snapshot(request(reader, "GET", reader_path), reader_item, pdf_answer)
    pdf_answer_panel(reader, pdf_answer, originals)
    print(f"Source deletion: reopened the exact saved response and original PDF quote after MySQL, file and "
          f"Qdrant removal ({monotonic() - started:.2f}s)")

    started = monotonic()
    before_history_delete = stored_audit(stack)
    events = {
        ("registered", reader_id, None, None): {},
        ("login_failed", None, None, None): {"email": credentials["email"]},
        ("logged_in", reader_id, None, None): {},
        ("logged_in", admin_id, None, None): {},
        ("pubmed_imported", admin_id, "ingest_job", str(import_job)): {},
        ("pdf_uploaded", reader_id, "document", pdf): {},
        ("document_deleted", admin_id, "document", pdf): {},
    }
    for actor, result in ((reader_id, pdf_answer), (admin_id, article_answer)):
        cited = sorted({citation["document_id"] for citation in result["citations"]})
        events[("question_asked", actor, None, None)] = {"document_ids": cited}
    verify_audit_events(before_history_delete, events)
    s4.confirm(reader, reader.get_by_role("button", name="Delete history entry"), "DELETE", reader_path,
               "Permanently delete this saved history entry?")
    expect(reader.get_by_role("status").filter(has_text="History entry deleted.")).to_be_visible()
    admin_path = f"{HISTORY}/{admin_item['id']}"
    verify_snapshot(request(admin, "GET", admin_path), admin_item, article_answer)
    request(admin, "DELETE", admin_path, 204)
    for page, path in ((reader, reader_path), (admin, admin_path)):
        request(page, "GET", path, 404, "not_found")
        require(request(page, "GET", HISTORY) == {"items": [], "has_more": False}, "Deleted entry is still listed")
    after = stored_audit(stack)
    verify_retention(before_history_delete, after)
    for actor, item in ((reader_id, reader_item), (admin_id, admin_item)):
        events[("history_deleted", actor, "search_history", item["id"])] = {}
    audit_browser(admin, reader, guest, after, events)
    print(f"Audit: both deletes 204; failed login and both questions retained with allowed DB details only; "
          f"anonymous 401, reader 403, admin UI/API expose only safe fields ({monotonic() - started:.2f}s)")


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
        work = Path(tempfile.mkdtemp(prefix="mednexus-s5-"))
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
                    checks(stack, browser.new_page(), browser.new_page(), browser.new_page())
    print(f"PASS S5 browser history and audit in {monotonic() - started:.2f}s including cleanup")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        if isinstance(exc, s1.SmokeFailure):
            print(f"FAIL S5: {exc}")
        else:
            frames = [frame for frame in extract_tb(exc.__traceback__)
                      if Path(frame.filename).resolve().is_relative_to(s1.ROOT / "scripts")]
            site = f"{frames[-1].name}:{frames[-1].lineno}" if frames else "startup"
            print(f"FAIL S5: {type(exc).__name__} at {site} (raw diagnostic suppressed)")
        raise SystemExit(1) from None
