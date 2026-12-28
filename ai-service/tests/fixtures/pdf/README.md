# PDF extraction checks and P16 handoff

`tests/test_pdf.py` generates its own PDFs. It runs offline, including tests for
an interior blank page, two columns, bookmarks, encrypted and image-only files,
malformed input (including a skipped page-tree entry, incorrect subtree count,
a broken xref pointer, a truncated incremental revision, a broken page content
reference and corrupt Flate, ASCIIHex, ASCII85 and RunLength streams after a
readable page), invalid multipart dispositions, and the exact 20,971,520-byte
file limit. Invoked Form XObject tests cover valid, corrupt, nested, repeated,
cyclic, and over-limit forms as well as ignoring unused resources. It also checks standalone
ASCII85 and ReportLab-style ASCII85 followed by Flate, including decode limits.
No patient data or article PDFs are stored here.

## Checks with published PDFs

These publisher PDFs are [Creative Commons Attribution](https://plos.org/open-science/open-access/)
articles, not scans or clinical uploads. Use the publisher's **Download PDF**
link. From `ai-service/`, run `AI_PORT=18173 .venv/Scripts/python -m app` with
`QDRANT_URL` set to an isolated instance or an unused loopback port (PDF extraction
does not need Qdrant). Open `http://127.0.0.1:18173/docs`, and upload each file through
`POST /pdf/extract`. Compare response page numbers and heading text against the
download, not the printed page labels. Do not use private uploads for this check.

| PDF checked over HTTP | Observation |
| --- | --- |
| Erren and Bourne, [Ten Simple Rules for a Good Poster Presentation](https://doi.org/10.1371/journal.pcbi.0030102) | Two pages; rules 1–7 and 8–10 were in order on their respective pages in this multi-column example. Only `References` on p. 2 was recognized as a section. |
| Osborne et al., [Ten Simple Rules for Effective Computational Research](https://doi.org/10.1371/journal.pcbi.1003506) | Three pages; only `References` on p. 3 was recognized. The rule headings remained in the page text. |
| Kim et al., [Regulation of Autoimmune Germinal Center Reactions in Lupus-Prone BXD2 Mice by Follicular Helper T Cells](https://doi.org/10.1371/journal.pone.0120294) | Fifteen pages; `Abstract` and `Introduction` p. 1, `Materials and Methods` p. 2, `Results` p. 5, `Discussion` p. 10, and `References` p. 12. Mouse study, no patient data. |

A scratch copy of the poster article made with `PdfWriter` inserted a blank
page between its two original pages. The live response returned three pages,
with `{"page":2,"text":""}` and `References` shifted to p. 3. The original PDFs
were not changed.

## Guidance for P16

- Treat a `422` from `/pdf/extract` as non-retryable for the same upload.
  Replace the invalid, encrypted or textless file rather than resubmitting
  unchanged bytes. Unreadable page content fails the entire upload instead of
  returning partial evidence. The final revision must end with a complete
  `%%EOF` line, apart from trailing PDF whitespace; a truncated update must
  not return an older revision. The page tree is checked before assigning page
  numbers: skipped or repeated entries and inconsistent subtree counts fail
  the document. Malformed bookmarks alone do not fail extraction;
  use the page text when usable headings are absent.
- `pages` is the authoritative citation input: 1-based PDF positions, in file
  order, including blank or image-only pages as empty text when other pages
  contain text. Skip empty pages without renumbering. Chunk within page boundaries
  so overlapping chunks still have an unambiguous source page.
- `sections` is advisory, not an exhaustive partition. The extractor accepts
  standalone common scientific headings (including numbered forms) and top-level
  bookmark titles only when they match one line on the destination page. `text`
  includes the heading and subsequent extracted text up to the next recognized
  heading; `start_page` is the heading's page, not the location of every sentence
  in that section. Front matter before the first heading is only in `pages`.
- For summarization, fall back to nonempty pages (e.g. `Page 1`) when sections
  are absent or insufficient, such as when only `References` is detected. For
  indexing, use the page text even when sections exist; leave the section label
  unset for any chunk that cannot be aligned confidently. Do not index summary
  text or assign a whole cross-page section to its starting page.
- pypdf reads the embedded text. Column order within a page follows the content
  stream and can be wrong; headers, footers and captions may interrupt prose,
  and tables, equations, ligatures and custom fonts can extract poorly. There
  is no OCR, column reconstruction or guessing of headings from font size.
  Strict parsing can reject damaged PDF files a viewer manages to open. The
  extractor accepts unfiltered page `/Contents` and invoked Form XObjects,
  including complete Flate, ASCIIHex or ASCII85 streams and either ASCII
  filter followed by Flate. Other filters,
  orders, nonempty decode parameters and invalid content array entries fail
  the upload. PDF whitespace after an encoded stream is allowed. ASCII85
  and Flate each default to a 75,000,000-byte output cap per decoding stage.
  Cyclic Form invocations, nesting beyond 32, or more than 5,000 Form
  invocations per page fail extraction rather than dropping text. Only
  invoked Forms are checked; image XObjects are left alone. Strict checking
  may decode a Form again during text extraction; these limits do not cap
  total memory or CPU across a document. This is not a full PDF validator:
  resources such as fonts still use pypdf's best-effort extraction.
