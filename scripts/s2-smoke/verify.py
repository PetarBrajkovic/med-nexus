import argparse
from contextlib import contextmanager
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sys
import tempfile
from time import monotonic
from traceback import extract_tb

import httpx
from playwright.sync_api import expect, sync_playwright

S1 = Path(__file__).resolve().parents[1] / "s1-smoke"
sys.path.insert(0, str(S1))
spec = importlib.util.spec_from_file_location("s1_smoke", S1 / "run.py")
s1 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(s1)

HOST = s1.HOST
OLLAMA = 21434
OLLAMA_URL = f"http://{HOST}:{OLLAMA}"
MODEL = "medgemma2:e4b-q4_K_M"
MANIFEST = Path("manifests/registry.ollama.ai/library/medgemma2/e4b-q4_K_M")
PMIDS = ("10808977", "21645374")
SUPPORTED = "Can tailored interventions increase mammography use among HMO women?"
WEAK = "What was the effect of hearing aids on tinnitus severity?"
CUTOFF = 0.0
require = s1.require
SmokeFailure = s1.SmokeFailure


@contextmanager
def reserve_ollama_port():
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            sock.bind(("0.0.0.0", OLLAMA))
        except OSError:
            raise SmokeFailure(f"Ollama smoke port {OLLAMA} is unavailable") from None
        yield


def copy_model(source, destination):
    started = monotonic()
    manifest = (source / MANIFEST).read_bytes()
    metadata = json.loads(manifest)
    for item in (metadata["config"], *metadata["layers"]):
        digest = item["digest"]
        require(re.fullmatch(r"sha256:[a-f0-9]{64}", digest), "Unexpected model blob digest")
        relative = Path("blobs") / digest.replace(":", "-")
        blob = source / relative
        require(blob.stat().st_size == item["size"], "Cached model blob has unexpected size")
        (destination / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(blob, destination / relative)
    (destination / MANIFEST).parent.mkdir(parents=True)
    (destination / MANIFEST).write_bytes(manifest)
    print(f"Copied selected Ollama model in {monotonic() - started:.2f}s")


class Stack(s1.Stack):
    def __init__(self, args, work, client):
        super().__init__(args, work, client)
        self.env = {k: v for k, v in self.env.items() if not k.upper().startswith("OLLAMA_")}

    def start_ollama(self):
        with reserve_ollama_port():
            pass
        self.ollama = self.start(
            "Ollama", [self.args.ollama, "serve"], OLLAMA_HOST=f"{HOST}:{OLLAMA}",
            OLLAMA_MODELS=str(self.work / "models"), OLLAMA_NO_CLOUD="1",
            HOME=str(self.work), USERPROFILE=str(self.work),
        )
        self.ready(self.ollama, "Ollama", (OLLAMA,),
                   lambda: self.client.get(f"{OLLAMA_URL}/api/version").is_success)
        version = self.client.get(f"{OLLAMA_URL}/api/version").json()["version"]
        tags = self.client.get(f"{OLLAMA_URL}/api/tags").json()["models"]
        entry = next((entry for entry in tags if entry["name"] == MODEL), None)
        require(entry is not None, "Disposable Ollama lacks the exact selected tag")
        print(f"Ollama {version}; {MODEL}; digest {entry['digest'][:12]}")

    def start_python(self):
        require(s1.owned_listeners(self.ollama, (OLLAMA,)), "Owned Ollama listener disappeared")
        self.python = self.start(
            "Python", ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                       Path(__file__).with_name("start-ai.ps1"), sys.executable],
            AI_HOST=HOST, AI_PORT=str(s1.PYTHON), LOG_LEVEL="WARNING",
            QDRANT_URL=self.qdrant_relay.url, QDRANT_COLLECTION="s2_smoke",
            S2_OLLAMA_URL=OLLAMA_URL, ANSWER_SCORE_CUTOFF=str(CUTOFF),
        )
        self.ready(self.python, "Python", (s1.PYTHON,),
                   lambda: self.client.get(f"{s1.AI_BASE}/health").json()["ollama_model_ready"])
        self.check_health(True)

    def check_health(self, available):
        self.check_dependencies()
        health = self.client.get(f"{s1.AI_BASE}/health").json()
        require(health == {"status": "ok", "qdrant": True, "ollama": available,
                           "ollama_model": MODEL, "ollama_model_ready": available},
                f"Unexpected Python health (expected Ollama available={available})")

    def clean(self):
        super().clean()
        s1.wait_for_ports_to_close((OLLAMA,))
        print("Cleanup: disposable Ollama port closed")


