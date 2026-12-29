import argparse
from contextlib import contextmanager
import hashlib
import json
import os
import re
from pathlib import Path
import secrets
import shutil
import socket
import sys
import tempfile
from time import monotonic, sleep

import httpx
from playwright.sync_api import TimeoutError as BrowserTimeout, expect, sync_playwright
import pymysql

from qdrant_relay import QdrantRelay
from windows_job import OwnedProcess, listeners


ROOT = Path(__file__).resolve().parents[2]
AI = ROOT / "ai-service"
HOST = "127.0.0.1"
MYSQL, QDRANT, GRPC, PYTHON, RUST = 13306, 16633, 16634, 18106, 13106
PORTS = (MYSQL, QDRANT, GRPC, PYTHON, RUST)
PQA_L_SHA256 = "8b3276be8942ebbd77f3ddcda12c1749bf0e490045a736fd8438ee40cf37a41d"
BASE = f"http://{HOST}:{RUST}"
AI_BASE = f"http://{HOST}:{PYTHON}"
JOB_FIELDS = ("id", "status", "total", "indexed", "failed", "skipped")


class SmokeFailure(Exception):
    pass


def require(condition, message):
    if not condition:
        raise SmokeFailure(message)


def verify_ports():
    require(not listeners(PORTS), "A smoke port already has a TCP listener")
    for port in PORTS:
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            try:
                sock.bind(("0.0.0.0", port))
            except OSError:
                raise SmokeFailure(f"Port {port} is not available") from None
    print("Preflight: all five native ports available")


def owned_listeners(proc, ports):
    found = set()
    for conn in listeners(ports):
        port = conn.laddr.port
        require(conn.laddr.ip == HOST and proc.owns(conn.pid),
                f"Unexpected listener on smoke port {port}; refusing to use it")
        found.add(port)
    return found == set(ports)


def wait_for_ports_to_close(ports):
    deadline = monotonic() + 6
    while listeners(ports):
        require(monotonic() < deadline, "A smoke port still has a listener; no unowned process was stopped")
        sleep(0.1)


@contextmanager
def cleanup_after(action):
    try:
        yield
    finally:
        original = sys.exception()
        try:
            action()
        except Exception as exc:
            if original is None:
                raise
            detail = str(exc) if isinstance(exc, SmokeFailure) else type(exc).__name__
            print(f"FAIL cleanup (original failure preserved): {detail}")


def load_dataset(path):
    dataset = path.read_bytes()
    digest = hashlib.sha256(dataset).hexdigest()
    require(digest == PQA_L_SHA256, "PQA-L SHA-256 does not match the pinned dataset")
    data = json.loads(dataset)
    require(len(data) == 1000 and list(data)[0] == "21645374", "Expected official PubMedQA PQA-L")
    print(f"PQA-L SHA-256: {digest}")
    return data


