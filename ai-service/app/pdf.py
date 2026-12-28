import logging
import re
from collections import Counter, defaultdict
from collections.abc import AsyncGenerator, Iterator
from contextlib import contextmanager
from typing import BinaryIO
from zlib import decompressobj
from zlib import error as ZlibError

from pypdf import PageObject, PdfReader, get_configuration
from pypdf.errors import DependencyError, PdfReadError, PyPdfError
from pypdf.filters import Predictor, decode_stream_data
from pypdf.generic import (
    ArrayObject, ContentStream, Destination, DictionaryObject, EncodedStreamObject,
    NameObject, NullObject, StreamObject,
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
PYPDF_INPUT_ERRORS = (
    PyPdfError, DependencyError, LookupError, TypeError, ValueError,
    AttributeError, RecursionError, ArithmeticError, NotImplementedError, ZlibError, AssertionError,
)
CONTENTS = NameObject("/Contents")
FILTER = NameObject("/Filter")
DECODE_PARMS = NameObject("/DecodeParms")
FLATE_FILTERS = {"/FlateDecode", "/Fl"}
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


class StrictPageContentStream(EncodedStreamObject):
    def __init__(self, source: EncodedStreamObject) -> None:
        super().__init__()
        self.update(source)
        self._data = source._data

    def get_data(self) -> bytes:
        filters = self[FILTER]
        filters = filters if isinstance(filters, ArrayObject) else (filters,)
        if not all(isinstance(name, NameObject) for name in filters):
            raise PdfReadError("Invalid content stream filters")
        if not FLATE_FILTERS.intersection(filters):
            return super().get_data()

        config = get_configuration()
        if len(filters) > config.stream_filters_maximum_length:
            raise PdfReadError("Too many content stream filters")
        params = self[DECODE_PARMS] if DECODE_PARMS in self else NullObject()
        if isinstance(params, NullObject):
            params = (params,) * len(filters)
        elif not isinstance(params, ArrayObject):
            params = (params,)

        if len(params) != len(filters):
            raise PdfReadError("Invalid content stream decode parameters")

        data = self._data
        work = 0
        for name, options in zip(filters, params, strict=True):
            work += len(data)
            remaining = config.stream_decoding_work_maximum_length - work
            if remaining <= 0:
                raise PdfReadError("Content stream exceeds decoding work limit")
            if name in FLATE_FILTERS:
                limit = min(remaining, MAX_FLATE_BYTES, config.zlib_maximum_output_length or MAX_FLATE_BYTES)
                inflater = decompressobj()
                data = inflater.decompress(data, limit)
                if not inflater.eof or inflater.unused_data.strip(b"\0\t\n\f\r "):
                    raise PdfReadError("Incomplete or invalid Flate stream")
                options = options.get_object()
                if isinstance(options, NullObject):
                    options = DictionaryObject()
                if not isinstance(options, DictionaryObject):
                    raise PdfReadError("Invalid Flate decode parameters")
                data = Predictor(options).decode(data)
            else:
                stage = EncodedStreamObject()
                stage.update(self)
                stage[FILTER] = name
                stage[DECODE_PARMS] = options
                stage._data = data
                data = decode_stream_data(stage)
            work += len(data)
            if work > config.stream_decoding_work_maximum_length:
                raise PdfReadError("Content stream exceeds decoding work limit")
        return data


def page_stream(stream: StreamObject | NullObject) -> StreamObject | NullObject:
    if isinstance(stream, EncodedStreamObject):
        return StrictPageContentStream(stream)
    if not isinstance(stream, (StreamObject, NullObject)):
        raise PdfReadError("Invalid page content stream")
    return stream


def extract_page_text(page: PageObject, reader: PdfReader) -> str:
    if CONTENTS not in page:
        return page.extract_text()
    original = page.raw_get(CONTENTS)
    contents = original.get_object()
    if isinstance(contents, NullObject):
        return page.extract_text()
    if isinstance(contents, ArrayObject):
        contents = ArrayObject(page_stream(item.get_object()) for item in contents)
    else:
        contents = page_stream(contents)
    page[CONTENTS] = ContentStream(contents, reader, "bytes")
    try:
        return page.extract_text()
    finally:
        page[CONTENTS] = original


def extract_pdf(source: BinaryIO) -> PdfExtractResponse:
    if source.read(5) != b"%PDF-":
        raise InvalidPdf("Unreadable PDF")
    source.seek(0)
    with readable_pdf(), PdfReader(source, strict=True) as reader:
        if reader.is_encrypted:
            raise InvalidPdf("Encrypted PDF")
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