def originals(stack):
    with stack.database() as db, db.cursor() as cursor:
        cursor.execute("SELECT BIN_TO_UUID(id), pmid, title FROM documents WHERE status = 'indexed'")
        documents = {doc_id: (pmid, title) for doc_id, pmid, title in cursor.fetchall()}
    require(sorted(pmid for pmid, _ in documents.values()) == sorted(PMIDS), "Unexpected indexed PMIDs")
    response = stack.client.post(f"{stack.qdrant_relay.url}/collections/s2_smoke/points/scroll",
                                 json={"limit": 100, "with_payload": True, "with_vector": False})
    response.raise_for_status()
    result = response.json()["result"]
    chunks = [point["payload"] for point in result["points"]]
    points = {identity(chunk): chunk for chunk in chunks}
    require(result["next_page_offset"] is None and len(points) == len(chunks)
            and {key[0] for key in points} == documents.keys(), "Unexpected original chunk inventory")
    print(f"Originals: {len(documents)} indexed MySQL documents, {len(points)} Qdrant chunks")
    return documents, points


def identity(chunk):
    return chunk["document_id"], chunk["chunk_index"]


def answer(page, question, *, navigate=True, retry=False):
    if navigate:
        page.goto(f"{s1.BASE}/answer")
    expect(page.get_by_role("heading", name="Ask a question")).to_be_visible()
    panel = page.get_by_role("region", name="Answer and evidence")
    expect(panel.get_by_text("Clinical decision support, not diagnosis.", exact=True)).to_be_visible()
    if not retry:
        page.get_by_label("Question").fill(question)
    else:
        expect(page.get_by_label("Question")).to_have_value(question)
    started = monotonic()
    with page.expect_response(lambda r: r.url == f"{s1.BASE}/api/answer" and r.request.method == "POST",
                              timeout=200_000) as incoming:
        page.get_by_role("button", name="Get answer").click()
    response = incoming.value
    elapsed = monotonic() - started
    require(response.request.post_data_json == {"question": question}, "Browser sent more than the question")
    print(f"Browser answer HTTP {response.status}: {elapsed:.2f}s")
    return response.status, response.json()


def evidence_rows(page, region, chunks, points):
    rows = page.get_by_role("region", name=region, exact=True).get_by_role("listitem")
    expect(rows).to_have_count(len(chunks))
    by_id = {}
    for index, chunk in enumerate(chunks):
        key = identity(chunk)
        require(key in points and key not in by_id, "Unknown or duplicate evidence chunk identity")
        original = points[key]
        for field in ("text", "page", "section"):
            require(chunk[field] == original.get(field), f"Evidence {field} differs from Qdrant")
        row = rows.nth(index)
        quote = row.locator("blockquote")
        expect(quote).to_be_visible()
        require(quote.text_content() == original["text"], "Displayed quote differs verbatim from Qdrant")
        by_id[key] = row
    return by_id


