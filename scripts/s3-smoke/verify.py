import argparse
import importlib.util
from pathlib import Path
import re
import tempfile
from time import monotonic, sleep
from traceback import extract_tb

import httpx
from playwright.sync_api import expect, sync_playwright

from fixtures import PAGE_TEXT, PDF_NAME, QUESTION, pdf_bytes

S2 = Path(__file__).resolve().parents[1] / "s2-smoke"
spec = importlib.util.spec_from_file_location("s2_smoke", S2 / "verify.py")
s2 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(s2)
s1 = s2.s1
require = s1.require
PMID = "21645374"


def post_by_click(page, path, button):
    started = monotonic()
    with page.expect_response(lambda r: r.url == s1.BASE + path and r.request.method == "POST") as incoming:
        page.get_by_role("button", name=button, exact=True).click()
    response = incoming.value
    require(response.status == 202, f"{button} returned HTTP {response.status}, expected 202")
    print(f"{button}: HTTP 202 in {monotonic() - started:.2f}s")
    return response.json(), started


def upload(page, name, *, image_only=False):
    page.goto(f"{s1.BASE}/upload")
    expect(page.get_by_role("heading", name="PDF upload")).to_be_visible()
    page.get_by_label("PDF file").set_input_files({
        "name": name, "mimeType": "application/pdf", "buffer": pdf_bytes(image_only=image_only),
    })
    return post_by_click(page, "/api/documents/pdf", "Upload PDF")


def job_status(stack, receipt):
    response = stack.client.get(f"{s1.BASE}/api/imports/{receipt['job_id']}")
    response.raise_for_status()
    job = response.json()
    require((job["id"], job["document_id"], job["kind"]) ==
            (receipt["job_id"], receipt["document_id"], "pdf"), "PDF job identity changed")
    return job


def summary_response(stack, receipt):
    return stack.client.get(f"{s1.BASE}/api/documents/{receipt['document_id']}/summary")


def scroll(stack):
    response = stack.client.post(f"{stack.qdrant_relay.url}/collections/s2_smoke/points/scroll",
                                 json={"limit": 32, "with_payload": True, "with_vector": False})
    if response.status_code == 404:
        return []
    response.raise_for_status()
    result = response.json()["result"]
    require(result["next_page_offset"] is None, "More points than expected in the disposable collection")
    return result["points"]


def pdf_inventory(points, document_id):
    by_chunk = {}
    page_text = {}
    ids = set()
    for point in points:
        chunk = point["payload"]
        key = s2.identity(chunk)
        page = chunk["page"]
        require(key[0] == document_id, "Collection contains a different document")
        require(key not in by_chunk and page not in page_text and point["id"] not in ids,
                "Duplicate PDF point, chunk identity or page")
        by_chunk[key] = chunk
        page_text[page] = chunk["text"]
        ids.add(point["id"])
    require(page_text == PAGE_TEXT, "Indexed pages do not match the original PDF text and page numbers")
    return by_chunk


def interrupt_after_index(stack, page, receipt, started):
    while monotonic() - started < 60:
        points = scroll(stack)
        job = job_status(stack, receipt)
        require(job["status"] in ("queued", "running"), "Missed interruption window: job already terminal")
        if points and job["status"] == "running":
            pdf_inventory(points, receipt["document_id"])
            stack.rust.stop()
            break
        sleep(0.05)
    else:
        raise s1.SmokeFailure("No indexed points observed while the PDF job was running")
    print(f"Stopped owned Rust after index, before job completion: {len(points)} points at "
          f"{monotonic() - started:.2f}s")
    s1.wait_for_ports_to_close((s1.RUST,))
    stack.start_rust()
    job = job_status(stack, receipt)
    require(job["status"] == "interrupted" and job["retryable"] and job["indexed"] == 0
            and job["error"]["code"] == "job_interrupted"
            and summary_response(stack, receipt).status_code == 404,
            "Restart did not interrupt the same PDF job without a saved summary")
    retry = page.get_by_role("button", name="Retry PDF processing", exact=True)
    check = page.get_by_role("button", name="Check status", exact=True)
    retry.or_(check).wait_for(timeout=75_000)
    if check.is_visible():
        check.click()
    expect(retry).to_be_visible()
    expect(page.get_by_role("alert")).to_contain_text("PDF processing was interrupted")
    print(f"Browser showed interrupted at {monotonic() - started:.2f}s")
    return points


def persisted_summary(stack, receipt):
    document_id = receipt["document_id"]
    with stack.database() as db, db.cursor() as cursor:
        cursor.execute("SELECT source, status, page_count, summary, ingest_job_id, original_filename "
                       "FROM documents WHERE id = UUID_TO_BIN(%s)", (document_id,))
        source, status, pages, summary, job_id, name = cursor.fetchone()
        require((source, status, pages, job_id, name) == ("pdf", "indexed", 3, receipt["job_id"], PDF_NAME),
                "MySQL PDF metadata does not match the browser receipt and original file")
        cursor.execute("SELECT title, summary FROM section_summaries "
                       "WHERE document_id = UUID_TO_BIN(%s) ORDER BY section_index", (document_id,))
        sections = [{"title": title, "summary": text} for title, text in cursor.fetchall()]
    require(summary and summary.strip() and [section["title"] for section in sections] == ["Page 1", "Page 3"]
            and all(section["summary"].strip() for section in sections), "Missing document or nonblank page summary")
    return {"document_id": document_id, "document_summary": summary, "section_summaries": sections}


