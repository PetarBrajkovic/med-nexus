import logging
import re
from binascii import unhexlify
from collections import Counter, defaultdict
from collections.abc import AsyncGenerator, Iterator
from contextlib import ExitStack, contextmanager
from os import SEEK_END
from typing import BinaryIO
from zlib import decompressobj
from zlib import error as ZlibError

from pypdf import PageObject, PdfReader, get_configuration
from pypdf.errors import DependencyError, PdfReadError, PyPdfError
from pypdf.filters import ASCII85Decode
from pypdf.generic import (
    ArrayObject, ContentStream, Destination, DictionaryObject, EncodedStreamObject,
    NameObject, NullObject, NumberObject, PdfObject, StreamObject,
)
from python_multipart.multipart import parse_options_header
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect, Request

from .schemas import PdfExtractResponse, PdfPage, PdfSection

MAX_PDF_BYTES = 20 * 1024 * 1024
MAX_MULTIPART_BYTES = MAX_PDF_BYTES + 64 * 1024
MAX_FLATE_BYTES = 75_000_000
MAX_FORM_DEPTH = 32
PYPDF_INPUT_ERRORS = (
    PyPdfError, DependencyError, LookupError, TypeError, ValueError,
    AttributeError, RecursionError, ArithmeticError, NotImplementedError, ZlibError, AssertionError,
)
CONTENTS = NameObject("/Contents")
FILTER = NameObject("/Filter")
DECODE_PARMS = NameObject("/DecodeParms")
FLATE_FILTERS = {"/FlateDecode", "/Fl"}
HEX_FILTERS = {"/ASCIIHexDecode", "/AHx"}
ASCII85_FILTERS = {"/ASCII85Decode", "/A85"}
PDF_WHITESPACE = b"\0\t\n\f\r "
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


@contextmanager
def readable_pdf() -> Iterator[None]:
    try:
        yield
    except PYPDF_INPUT_ERRORS:
        raise InvalidPdf("Unreadable PDF") from None


def decode_ascii85(data: bytes) -> bytes:
    encoded, eod, tail = data.partition(b"~>")
    if not eod or tail.strip(PDF_WHITESPACE):
        raise PdfReadError("Incomplete or invalid ASCII85 stream")
    encoded = encoded.translate(None, PDF_WHITESPACE)
    digits_after_last_zero_group = len(encoded) - encoded.rfind(b"z") - 1
    if digits_after_last_zero_group % 5 == 1 or not re.fullmatch(rb"[!-uz]*", encoded):
        raise PdfReadError("Invalid ASCII85 digits")
    return ASCII85Decode.decode(encoded + eod)


class StrictContentStream(StreamObject):
    def __init__(self, source: EncodedStreamObject) -> None:
        super().__init__()
        self.source = source
        self.update(source)

    def get_data(self) -> bytes:
        source = self.source
        filters = source[FILTER]
        filters = filters if isinstance(filters, ArrayObject) else (filters,)
        config = get_configuration()
        if not 1 <= len(filters) <= min(2, config.stream_filters_maximum_length):
            raise PdfReadError("Unsupported content filter chain")
        filters = tuple(name.get_object() for name in filters)
        if not all(isinstance(name, NameObject) for name in filters):
            raise PdfReadError("Invalid content filter name")

        params = source[DECODE_PARMS] if DECODE_PARMS in source else NullObject()
        if not isinstance(params, NullObject):
            params = params if isinstance(params, ArrayObject) else (params,)
            if len(params) != len(filters) or any(
                not isinstance(option, NullObject) and (type(option) is not DictionaryObject or option)
                for option in (value.get_object() for value in params)
            ):
                raise PdfReadError("Unsupported content decode parameters")

        data = source._data
        if filters[0] in HEX_FILTERS:
            encoded, eod, tail = data.partition(b">")
            if not eod or tail.strip(PDF_WHITESPACE):
                raise PdfReadError("Incomplete or invalid ASCIIHex stream")
            encoded = encoded.translate(None, PDF_WHITESPACE)
            data = unhexlify(encoded + b"0" if len(encoded) % 2 else encoded)
            filters = filters[1:]
        elif filters[0] in ASCII85_FILTERS:
            data = decode_ascii85(data)
            filters = filters[1:]
        if not filters:
            return data
        if len(filters) != 1 or filters[0] not in FLATE_FILTERS:
            raise PdfReadError("Unsupported content filter chain")
        limit = min(MAX_FLATE_BYTES, config.zlib_maximum_output_length or MAX_FLATE_BYTES)
        inflater = decompressobj()
        decoded = inflater.decompress(data, limit)
        if not inflater.eof or inflater.unused_data.strip(PDF_WHITESPACE):
            raise PdfReadError("Incomplete or invalid Flate stream")
        return decoded


def strict_stream(stream: PdfObject) -> StreamObject:
    if isinstance(stream, EncodedStreamObject):
        return StrictContentStream(stream)
    if not isinstance(stream, StreamObject):
        raise PdfReadError("Invalid content stream")
    return stream