def cited_answer(page, status, result, documents, points):
    require(status == 200 and result.get("abstained") is False, "Expected a supported 200 answer")
    expect(page.get_by_role("status")).to_have_text("Answer ready.")
    rows = evidence_rows(page, "Original evidence", result["chunks"], points)
    sources = {}
    for citation in result["citations"]:
        marker, key = citation["marker"], identity(citation)
        require(marker not in sources and key in rows, "Duplicate marker or missing cited chunk")
        pmid, title = documents[key[0]]
        canonical = f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"
        require((citation["pmid"], citation["title"], citation["url"]) == (pmid, title, canonical),
                "Citation metadata differs from indexed document")
        row = rows[key]
        heading = row.get_by_role("heading", name=title, exact=True)
        expect(heading).to_be_visible()
        link = row.get_by_role("link", name=f"PMID {pmid}", exact=True)
        expect(link).to_have_attribute("href", canonical)
        sources[marker] = (heading, link, pmid, title, canonical)
        print(f"Citation [{marker}]: {key[0]} chunk {key[1]} -> PMID {pmid}")

    inline = page.locator(".answer-text")
    require(inline.text_content() == result["answer"], "Displayed answer differs from Rust response")
    markers = [int(value) for value in re.findall(r"\[(\d+)\]", result["answer"])]
    require(markers, "No inline markers in supported answer")
    groups = [(inline, markers)]
    findings = result["key_findings"]
    if findings:
        items = page.get_by_role("heading", name="Key findings").locator("xpath=following-sibling::ul[1]/li")
        expect(items).to_have_count(len(findings))
        for index, finding in enumerate(findings):
            item = items.nth(index)
            expect(item).to_contain_text(finding["text"])
            require(finding["citations"], "Finding has no markers")
            groups.append((item, finding["citations"]))
    require(set(sources) == {marker for _, refs in groups for marker in refs}, "Markers and citations disagree")
    for group, refs in groups:
        links = group.get_by_role("link")
        expect(links).to_have_count(len(refs))
        for index, marker in enumerate(refs):
            heading = sources[marker][0]
            link = links.nth(index)
            expect(link).to_have_text(f"[{marker}]")
            expect(link).to_have_attribute("href", f"#{heading.get_attribute('id')}")
            link.click()
            expect(heading).to_be_focused()
    require(any(source[2] == PMIDS[0] for source in sources.values()), "Supported answer did not cite PMID 10808977")
    print(f"Verified {len(rows)} quotes and {sum(len(refs) for _, refs in groups)} browser marker targets")
    return next(source[1:] for source in sources.values() if source[2] == PMIDS[0])


def follow_source(page, source):
    link, pmid, title, canonical = source
    started = monotonic()
    with page.expect_navigation(timeout=30_000, wait_until="domcontentloaded") as incoming:
        link.click()
    response = incoming.value
    require(response is not None, "Source navigation returned no document response")
    print(f"Source navigation HTTP {response.status}: {monotonic() - started:.2f}s; canonical={page.url == canonical}")
    require(response.ok and page.url == canonical, "Source navigation did not reach canonical PubMed URL")
    try:
        expect(page.locator("strong.current-id").first).to_have_text(pmid, timeout=15_000)
        expect(page.locator("h1.heading-title").first).to_have_text(title)
    except AssertionError:
        challenge = page.evaluate("""() => /challenge|captcha/i.test(document.title + ' ' + document.body.innerText)""")
        print(f"Source after {monotonic() - started:.2f}s: challenge marker={challenge}")
        raise SmokeFailure("PubMed did not render the expected article PMID and title") from None
    print(f"Source rendered matching PMID and title in {monotonic() - started:.2f}s")


def weak_evidence(page, points):
    status, result = answer(page, WEAK)
    require(status == 200 and result["abstained"] and result["reason"] == "insufficient_evidence"
            and result["answer"] is None and not result["key_findings"] and not result["citations"],
            "Expected weak-evidence abstention, not a generated answer or an error")
    chunks = result["chunks"]
    require(chunks and max(chunk["score"] for chunk in chunks) < CUTOFF,
            "Abstention did not retain non-empty below-cutoff evidence")
    expect(page.get_by_role("status")).to_contain_text("Insufficient evidence in the knowledge base")
    expect(page.get_by_role("heading", name="Answer", exact=True)).to_have_count(0)
    evidence_rows(page, "Retrieved evidence", chunks, points)
    print(f"Weak evidence: {len(chunks)} chunks, best raw score {max(chunk['score'] for chunk in chunks):.3f}")


