import logging
import re
from collections import Counter, defaultdict
from collections.abc import AsyncGenerator
from typing import BinaryIO
from zlib import error as ZlibError

from pypdf import PdfReader
from pypdf.errors import DependencyError, PyPdfError
from pypdf.generic import Destination
from python_multipart.multipart import parse_options_header
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect, Request

from .schemas import PdfExtractResponse, PdfPage, PdfSection

MAX_PDF_BYTES = 20 * 1024 * 1024
MAX_MULTIPART_BYTES = MAX_PDF_BYTES + 64 * 1024
PYPDF_INPUT_ERRORS = (
    PyPdfError, DependencyError, LookupError, TypeError, ValueError,
    AttributeError, RecursionError, ArithmeticError, NotImplementedError, ZlibError, AssertionError,
)
SURROGATE = re.compile(r"[\ud800-\udfff]")
HEADING = re.compile(
    r"(?:[0-9]+(?:\.[0-9]+)*\.?\s+)?"
    r"(?:abstract|introduction|background|materials and methods|methods|"
    r"results(?: and discussion)?|discussion|conclusions?|references)",
    re.IGNORECASE,
)

for name in ("pypdf", "python_multipart"):
    parser_logger = logging.getLogger(name)
    parser_logger.addHandler(logging.NullHandler())
    parser_logger.propagate = False


class InvalidPdf(Exception):
    pass


class PdfMultipartParser(MultiPartParser):
    def __init__(self, request: Request) -> None:
        self.complete = False
        super().__init__(request.headers, self.bounded_stream(request), max_files=1, max_fields=0)

    def on_end(self) -> None:
        self.complete = True

    async def bounded_stream(self, request: Request) -> AsyncGenerator[bytes, None]:
        size = 0
        async for data in request.stream():
            size += len(data)
            if size > MAX_MULTIPART_BYTES:
                raise InvalidPdf("PDF must be at most 20 MiB")
            yield data
        if not self.complete:
            raise MultiPartException("Missing closing multipart boundary")


async def extract_upload(request: Request) -> PdfExtractResponse:
    content_type, _ = parse_options_header(request.headers.get("content-type"))
    if content_type != b"multipart/form-data":
        raise InvalidPdf("Expected one multipart file field named file")
    try:
        form = await PdfMultipartParser(request).parse()
    except (MultiPartException, ClientDisconnect):
        raise InvalidPdf("Expected one multipart file field named file") from None
    try:
        file = form.get("file")
        if not isinstance(file, UploadFile):
            raise InvalidPdf("Expected one multipart file field named file")
        dispositions = file.headers.getlist("content-disposition")
        if len(dispositions) != 1 or parse_options_header(dispositions[0])[0] != b"form-data":
            raise InvalidPdf("Expected one multipart file field named file")
        mime, _ = parse_options_header(file.content_type)
        if mime != b"application/pdf" and not (
            file.content_type is None and (file.filename or "").lower().endswith(".pdf")
        ):
            raise InvalidPdf("Expected application/pdf")
        if not file.size:
            raise InvalidPdf("PDF must not be empty")
        if file.size > MAX_PDF_BYTES:
            raise InvalidPdf("PDF must be at most 20 MiB")
        return await run_in_threadpool(extract_pdf, file.file)
    finally:
        await form.close()


def extract_pdf(source: BinaryIO) -> PdfExtractResponse:
    if source.read(5) != b"%PDF-":
        raise InvalidPdf("Unreadable PDF")
    source.seek(0)
    try:
        with PdfReader(source, strict=True) as reader:
            if reader.is_encrypted:
                raise InvalidPdf("Encrypted PDF")
            page_texts = [page.extract_text() for page in reader.pages]
            bookmarks = bookmark_titles(reader, len(page_texts))
    except PYPDF_INPUT_ERRORS:
        raise InvalidPdf("Unreadable PDF") from None
    pages = [PdfPage(page=number, text=text.strip()) for number, text in enumerate(page_texts, 1)]
    if any(SURROGATE.search(page.text) for page in pages):
        raise InvalidPdf("Unreadable PDF")
    if not any(page.text for page in pages):
        raise InvalidPdf("PDF contains no extractable text")
    return PdfExtractResponse(
        page_count=len(pages), pages=pages, sections=extract_sections(pages, bookmarks),
    )


def bookmark_titles(reader: PdfReader, page_count: int) -> dict[int, set[str]]:
    titles: dict[int, set[str]] = defaultdict(set)
    try:
        for entry in reader.outline:
            if isinstance(entry, Destination) and entry.title:
                index = reader.get_destination_page_number(entry)
                if index is not None and 0 <= index < page_count:
                    titles[index + 1].add(" ".join(entry.title.split()).casefold())
    except PYPDF_INPUT_ERRORS:
        return {}
    return titles


def extract_sections(pages: list[PdfPage], bookmarks: dict[int, set[str]]) -> list[PdfSection]:
    sections = []
    title = ""
    start_page = 0
    lines: list[str] = []
    for page in pages:
        page_lines = page.text.split("\n")
        titles = bookmarks.get(page.page, set())
        occurrences = Counter(" ".join(line.split()).casefold() for line in page_lines) if titles else {}
        for line in page_lines:
            normalized = " ".join(line.split())
            key = normalized.casefold()
            if HEADING.fullmatch(normalized) or (key in titles and occurrences[key] == 1):
                if lines:
                    sections.append(PdfSection(
                        title=title, start_page=start_page, text="\n".join(lines).rstrip(),
                    ))
                title = line.strip()
                start_page = page.page
                lines = []
            if title:
                lines.append(line)
    if lines:
        sections.append(PdfSection(title=title, start_page=start_page, text="\n".join(lines).rstrip()))
    return sections