def prepare_invoked_forms(
    page: PageObject, content: ContentStream, reader: PdfReader, restore: ExitStack,
) -> None:
    active: set[int] = set()
    invocations = 0
    limit = get_configuration().xform_maximum_invocations_per_extraction

    def visit(owner: DictionaryObject, stream: ContentStream) -> None:
        nonlocal invocations
        xobjects = None
        for operands, operator in stream.operations:
            if operator != b"Do":
                continue
            if len(operands) != 1 or not isinstance(operands[0], NameObject):
                raise PdfReadError("Invalid XObject invocation")
            name = operands[0]
            if xobjects is None:
                xobjects = owner.get_inherited("/Resources")["/XObject"]
                if not isinstance(xobjects, DictionaryObject) or isinstance(xobjects, StreamObject):
                    raise PdfReadError("Invalid XObject resources")
            original = xobjects.raw_get(name)
            target = original.get_object()
            if not isinstance(target, StreamObject):
                raise PdfReadError("Invalid XObject stream")
            if target["/Subtype"] == "/Image":
                continue
            if target["/Subtype"] != "/Form":
                raise PdfReadError("Unsupported XObject subtype")
            form = strict_stream(target)
            identity = id(form.source if isinstance(form, StrictContentStream) else form)
            if identity in active or len(active) >= MAX_FORM_DEPTH or invocations >= limit:
                raise PdfReadError("Cyclic or excessive Form XObject invocations")
            invocations += 1
            active.add(identity)
            visit(form, ContentStream(form, reader, "bytes"))
            active.remove(identity)
            if form is not target:
                restore.callback(xobjects.__setitem__, name, original)
                xobjects[name] = form

    visit(page, content)


def extract_page_text(page: PageObject, reader: PdfReader) -> str:
    if CONTENTS not in page:
        return page.extract_text()
    original = page.raw_get(CONTENTS)
    contents = original.get_object()
    if isinstance(contents, NullObject):
        return page.extract_text()
    if isinstance(contents, ArrayObject):
        contents = ArrayObject(strict_stream(item.get_object()) for item in contents)
    else:
        contents = strict_stream(contents)
    content = ContentStream(contents, reader, "bytes")
    with ExitStack() as restore:
        prepare_invoked_forms(page, content, reader, restore)
        restore.callback(page.__setitem__, CONTENTS, original)
        page[CONTENTS] = content
        return page.extract_text()


def page_tree_count(reader: PdfReader) -> int:
    config = get_configuration()
    seen: set[int] = set()

    def visit(entry: PdfObject, depth: int) -> int:
        if depth > config.page_tree_maximum_depth or len(seen) >= config.page_tree_maximum_entries:
            raise PdfReadError("Page tree exceeds traversal limits")
        node = entry.get_object()
        if not isinstance(node, DictionaryObject) or isinstance(node, StreamObject) or id(node) in seen:
            raise PdfReadError("Invalid or repeated page tree entry")
        seen.add(id(node))
        kind = node["/Type"]
        if isinstance(kind, NameObject) and kind == "/Page" and depth and "/Kids" not in node:
            return 1
        if not isinstance(kind, NameObject) or kind != "/Pages":
            raise PdfReadError("Invalid page tree node type")
        kids = node["/Kids"]
        count = node["/Count"]
        if not isinstance(kids, ArrayObject) or not isinstance(count, NumberObject) or count < 0:
            raise PdfReadError("Invalid page tree children or count")
        actual = sum(visit(child, depth + 1) for child in kids)
        if actual != count:
            raise PdfReadError("Page tree count does not match its leaves")
        return actual

    return visit(reader.root_object["/Pages"], 0)


def validate_pdf_boundaries(source: BinaryIO) -> None:
    if source.read(5) != b"%PDF-":
        raise InvalidPdf("Unreadable PDF")
    end = source.seek(0, SEEK_END)
    while end:
        start = max(0, end - 8192)
        source.seek(start)
        tail = source.read(end - start).rstrip(PDF_WHITESPACE)
        if tail:
            marker_line_break = start + len(tail) - 6
            if marker_line_break >= 0:
                source.seek(marker_line_break)
                if source.read(6) in (b"\n%%EOF", b"\r%%EOF"):
                    source.seek(0)
                    return
            break
        end = start
    raise InvalidPdf("Unreadable PDF")


def extract_pdf(source: BinaryIO) -> PdfExtractResponse:
    validate_pdf_boundaries(source)
    with readable_pdf(), PdfReader(source, strict=True) as reader:
        if reader.is_encrypted:
            raise InvalidPdf("Encrypted PDF")
        expected_pages = page_tree_count(reader)
        if len(reader.pages) != expected_pages:
            raise PdfReadError("Parser did not preserve page tree entries")
        page_texts = [extract_page_text(page, reader) for page in reader.pages]
        bookmarks = bookmark_titles(reader, len(page_texts))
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
        with readable_pdf():
            for entry in reader.outline:
                if isinstance(entry, Destination) and entry.title:
                    index = reader.get_destination_page_number(entry)
                    if index is not None and 0 <= index < page_count:
                        titles[index + 1].add(" ".join(entry.title.split()).casefold())
    except InvalidPdf:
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