def complete_retry(stack, page, receipt, before):
    path = f"/api/imports/{receipt['job_id']}/retry"
    url = f"{s1.BASE}/api/documents/{receipt['document_id']}/summary"
    with page.expect_response(lambda r: r.url == url and r.request.method == "GET", timeout=180_000) as incoming:
        accepted, started = post_by_click(page, path, "Retry PDF processing")
        require(accepted == receipt, "Retry issued a new job or document")
    response = incoming.value
    require(response.status == 200, "Could not read summary after retry")
    job = job_status(stack, receipt)
    require((job["status"], job["document_status"], job["indexed"], job["failed"], job["error"])
            == ("completed", "indexed", 1, 0, None), "Retried PDF job did not complete successfully")
    summary = persisted_summary(stack, receipt)
    require(response.json() == summary, "Browser summary response differs from MySQL")
    region = page.get_by_role("region", name="Generated summaries")
    expect(region).to_be_visible()
    expect(region).to_contain_text("not the original source text or evidence")
    blocks = region.locator(".summary-text")
    displayed = [summary["document_summary"], *(item["summary"] for item in summary["section_summaries"])]
    expect(blocks).to_have_count(len(displayed))
    require(blocks.all_text_contents() == displayed, "Rendered summary differs from MySQL")
    for section in summary["section_summaries"]:
        expect(region.get_by_role("heading", name=section["title"], exact=True)).to_be_visible()
    after = scroll(stack)
    points = pdf_inventory(after, receipt["document_id"])
    require(points == pdf_inventory(before, receipt["document_id"]), "Retry changed original chunk identities or payloads")
    print(f"Retry completed in {monotonic() - started:.2f}s; Qdrant {len(before)} -> {len(after)} points; "
          "rendered document and two page summaries match MySQL")

    stack.rust.stop()
    s1.wait_for_ports_to_close((s1.RUST,))
    stack.start_rust()
    restarted = summary_response(stack, receipt)
    require(restarted.status_code == 200 and restarted.json() == summary == persisted_summary(stack, receipt),
            "Summaries changed or disappeared after restarting Rust again")
    require(pdf_inventory(scroll(stack), receipt["document_id"]) == points,
            "Point inventory changed after restarting Rust again")
    print("Completed-job restart: identical summaries in Rust readback and MySQL; originals unchanged")
    return points


def verify_search(page, document_id):
    status, body, _ = s1.search(page, QUESTION)
    require(status == 200 and any(
        (row["document_id"], row["title"], row["page"], row["text"]) == (document_id, PDF_NAME, 3, PAGE_TEXT[3])
        for row in body["results"]
    ), "Search did not return the original third-page quote")
    row = page.get_by_role("region", name="Retrieved evidence").get_by_role("listitem").filter(
        has=page.get_by_text("Page 3", exact=True))
    expect(row.get_by_role("heading", name=PDF_NAME, exact=True)).to_be_visible()
    expect(row.locator("blockquote")).to_be_visible()
    require(row.locator("blockquote").text_content() == PAGE_TEXT[3], "Search quote differs from the original third page")
    print("Search: exact original Page 3 quote rendered beside the PDF title")


def page_three_markers(result, points):
    refs = {int(value) for value in re.findall(r"\[(\d+)\]", result["answer"])}
    markers = [(citation["marker"], s2.identity(citation)) for citation in result["citations"]
               if citation["marker"] in refs and points.get(s2.identity(citation), {}).get("page") == 3
               and citation["title"] == PDF_NAME]
    require(markers, "No inline citation resolves to the original PDF page 3 chunk")
    return markers


def verify_citation(page, points):
    status, result = s2.answer(page, QUESTION)
    require(status == 200 and result["abstained"] is False, "Expected a supported PDF answer")
    rows = s2.evidence_rows(page, "Original evidence", result["chunks"], points)
    for marker, key in page_three_markers(result, points):
        require(key in rows, "Third-page citation has no matching evidence card")
        row = rows[key]
        expect(row.get_by_text("Page: 3", exact=True)).to_be_visible()
        heading = row.get_by_role("heading", name=PDF_NAME, exact=True)
        expect(heading).to_be_visible()
        links = page.locator(".answer-text").get_by_role("link", name=f"View evidence {marker}", exact=True)
        for link in links.all():
            expect(link).to_have_attribute("href", f"#{heading.get_attribute('id')}")
            link.click()
            expect(heading).to_be_focused()
        require(links.count() > 0, "Third-page marker not rendered as an inline evidence link")
        print(f"Inline citation [{marker}] focused PDF chunk {key[1]}, Page 3, verbatim original text")