def unavailable(stack, page):
    stack.ollama.stop()
    s1.wait_for_ports_to_close((OLLAMA,))
    with reserve_ollama_port():
        stack.check_health(False)
        status, result = answer(page, SUPPORTED, navigate=page.url != f"{s1.BASE}/answer")
        require(status == 502 and result.get("error", {}).get("code") == "ai_failure"
                and "abstained" not in result, "Expected 502 ai_failure, not abstention")
        expect(page.get_by_role("alert")).to_contain_text("The AI service could not complete the request.")
        expect(page.get_by_role("heading", name="Answer", exact=True)).to_have_count(0)
        expect(page.locator("blockquote")).to_have_count(0)
        expect(page.get_by_label("Question")).to_have_value(SUPPORTED)
        search_page = page.context.new_page()
        with s1.cleanup_after(search_page.close):
            status, result, _ = s1.search(search_page, SUPPORTED)
            require(status == 200 and any(row["pmid"] == PMIDS[0] for row in result["results"]),
                    "Search did not retrieve the expected document during Ollama outage")
            expect(search_page.get_by_role("region", name="Retrieved evidence")
                   .get_by_role("link", name=f"PMID {PMIDS[0]}", exact=True).first).to_be_visible()
        print("Ollama down: answer error without stale evidence, search still renders expected PMID")


def checks(stack, page):
    stack.sign_in(page)
    failures = []

    def step(label, action):
        try:
            stack.check_running()
            return action()
        except SmokeFailure as exc:
            print(f"FAIL {label}: {exc}")
        except Exception as exc:
            frames = [frame for frame in extract_tb(exc.__traceback__) if frame.filename == __file__]
            line = frames[-1].lineno if frames else "unknown"
            print(f"FAIL {label}: {type(exc).__name__} at verify.py:{line} (raw diagnostic suppressed)")
        failures.append(label)

    def supported(*, retry=False):
        require(s1.owned_listeners(stack.ollama, (OLLAMA,)), "Owned Ollama listener disappeared")
        stack.check_health(True)
        status, result = answer(page, SUPPORTED, navigate=not retry, retry=retry)
        return cited_answer(page, status, result, documents, points)

    job_id, started = s1.submit(page, PMIDS, 0)
    result = s1.job(page.get_by_role("region", name="Ingest job"), stack.client, job_id, started)
    require(result["status"] == "completed" and result["total"] == result["indexed"] == len(PMIDS)
            and not result["failed"] and not result["skipped"], "Import did not index both known abstracts")
    documents, points = originals(stack)
    source = step("supported answer", supported)
    if source is not None:
        step("source link", lambda: follow_source(page, source))
    else:
        print("SKIP source link: supported answer was not verified")
    step("weak evidence", lambda: weak_evidence(page, points))
    step("Ollama outage", lambda: unavailable(stack, page))

    def restart():
        require(stack.ollama.poll() is not None, "Owned Ollama did not stop")
        stack.start_ollama()
        return True

    if step("Ollama restart", restart):
        step("answer recovery", lambda: supported(retry=page.url == f"{s1.BASE}/answer"
                                                 and page.get_by_label("Question").input_value() == SUPPORTED))
    require(not failures, "Acceptance incomplete: " + ", ".join(failures))


def main():
    parser = argparse.ArgumentParser()
    for name in ("mysql-bin", "qdrant", "backend", "ollama", "model-cache"):
        parser.add_argument(f"--{name}", type=lambda value: Path(value).resolve(), required=True)
    parser.add_argument("--headed", action="store_true")
    args = parser.parse_args()
    for path in (args.mysql_bin / "mysqld.exe", args.qdrant, args.backend, args.ollama):
        require(path.is_file(), f"Missing executable: {path.name}")
    s1.verify_ports()
    with reserve_ollama_port():
        pass
    require((s1.ROOT / "frontend/dist/index.html").is_file(), "Build the frontend first")
    print(f"Settings: {MODEL}, input 3584 / context 4096 / output 512; raw cutoff {CUTOFF}")
    with httpx.Client(trust_env=False, timeout=5) as client:
        work = Path(tempfile.mkdtemp(prefix="mednexus-s2-"))
        stack = Stack(args, work, client)
        with s1.cleanup_after(stack.clean):
            copy_model(args.model_cache, work / "models")
            stack.start_stores()
            stack.start_ollama()
            stack.start_python()
            stack.start_rust()
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(channel="msedge", headless=not args.headed)
                with s1.cleanup_after(browser.close):
                    context = browser.new_context()
                    checks(stack, context.new_page())


if __name__ == "__main__":
    try:
        main()
    except SmokeFailure as exc:
        raise SystemExit(f"FAIL: {exc}") from None
    except Exception as exc:
        raise SystemExit(f"FAIL: {type(exc).__name__} (raw diagnostic suppressed)") from None