class Stack:
    def __init__(self, args, work, client):
        self.args, self.work, self.client = args, work, client
        self.processes = []
        self.qdrant_relay = None
        self.env = {
            k: v for k, v in os.environ.items()
            if not k.upper().startswith(("NCBI_", "QDRANT_", "MYSQL_"))
        }
        self.password = secrets.token_hex(24)
        self.admin = {"email": "smoke-admin@example.org", "password": secrets.token_hex(24)}
        self.datadir = work / "mysql"
        self.mysql = [
            args.mysql_bin / "mysqld.exe", "--no-defaults", f"--datadir={self.datadir}",
            f"--port={MYSQL}", f"--bind-address={HOST}", "--mysqlx=OFF",
            "--local-infile=OFF", "--secure-file-priv=NULL", "--skip-log-bin",
            "--general-log=OFF", "--slow-query-log=OFF",
        ]

    def start(self, label, argv, cwd=None, **settings):
        proc = OwnedProcess()
        self.processes.append((label, proc))
        proc.start(argv, cwd or self.work, self.env | settings)
        return proc

    def clean(self):
        if self.qdrant_relay is not None:
            self.qdrant_relay.stop()
        failed = []
        for label, proc in reversed(self.processes):
            try:
                proc.close()
            except Exception as exc:
                failed.append(f"{label} ({type(exc).__name__})")
        require(not failed, f"Could not confirm termination of {', '.join(failed)}; retained {self.work}")
        if self.qdrant_relay is not None:
            self.qdrant_relay.server_close()
        print("Cleanup: owned process jobs drained")
        for attempt in range(20):
            try:
                shutil.rmtree(self.work)
                break
            except OSError:
                if attempt == 19:
                    raise SmokeFailure(f"Could not remove owned temporary directory {self.work}") from None
                sleep(0.5)
        print("Cleanup: temporary stores removed")
        wait_for_ports_to_close(PORTS)
        print("Cleanup: no smoke ports listening")

    def ready(self, proc, label, ports, check, timeout=30):
        started = monotonic()
        while monotonic() - started < timeout:
            code = proc.poll()
            require(code is None, f"{label} exited {code} before readiness")
            try:
                if owned_listeners(proc, ports) and check():
                    print(f"{label} ready in {monotonic() - started:.2f}s")
                    return
            except (OSError, httpx.HTTPError, pymysql.Error):
                pass
            sleep(0.15)
        raise SmokeFailure(f"{label} readiness timed out")

    @contextmanager
    def database(self, root=False):
        with pymysql.connect(
            host=HOST, port=MYSQL, user="root" if root else "s1_smoke",
            password="" if root else self.password, database=None if root else "smoke",
            autocommit=True, connect_timeout=1, read_timeout=2, write_timeout=2,
        ) as db:
            with db.cursor() as cursor:
                cursor.execute("SELECT @@datadir")
                (directory,) = cursor.fetchone()
                require(Path(directory).resolve() == self.datadir.resolve(),
                        "MySQL @@datadir is not the disposable directory; refusing to use it")
            yield db

    def start_stores(self):
        started = monotonic()
        init = self.start("MySQL initialization", self.mysql + ["--initialize-insecure"])
        code = init.wait(120)
        require(code == 0, f"Initialize isolated MySQL exited {code}")
        print(f"MySQL initialization: {monotonic() - started:.2f}s")
        self.mysql_server = self.start("MySQL", self.mysql + ["--console"])

        def root_ready():
            with self.database(root=True):
                return True

        self.ready(self.mysql_server, "MySQL", (MYSQL,), root_ready)
        require(owned_listeners(self.mysql_server, (MYSQL,)), "Owned MySQL listener disappeared")
        self.bootstrap_mysql()
        self.qdrant = self.start(
            "Qdrant", [self.args.qdrant], QDRANT__SERVICE__HOST=HOST,
            QDRANT__SERVICE__HTTP_PORT=str(QDRANT), QDRANT__SERVICE__GRPC_PORT=str(GRPC),
            QDRANT__TELEMETRY_DISABLED="true",
        )
        self.qdrant_relay = QdrantRelay((HOST, QDRANT), self.qdrant)
        self.ready(self.qdrant, "Qdrant", (QDRANT, GRPC),
                   lambda: self.client.get(f"{self.qdrant_relay.url}/healthz").is_success)

    def bootstrap_mysql(self):
        with self.database(root=True) as db, db.cursor() as cursor:
            cursor.execute("ALTER USER 'root'@'localhost' IDENTIFIED BY %s", (secrets.token_hex(24),))
            cursor.execute("CREATE DATABASE smoke")
            cursor.execute("CREATE USER 's1_smoke'@'localhost' IDENTIFIED BY %s", (self.password,))
            cursor.execute("GRANT ALL PRIVILEGES ON smoke.* TO 's1_smoke'@'localhost'")

    def start_python(self):
        require(owned_listeners(self.qdrant, (QDRANT, GRPC)), "Owned Qdrant listeners disappeared")
        self.python = self.start(
            "Python", ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
             ROOT / "scripts/s1-smoke/start-ai.ps1", AI / ".venv/Scripts/python.exe"],
            cwd=AI, AI_HOST=HOST, AI_PORT=str(PYTHON), LOG_LEVEL="WARNING",
            QDRANT_URL=self.qdrant_relay.url, QDRANT_COLLECTION="s1_smoke",
        )
        self.ready(self.python, "Python", (PYTHON,),
                   lambda: self.client.get(f"{AI_BASE}/health").json()["qdrant"])
        return self.python

    def check_dependencies(self):
        for proc, label, ports in ((self.mysql_server, "MySQL", (MYSQL,)),
                                   (self.qdrant, "Qdrant", (QDRANT, GRPC)),
                                   (self.python, "Python", (PYTHON,))):
            require(owned_listeners(proc, ports), f"Owned {label} listeners disappeared")

    def check_running(self):
        self.check_dependencies()
        require(owned_listeners(self.rust, (RUST,)), "Owned Rust listener disappeared")

    def start_rust(self):
        self.check_dependencies()
        self.rust = self.start(
            "Rust", [self.args.backend], DATABASE_URL=f"mysql://s1_smoke:{self.password}@{HOST}:{MYSQL}/smoke",
            BIND_ADDR=f"{HOST}:{RUST}", STATIC_DIR=str(ROOT / "frontend/dist"), PYTHON_URL=AI_BASE,
            TRUSTED_ORIGINS=BASE,
            ADMIN_SEED_EMAIL=self.admin["email"], ADMIN_SEED_PASSWORD=self.admin["password"],
        )
        self.ready(self.rust, "Rust", (RUST,), lambda: self.client.get(f"{BASE}/api/health").json()["db"])
        require(self.client.get(f"{BASE}/api/health").json()["ai"], "Rust cannot reach Python")
        return self.rust

    def sign_in(self, page):
        login = f"{BASE}/api/login"
        origin = {"Origin": BASE}
        browser = page.request.post(login, data=self.admin, headers=origin)
        require(browser.status == 200 and browser.json()["role"] == "admin",
                "Browser smoke admin login failed")
        client = self.client.post(login, json=self.admin, headers=origin)
        require(client.status_code == 200 and client.json()["role"] == "admin",
                "HTTP smoke admin login failed")