def reject_image(stack, page, expected):
    receipt, started = upload(page, "image-only.pdf", image_only=True)
    expect(page.get_by_role("alert")).to_contain_text("OCR is not supported.", timeout=60_000)
    expect(page.get_by_role("button", name="Retry PDF processing")).to_have_count(0)
    expect(page.get_by_role("region", name="Generated summaries")).to_have_count(0)
    job = job_status(stack, receipt)
    require((job["status"], job["document_status"], job["indexed"], job["failed"], job["retryable"],
             job["error"]["code"]) == ("completed", "failed", 0, 1, False, "pdf_unreadable"),
            "Image-only PDF did not fail as unreadable and non-retryable")
    require(summary_response(stack, receipt).status_code == 404
            and scroll(stack) == expected, "Image-only upload changed Qdrant or saved a summary")
    print(f"Image-only: non-retryable pdf_unreadable in {monotonic() - started:.2f}s; no points or summaries")


def verify_pubmed(stack, page, pdf_points):
    stack.ollama.stop()
    s1.wait_for_ports_to_close((s2.OLLAMA,))
    with s1.cleanup_after(stack.start_ollama), s2.reserve_ollama_port():
        stack.check_health(False)
        job_id, started = s1.submit(page, [PMID], 0)
        section = page.get_by_role("region", name="Ingest job")
        result = s1.job(section, stack.client, job_id, started)
        require((result["status"], result["indexed"], result["failed"], result["skipped"]) == ("completed", 1, 0, 0),
                "PubMed did not index while Ollama was stopped")
        with stack.database() as db, db.cursor() as cursor:
            cursor.execute("SELECT BIN_TO_UUID(d.id), d.status, d.summary, "
                           "(SELECT COUNT(*) FROM section_summaries s WHERE s.document_id = d.id) "
                           "FROM documents d WHERE d.source = 'pubmed' AND d.pmid = %s", (PMID,))
            rows = cursor.fetchall()
        require(len(rows) == 1 and rows[0][1:] == ("indexed", None, 0), "PubMed stored summaries or failed indexing")
        document_id = rows[0][0]
        points = scroll(stack)
        pubmed = [point for point in points if point["payload"]["document_id"] == document_id]
        require(pubmed and [point for point in points if point not in pubmed] == pdf_points,
                "Expected new PubMed points and unchanged PDF originals")
        require(summary_response(stack, {"document_id": document_id}).status_code == 404,
                "PubMed unexpectedly exposed a summary")
        print(f"PubMed {PMID}: indexed {len(pubmed)} chunks with Ollama stopped; no document or section summaries")
    stack.check_health(True)
    print("Disposable Ollama restored and ready")


def checks(stack, page):
    stack.sign_in(page)
    receipt, started = upload(page, PDF_NAME)
    before = interrupt_after_index(stack, page, receipt, started)
    points = complete_retry(stack, page, receipt, before)
    failures = []
    for label, action in (
        ("search provenance", lambda: verify_search(page, receipt["document_id"])),
        ("answer citation", lambda: verify_citation(page, points)),
        ("image-only rejection", lambda: reject_image(stack, page, scroll(stack))),
        ("PubMed without Ollama", lambda: verify_pubmed(stack, page, scroll(stack))),
    ):
        try:
            stack.check_running()
            action()
        except Exception as exc:
            report_failure(label, exc)
            failures.append(label)
    require(not failures, "Acceptance incomplete: " + ", ".join(failures))


def report_failure(label, exc):
    if isinstance(exc, s1.SmokeFailure):
        print(f"FAIL {label}: {exc}")
    else:
        frames = [frame for frame in extract_tb(exc.__traceback__) if frame.filename == __file__]
        site = f"{frames[-1].name}:{frames[-1].lineno}" if frames else "startup"
        print(f"FAIL {label}: {type(exc).__name__} at {site} (raw diagnostic suppressed)")


def main():
    parser = argparse.ArgumentParser()
    for name in ("mysql-bin", "qdrant", "backend", "ollama", "model-cache"):
        parser.add_argument(f"--{name}", type=lambda value: Path(value).resolve(), required=True)
    parser.add_argument("--headed", action="store_true")
    args = parser.parse_args()
    for path in (args.mysql_bin / "mysqld.exe", args.qdrant, args.backend, args.ollama):
        require(path.is_file(), f"Missing executable: {path.name}")
    s1.verify_ports()
    with s2.reserve_ollama_port():
        pass
    require((s1.ROOT / "frontend/dist/index.html").is_file(), "Build the frontend first")
    with httpx.Client(trust_env=False, timeout=5) as client:
        work = Path(tempfile.mkdtemp(prefix="mednexus-s3-"))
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
                    checks(stack, browser.new_page())
    print("PASS S3 PDF ingest, provenance, recovery and PubMed control")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        report_failure("S3", exc)
        raise SystemExit(1) from None
