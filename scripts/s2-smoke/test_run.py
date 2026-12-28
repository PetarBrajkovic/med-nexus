import socket
from tempfile import TemporaryDirectory
from pathlib import Path
import unittest
from unittest.mock import patch

from playwright.sync_api import sync_playwright

import verify


class SmokeChecks(unittest.TestCase):
    def test_outage_port_refuses_connections_and_competing_binds(self):
        with socket.socket() as probe:
            probe.bind((verify.HOST, 0))
            port = probe.getsockname()[1]
        with patch.object(verify, "OLLAMA", port), verify.reserve_ollama_port():
            with self.assertRaises(verify.SmokeFailure), verify.reserve_ollama_port():
                self.fail("Second owner reserved the Ollama port")
            with self.assertRaises(OSError), socket.create_connection((verify.HOST, port), timeout=2):
                self.fail("Outage reservation accepted a request")
        with patch.object(verify, "OLLAMA", port), verify.reserve_ollama_port():
            pass

    def test_model_copy_rejects_non_digest_paths(self):
        with TemporaryDirectory() as scratch:
            source = Path(scratch) / "source"
            manifest = source / verify.MANIFEST
            manifest.parent.mkdir(parents=True)
            manifest.write_text('{"config":{"digest":"../not-a-blob"},"layers":[]}', encoding="utf-8")
            destination = Path(scratch) / "destination"
            with self.assertRaisesRegex(verify.SmokeFailure, "Unexpected model blob digest"):
                verify.copy_model(source, destination)
            self.assertFalse(destination.exists())

    def test_marker_validation_matches_identity_not_marker_or_citation_order(self):
        pmid, other = verify.PMIDS
        chunks = [
            {"document_id": "other", "chunk_index": 0, "text": "Other quote", "page": None, "section": "Abstract"},
            {"document_id": "gold", "chunk_index": 3, "text": "Exact\nquote", "page": None, "section": "Abstract"},
        ]
        documents = {"other": (other, "Other title"), "gold": (pmid, "Gold title")}
        points = {verify.identity(chunk): chunk for chunk in chunks}
        citations = [
            {"marker": marker, "document_id": chunk["document_id"], "chunk_index": chunk["chunk_index"],
             "pmid": article, "title": title, "url": f"https://pubmed.ncbi.nlm.nih.gov/{article}/"}
            for marker, chunk, article, title in ((1, chunks[1], pmid, "Gold title"),
                                                  (2, chunks[0], other, "Other title"))
        ]
        result = {"abstained": False, "answer": "Answered [1]", "chunks": chunks, "citations": citations,
                  "key_findings": [{"text": "Finding", "citations": [2]}]}
        markup = f"""
            <div role="status">Answer ready.</div>
            <p class="answer-text">Answered <a href="#gold" aria-label="View evidence 1">[1]</a></p>
            <h3>Key findings</h3><ul><li>Finding <a href="#other">[2]</a></li></ul>
            <section aria-label="Original evidence"><ul>
              <li><h3 id="other" tabindex="-1">Other title</h3>
                <a href="https://pubmed.ncbi.nlm.nih.gov/{other}/">PMID {other}</a>
                <blockquote>Other quote</blockquote></li>
              <li><h3 id="gold" tabindex="-1">Gold title</h3>
                <a href="https://pubmed.ncbi.nlm.nih.gov/{pmid}/">PMID {pmid}</a>
                <blockquote>Exact\nquote</blockquote></li>
            </ul></section>
            <script>
              document.onclick = event => {{
                if (!event.target.hash) return;
                event.preventDefault();
                document.querySelector(event.target.hash).focus();
              }};
            </script>
        """
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="msedge")
            with verify.s1.cleanup_after(browser.close):
                page = browser.new_page()
                page.set_content(markup)
                source = verify.cited_answer(page, 200, result, documents, points)
                self.assertEqual(source[1], pmid)
                page.locator(".answer-text a").evaluate("link => link.href = '#other'")
                with self.assertRaises(AssertionError):
                    verify.cited_answer(page, 200, result, documents, points)
                page.locator("#gold ~ blockquote").evaluate("quote => quote.textContent = 'Exact quote'")
                with self.assertRaisesRegex(verify.SmokeFailure, "differs verbatim"):
                    verify.cited_answer(page, 200, result, documents, points)


if __name__ == "__main__":
    unittest.main()