def submit(page, pmids, similar):
    page.goto(f"{BASE}/import")
    expect(page.get_by_role("heading", name="PubMed import")).to_be_visible()
    page.get_by_label("Import by").select_option("pmids")
    page.locator("textarea[name=pmids]").fill(" ".join(pmids))
    page.get_by_label("Similar articles per PMID").fill(str(similar))
    started = monotonic()
    with page.expect_response(lambda r: r.url == f"{BASE}/api/imports/pubmed" and r.request.method == "POST") as incoming:
        page.get_by_role("button", name="Start import").click()
    response = incoming.value
    require(response.status == 202, f"Import POST returned HTTP {response.status}")
    job_id = response.json()["job_id"]
    print(f"Import POST: 202; job {job_id}; seeds {len(pmids)}; similar {similar}")
    return job_id, started


def job(section, client, job_id, started, pattern="completed|interrupted"):
    section.get_by_role("heading", name=re.compile(f"^Job {job_id}: ({pattern})")).wait_for(timeout=150_000)
    response = client.get(f"{BASE}/api/imports/{job_id}")
    response.raise_for_status()
    result = response.json()
    print(f"Browser job after {monotonic() - started:.2f}s: " +
          ", ".join(f"{key}={result[key]}" for key in JOB_FIELDS))
    for key in ("total", "indexed", "failed", "skipped"):
        field = section.locator("dt").get_by_text(key.capitalize(), exact=True)
        expect(field.locator("xpath=following-sibling::dd")).to_have_text(str(result[key]))
    return result


def search(page, question):
    page.goto(f"{BASE}/search")
    page.reload()
    expect(page.get_by_role("heading", name="Evidence search")).to_be_visible()
    page.get_by_label("Question").fill(question)
    started = monotonic()
    with page.expect_response(f"{BASE}/api/search", timeout=70_000) as incoming:
        page.get_by_role("button", name="Search", exact=True).click()
    response = incoming.value
    payload = response.json()
    print(f"Browser search HTTP {response.status}: {monotonic() - started:.2f}s")
    return response.status, payload, started


def gold_search(page, question, gold):
    status, payload, started = search(page, question)
    require(status == 200, "Cold search did not return 200")
    ranks = [i for i, result in enumerate(payload["results"], 1) if result["pmid"] == gold]
    require(ranks, "Gold PMID absent from top eight chunks")
    link = page.get_by_role("link", name=f"PMID {gold}", exact=True).first
    expect(link).to_be_visible()
    print(f"Gold PMID {gold}: rank {ranks[0]}/{len(payload['results'])}; visible at {monotonic() - started:.2f}s")
    expect(link).to_have_attribute("href", f"https://pubmed.ncbi.nlm.nih.gov/{gold}/")
    with page.expect_navigation(timeout=30_000, wait_until="domcontentloaded") as navigation:
        link.click()
    response = navigation.value
    require(response is not None, "PubMed navigation returned no document response")
    print(f"Gold link navigation: HTTP {response.status}; canonical={page.url == f'https://pubmed.ncbi.nlm.nih.gov/{gold}/'}")
    require(response.ok, f"PubMed navigation returned HTTP {response.status}")
    require(page.url == f"https://pubmed.ncbi.nlm.nih.gov/{gold}/", "PubMed redirected away from the gold article")
    article_id = page.locator("strong.current-id").first
    if not article_id.is_visible():
        signals = page.evaluate("""() => ({
            challenge: /challenge|captcha/i.test(document.title + ' ' + document.body.innerText),
            articleId: !!document.querySelector('meta[name=ncbi_uidlist], #full-view-heading'),
            currentId: !!document.querySelector('.current-id'),
        })""")
        print(f"PubMed document markers: {signals}")
    try:
        expect(article_id).to_have_text(gold, timeout=15_000)
        expect(page.locator("h1.heading-title").first).to_contain_text(payload["results"][ranks[0] - 1]["title"])
    except AssertionError:
        raise SmokeFailure("PubMed did not render the expected article PMID and title") from None
    print(f"Gold link: HTTP {response.status}; rendered PubMed PMID and title match")


def outage(stack, page, python, question):
    python.stop()
    wait_for_ports_to_close((PYTHON,))
    with cleanup_after(stack.start_python):
        status, payload, _ = search(page, question)
        error = payload.get("error", {})
        require(status == 502 and error.get("code") == "ai_unavailable", "Expected 502 ai_unavailable")
        expect(page.get_by_role("alert")).to_contain_text("The AI service is not responding.")
        expect(page.get_by_role("heading", name="Retrieved evidence")).to_have_count(0)
        health = stack.client.get(f"{BASE}/api/health").json()
        require(health == {"status": "ok", "db": True, "ai": False}, "Unexpected Rust health during outage")
        print("Outage: clean browser error, no evidence, Rust/MySQL healthy")


def wait_for_interrupted(page, section, job_id, timeout=150):
    interrupted = section.get_by_role("heading", name=f"Job {job_id}: interrupted", exact=True)
    check = page.get_by_role("button", name="Check status", exact=True)
    deadline = monotonic() + timeout
    while not interrupted.is_visible():
        remaining = deadline - monotonic()
        require(remaining > 0, "Timed out waiting for interrupted job or resumed status poll")
        if check.is_visible():
            check.click(timeout=min(5, remaining) * 1000)
            print(f"Resumed browser status poll for job {job_id}")
        else:
            sleep(min(0.1, remaining))
    return check


def recovery(stack, page, rust, candidates):
    with stack.database() as db, db.cursor() as cursor:
        cursor.execute("SELECT pmid FROM documents")
        used = {row[0] for row in cursor.fetchall()}
        pmids = [pmid for pmid in candidates if pmid not in used][:20]
        require(len(pmids) == 20, "Not enough unused recovery PMIDs")
        job_id, started = submit(page, pmids, 0)
        expect(page.get_by_role("heading", name=f"Job {job_id}: running", exact=True)).to_be_visible()
        while monotonic() - started < 100:
            cursor.execute(
                "SELECT j.status, COUNT(d.id), COALESCE(SUM(d.status = 'pending'), 0) "
                "FROM ingest_jobs j LEFT JOIN documents d ON d.ingest_job_id = j.id "
                "WHERE j.id = %s GROUP BY j.id, j.status", (job_id,),
            )
            status, linked, pending = cursor.fetchone()
            require(status == "running", f"Recovery job ended before kill: {status}, linked={linked}")
            if linked == len(pmids) and pending:
                rust.stop()
                print(f"Killed owned Rust at {monotonic() - started:.2f}s: running, linked={linked}, pending={pending}")
                break
            sleep(0.05)
        else:
            raise SmokeFailure("Did not catch a running job with all rows linked and at least one pending")
    stack.start_rust()
    stack.check_running()
    section = page.get_by_role("region", name="Ingest job")
    check = wait_for_interrupted(page, section, job_id)
    interrupted = job(section, stack.client, job_id, started, "interrupted")
    require(interrupted["status"] == "interrupted", "Restart did not preserve the interrupted job")
    retry_button = page.get_by_role("button", name="Retry", exact=True)
    try:
        retry_button.wait_for(timeout=2500)
    except BrowserTimeout:
        print(f"Browser Retry absent; Check status visible={check.is_visible()}, "
              f"unresolved warning visible={page.get_by_text('No PMID list was saved.', exact=False).is_visible()}")
        started = monotonic()
        response = stack.client.post(f"{BASE}/api/imports/{job_id}/retry", headers={"Origin": BASE})
        print(f"Diagnostic Rust Retry POST: HTTP {response.status_code}")
        if response.status_code == 202:
            while monotonic() - started < 90:
                result = stack.client.get(f"{BASE}/api/imports/{job_id}").json()
                if result["status"] != "running":
                    print(f"Diagnostic Rust retry after {monotonic() - started:.2f}s: " +
                          ", ".join(f"{key}={result[key]}" for key in JOB_FIELDS))
                    break
                sleep(0.2)
        raise SmokeFailure("Interrupted job rendered without a Retry button; API retry is diagnostic only")
    require(retry_button.is_enabled(), "Retry button disabled on interrupted job")
    retried = monotonic()
    with page.expect_response(f"{BASE}/api/imports/{job_id}/retry", timeout=10_000) as incoming:
        retry_button.click(timeout=5_000)
    print(f"Browser Retry POST: HTTP {incoming.value.status}")
    require(incoming.value.status == 202 and incoming.value.json()["job_id"] == job_id, "Retry not accepted for the same job")
    result = job(section, stack.client, job_id, retried)
    require(result["status"] == "completed" and result["indexed"] == len(pmids) and result["failed"] == 0,
            "Recovery did not index all retry PMIDs")


def checks(stack, page, data, python):
    pmids = list(data)[:20]
    gold = pmids[0]
    question = data[gold]["QUESTION"]
    failures = []

    def step(label, action):
        try:
            stack.check_running()
            return action()
        except SmokeFailure as exc:
            print(f"FAIL {label}: {exc}")
        except Exception as exc:
            print(f"FAIL {label}: {type(exc).__name__} (raw diagnostic suppressed)")
        failures.append(label)

    def import_check(repeat=False):
        job_id, started = submit(page, pmids, 1)
        result = job(page.get_by_role("region", name="Ingest job"), stack.client, job_id, started)
        require(result["status"] == "completed", "Expansion job did not complete")
        require(result["total"] > len(pmids), "No additional related PMIDs resolved")
        field = "skipped" if repeat else "indexed"
        require(result[field] == result["total"] and not result["failed"], f"Not all documents were {field}")
        if not repeat:
            with stack.database() as db, db.cursor() as cursor:
                cursor.execute("SELECT pmid FROM documents WHERE status = 'indexed'")
                stored = {row[0] for row in cursor.fetchall()}
            require(set(pmids).issubset(stored) and len(stored) == result["total"], "Indexed rows do not match the job")
            print(f"MySQL: all {len(pmids)} seeds indexed plus {len(stored) - len(pmids)} related PMIDs")
        return result

    def page_error(exc):
        name = exc.name if exc.name in ("TypeError", "Error", "ReferenceError") else "other"
        print(f"Browser page error: {name}")

    page.on("pageerror", page_error)
    rust = stack.start_rust()
    stack.sign_in(page)
    initial = step("expanded import", import_check)
    if initial:
        def repeat_check():
            result = import_check(repeat=True)
            require(result["total"] == initial["total"], "Re-import total changed")

        step("all skipped", repeat_check)
        step("cold gold search and link", lambda: gold_search(page, question, gold))
    else:
        print("SKIP repeat and cold gold search/link: initial expanded import failed")
        step("upstream diagnostic", lambda: upstream_probe(stack.client, pmids))
    step("Python outage", lambda: outage(stack, page, python, question))
    step("restart and retry", lambda: recovery(stack, page, rust, list(data)[20:]))
    require(not failures, "Acceptance incomplete: " + ", ".join(failures))


def upstream_probe(client, pmids):
    for operation, payload in (("resolve", {"pmids": pmids, "similar_per_pmid": 1}),
                               ("fetch", {"pmids": pmids[:1]})):
        started = monotonic()
        try:
            response = client.post(f"{AI_BASE}/pubmed/{operation}", json=payload, timeout=65)
            allowed = ("PubMed is unavailable", "Invalid PubMed XML", "Unexpected PubMed response",
                       "Incomplete PubMed links", "Set NCBI_EMAIL before using PubMed")
            detail = response.json().get("detail")
            reason = next((message for message in allowed if message == detail), "no allowlisted detail")
            print(f"Direct Python {operation} probe: HTTP {response.status_code}, {reason}, {monotonic() - started:.2f}s")
        except (httpx.HTTPError, ValueError) as exc:
            print(f"Direct Python {operation} probe: {type(exc).__name__}")


def main():
    parser = argparse.ArgumentParser()
    for name in ("mysql-bin", "qdrant", "backend", "dataset"):
        parser.add_argument(f"--{name}", type=lambda value: Path(value).resolve(), required=True)
    parser.add_argument("--headed", action="store_true")
    args = parser.parse_args()
    verify_ports()
    require((ROOT / "frontend/dist/index.html").is_file(), "Build the frontend first")
    data = load_dataset(args.dataset)
    with httpx.Client(trust_env=False, timeout=4) as client:
        temp = Path(tempfile.mkdtemp(prefix="mednexus-s1-"))
        stack = Stack(args, temp, client)
        with cleanup_after(stack.clean):
            stack.start_stores()
            python = stack.start_python()
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(channel="msedge", headless=not args.headed)
                with cleanup_after(browser.close):
                    checks(stack, browser.new_page(), data, python)


if __name__ == "__main__":
    try:
        main()
    except SmokeFailure as exc:
        raise SystemExit(f"FAIL: {exc}") from None
    except Exception as exc:
        raise SystemExit(f"FAIL: {type(exc).__name__} (raw diagnostic suppressed)") from None
