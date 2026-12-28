import asyncio
from base64 import a85encode
from io import BytesIO
from zlib import compress, compressobj

import httpx
import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter, apply_configuration
from pypdf.generic import (
    ArrayObject, DecodedStreamObject, DictionaryObject, EncodedStreamObject, IndirectObject,
    NameObject, NullObject, NumberObject,
)

from app.main import app


@pytest.fixture
def client():
    with TestClient(app) as client:
        yield client


def pdf_bytes(
    *page_content: bytes | EncodedStreamObject | ArrayObject,
    password: str | None = None,
    bookmarks: tuple[tuple[str, int], ...] = (),
    to_unicode: bytes | None = None,
    malformed_bookmark: str | None = None,
) -> bytes:
    writer = PdfWriter()
    for content in page_content:
        page = writer.add_blank_page(240, 200)
        font = DictionaryObject({
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        })
        if to_unicode is not None:
            mapping = DecodedStreamObject()
            mapping.set_data(to_unicode)
            font[NameObject("/ToUnicode")] = mapping
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        })
        if isinstance(content, bytes):
            stream = DecodedStreamObject()
            stream.set_data(content)
            page.replace_contents(stream)
        else:
            page.replace_contents(content)
    for title, page in bookmarks:
        writer.add_outline_item(title=title, page_number=page)
    if malformed_bookmark is not None:
        bookmark = writer.add_outline_item(title=malformed_bookmark, page_number=0)
        bookmark.get_object()["/A"]["/D"][0] = NameObject("/NotAPage")
    if password is not None:
        writer.encrypt(password)
    data = BytesIO()
    writer.write(data)
    return data.getvalue()


def text(*lines: str) -> bytes:
    operators = "\n".join(f"({line}) Tj T*" for line in lines)
    return f"BT /F1 10 Tf 12 TL 10 170 Td\n{operators}\nET".encode("ascii")


def post_pdf(client, data):
    return client.post("/pdf/extract", files={"file": ("test.pdf", data, "application/pdf")})


def test_extracts_headings_and_preserves_page_provenance(client):
    data = pdf_bytes(
        text("Front matter", "1. Introduction", "Opening sentence."),
        b"",
        text("Continued sentence.", "Methods", "Two measurements."),
    )
    response = post_pdf(client, data)
    assert response.status_code == 200
    assert response.json() == {
        "page_count": 3,
        "pages": [
            {"page": 1, "text": "Front matter\n1. Introduction\nOpening sentence."},
            {"page": 2, "text": ""},
            {"page": 3, "text": "Continued sentence.\nMethods\nTwo measurements."},
        ],
        "sections": [
            {"title": "1. Introduction", "start_page": 1,
             "text": "1. Introduction\nOpening sentence.\n\nContinued sentence."},
            {"title": "Methods", "start_page": 3, "text": "Methods\nTwo measurements."},
        ],
    }


@pytest.mark.parametrize("declared_count", [2, 1])
def test_rejects_skipped_page_tree_entry_without_renumbering(client, caplog, declared_count):
    writer = PdfWriter(clone_from=BytesIO(pdf_bytes(b"", text("Actual second page"))))
    tree = writer.root_object["/Pages"]
    tree["/Kids"][0] = NullObject()
    tree[NameObject("/Count")] = NumberObject(declared_count)
    data = BytesIO()
    writer.write(data)

    response = post_pdf(client, data.getvalue())
    assert response.status_code == 422
    assert response.json() == {"detail": "Unreadable PDF"}
    assert not any(record.exc_info for record in caplog.records)


@pytest.mark.parametrize("branch_count, expected", [(1, 200), (2, 422)])
def test_nested_page_tree_checks_subtree_count(client, branch_count, expected):
    writer = PdfWriter(clone_from=BytesIO(pdf_bytes(text("First page"), text("Second page"))))
    root = writer.root_object["/Pages"]
    kids = root["/Kids"]
    first = kids[0]
    branch = writer._add_object(DictionaryObject({
        NameObject("/Type"): NameObject("/Pages"),
        NameObject("/Kids"): ArrayObject([first]),
        NameObject("/Count"): NumberObject(branch_count),
        NameObject("/Parent"): root.indirect_reference,
    }))
    first.get_object()[NameObject("/Parent")] = branch
    kids[0] = branch
    data = BytesIO()
    writer.write(data)

    response = post_pdf(client, data.getvalue())
    assert response.status_code == expected
    if expected == 200:
        assert response.json() == {
            "page_count": 2,
            "pages": [{"page": 1, "text": "First page"}, {"page": 2, "text": "Second page"}],
            "sections": [],
        }
    else:
        assert response.json() == {"detail": "Unreadable PDF"}


def flate_stream(data: bytes, *, hex_encoded: bool = False) -> EncodedStreamObject:
    stream = EncodedStreamObject()
    flate = NameObject("/FlateDecode")
    if hex_encoded:
        stream[NameObject("/Filter")] = ArrayObject([NameObject("/ASCIIHexDecode"), flate])
        data = data.hex().encode("ascii") + b">"
    else:
        stream[NameObject("/Filter")] = flate
    stream._data = data
    return stream


def ascii85_stream(data: bytes, *, flate: bool = False, alias: bool = False) -> EncodedStreamObject:
    stream = EncodedStreamObject()
    ascii85 = NameObject("/A85" if alias else "/ASCII85Decode")
    stream[NameObject("/Filter")] = (
        ArrayObject([ascii85, NameObject("/FlateDecode")]) if flate else ascii85
    )
    stream._data = data
    return stream


@pytest.mark.parametrize("flate, alias", [(False, False), (True, False), (True, True)])
def test_extracts_ascii85_page_content(client, flate, alias):
    content = text("Example")
    encoded = a85encode(compress(content) if flate else b"\0" * 4 + content, wrapcol=17)
    stream = ascii85_stream(encoded + b"~>\r\n", flate=flate, alias=alias)

    response = post_pdf(client, pdf_bytes(stream, b""))
    assert response.status_code == 200
    assert response.json() == {
        "page_count": 2,
        "pages": [{"page": 1, "text": "Example"}, {"page": 2, "text": ""}],
        "sections": [],
    }


@pytest.mark.parametrize("data", [
    b"!!!!!",
    b"!!!!!~>junk",
    b"!!!!!\v~>",
    b"!!!!!!~>",
    b"!z~>",
    b"uuuuu~>",
], ids=["missing-eod", "trailing-data", "non-pdf-whitespace", "single-final-digit", "misplaced-z", "overflow"])
def test_rejects_corrupt_ascii85_after_readable_page(client, caplog, data):
    response = post_pdf(client, pdf_bytes(text("Readable page"), ascii85_stream(data)))
    assert response.status_code == 422
    assert response.json() == {"detail": "Unreadable PDF"}
    assert not any(record.exc_info for record in caplog.records)


def test_rejects_truncated_flate_under_ascii85_after_readable_page(client):
    stream = ascii85_stream(a85encode(compress(text("Missing evidence"))[:-1]) + b"~>", flate=True)
    response = post_pdf(client, pdf_bytes(text("Readable page"), stream))
    assert response.status_code == 422
    assert response.json() == {"detail": "Unreadable PDF"}


@pytest.mark.parametrize("encoded", [b"z" * 17, b"!!!!!" * 17], ids=["zero-shorthand", "ordinary-groups"])
def test_preserves_ascii85_output_limit(client, encoded):
    data = pdf_bytes(text("Readable page"), ascii85_stream(encoded + b"~>"))
    with apply_configuration(ascii85_maximum_output_length=68):
        assert post_pdf(client, data).status_code == 200
    with apply_configuration(ascii85_maximum_output_length=67):
        response = post_pdf(client, data)
    assert response.status_code == 422
    assert response.json() == {"detail": "Unreadable PDF"}


def test_preserves_flate_output_limit_under_ascii85(client):
    stream = ascii85_stream(a85encode(compress(text("Missing evidence"))) + b"~>", flate=True)
    with apply_configuration(zlib_maximum_output_length=16):
        response = post_pdf(client, pdf_bytes(text("Readable page"), stream))
    assert response.status_code == 422
    assert response.json() == {"detail": "Unreadable PDF"}


@pytest.mark.parametrize("page", [
    flate_stream(b"private corrupt stream"),
    flate_stream(compress(text("Missing evidence"))[:-4]),
    ArrayObject([flate_stream(compress(b"q Q")), flate_stream(b"private corrupt stream")]),
    flate_stream(b"private corrupt stream", hex_encoded=True),
    flate_stream(b""),
    ArrayObject([flate_stream(compress(b"q Q")), NullObject()]),
], ids=["bad-header", "truncated", "array", "filter-chain", "empty-encoded-bytes", "null-array-entry"])
def test_corrupt_page_content_is_not_reported_as_blank_or_partial(client, caplog, page):
    response = post_pdf(client, pdf_bytes(text("Readable page"), page))
    assert response.status_code == 422
    assert response.json() == {"detail": "Unreadable PDF"}
    assert "private corrupt stream" not in caplog.text
    assert not any(record.exc_info for record in caplog.records)


@pytest.mark.parametrize("filter_name, data", [
    ("/RunLengthDecode", b"\x05"),
    ("/ASCIIHexDecode", b"2020"),
], ids=["truncated-run-length", "missing-hex-terminator"])
def test_rejects_corrupt_non_flate_content_after_readable_page(client, filter_name, data):
    stream = EncodedStreamObject()
    stream[NameObject("/Filter")] = NameObject(filter_name)
    stream._data = data

    response = post_pdf(client, pdf_bytes(text("Readable page"), stream))
    assert response.status_code == 422
    assert response.json() == {"detail": "Unreadable PDF"}


def test_rejects_page_content_that_exceeds_the_inflate_limit(client):
    compressor = compressobj()
    block = b" " * 1_000_000
    compressed = b"".join(compressor.compress(block) for _ in range(76)) + compressor.flush()
    response = post_pdf(client, pdf_bytes(text("Readable page"), flate_stream(compressed)))
    assert response.status_code == 422
    assert response.json() == {"detail": "Unreadable PDF"}


def form_pdf(*data: bytes, calls: bytes = b"/Fm Do", cyclic: bool = False) -> bytes:
    writer = PdfWriter(clone_from=BytesIO(pdf_bytes(text("Readable page"), calls, b"")))
    resources = writer.pages[1]["/Resources"]
    fonts = resources["/Font"]
    forms = []
    for content in data:
        form = flate_stream(content)
        form.update({
            NameObject("/Type"): NameObject("/XObject"),
            NameObject("/Subtype"): NameObject("/Form"),
            NameObject("/BBox"): ArrayObject(NumberObject(n) for n in (0, 0, 240, 200)),
            NameObject("/Resources"): DictionaryObject({NameObject("/Font"): fonts}),
        })
        forms.append(writer._add_object(form))
    children = forms[1:] + (forms[:1] if cyclic else [])
    for parent, child in zip(forms, children):
        parent.get_object()["/Resources"][NameObject("/XObject")] = DictionaryObject({
            NameObject("/Fm"): child,
        })
    resources[NameObject("/XObject")] = DictionaryObject({
        NameObject("/Fm"): forms[0],
    })
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


@pytest.mark.parametrize("nested", [False, True])
def test_corrupt_invoked_form_is_not_reported_as_blank(client, caplog, nested):
    wrappers = [compress(b"/Fm Do")] if nested else []
    content = compress(text("Form text"))
    response = post_pdf(client, form_pdf(*wrappers, content))
    assert response.status_code == 200
    assert response.json() == {
        "page_count": 3,
        "pages": [{"page": 1, "text": "Readable page"}, {"page": 2, "text": "Form text"}, {"page": 3, "text": ""}],
        "sections": [],
    }

    for corrupt in (b"private corrupt form", content[:-4]):
        response = post_pdf(client, form_pdf(*wrappers, corrupt))
        assert response.status_code == 422
        assert response.json() == {"detail": "Unreadable PDF"}
    assert "private corrupt form" not in caplog.text
    assert not any(record.exc_info for record in caplog.records)


def test_ignores_corrupt_uninvoked_form(client):
    response = post_pdf(client, form_pdf(b"corrupt unused form", calls=b"q Q"))
    assert response.status_code == 200
    assert response.json()["pages"] == [
        {"page": 1, "text": "Readable page"}, {"page": 2, "text": ""}, {"page": 3, "text": ""},
    ]


def test_rejects_cyclic_invoked_form(client):
    response = post_pdf(client, form_pdf(compress(b"/Fm Do"), cyclic=True))
    assert response.status_code == 422
    assert response.json() == {"detail": "Unreadable PDF"}


def test_invoked_form_enforces_traversal_limit(client):
    data = form_pdf(compress(b"/Fm Do"), compress(text("Form text")))
    with apply_configuration(xform_maximum_invocations_per_extraction=1):
        response = post_pdf(client, data)
    assert response.status_code == 422
    assert response.json() == {"detail": "Unreadable PDF"}


def test_rejects_excessively_deep_invoked_form_chain(client):
    data = form_pdf(*([compress(b"/Fm Do")] * 32), compress(text("Form text")))
    response = post_pdf(client, data)
    assert response.status_code == 422
    assert response.json() == {"detail": "Unreadable PDF"}


def test_repeated_invocation_is_not_a_cycle(client):
    data = form_pdf(compress(text("Form text")), calls=b"/Fm Do /Fm Do")
    response = post_pdf(client, data)
    assert response.status_code == 200
    assert response.json()["pages"][1] == {"page": 2, "text": "Form text\nForm text"}


def test_preserves_blank_page_with_valid_form(client):
    response = post_pdf(client, form_pdf(compress(b"q Q")))
    assert response.status_code == 200
    assert response.json()["pages"][1] == {"page": 2, "text": ""}


def test_preserves_valid_compressed_text_and_blank_page(client):
    response = post_pdf(client, pdf_bytes(
        ArrayObject([
            flate_stream(compress(b"q Q") + b"\n"),
            flate_stream(compress(text("Example")), hex_encoded=True),
        ]),
        flate_stream(compress(b"")),
    ))
    assert response.status_code == 200
    assert response.json() == {
        "page_count": 2,
        "pages": [{"page": 1, "text": "Example"}, {"page": 2, "text": ""}],
        "sections": [],
    }


def test_page_fallback_preserves_two_columns_in_content_order(client):
    data = pdf_bytes(
        text("Methods are explained here.", "Left column ends.")
        + b"\nBT /F1 10 Tf 140 170 Td (Right column starts.) Tj ET",
        text("Second page."),
    )
    response = post_pdf(client, data)
    assert response.status_code == 200
    assert response.json() == {
        "page_count": 2,
        "pages": [
            {"page": 1, "text": "Methods are explained here.\nLeft column ends.\nRight column starts."},
            {"page": 2, "text": "Second page."},
        ],
        "sections": [],
    }


def test_bookmarks_need_an_unambiguous_extracted_heading_on_the_destination_page(client):
    data = pdf_bytes(
        text("Old heading", "Repeated label", "Repeated label"),
        text("Study design", "Measure distance."),
        bookmarks=(("Study design", 1), ("Old heading", 1), ("Repeated label", 0)),
    )
    response = post_pdf(client, data)
    assert response.status_code == 200
    assert response.json()["sections"] == [
        {"title": "Study design", "start_page": 2, "text": "Study design\nMeasure distance."},
    ]


def test_malformed_bookmark_preserves_page_fallback(client):
    data = pdf_bytes(text("Study design", "Measure distance."), b"", malformed_bookmark="Study design")
    response = post_pdf(client, data)
    assert response.status_code == 200
    assert response.json() == {
        "page_count": 2,
        "pages": [{"page": 1, "text": "Study design\nMeasure distance."}, {"page": 2, "text": ""}],
        "sections": [],
    }


@pytest.mark.parametrize("data, detail", [
    (b"", "PDF must not be empty"),
    (b"Not a PDF", "Unreadable PDF"),
    (b"%PDF-1.7\nprivate malformed bytes", "Unreadable PDF"),
    (pdf_bytes(text("A"), to_unicode=b"1 beginbfchar\n<41> <D800>\nendbfchar"), "Unreadable PDF"),
    (pdf_bytes(text("text"), password="test-password"), "Encrypted PDF"),
    (pdf_bytes(text("text"), password=""), "Encrypted PDF"),
    (pdf_bytes(b"q 30 0 0 30 10 10 cm BI /W 1 /H 1 /CS /RGB /BPC 8 ID \xff\x00\x00\nEI Q"),
     "PDF contains no extractable text"),
])
def test_rejects_invalid_pdf_without_disclosing_input(client, caplog, data, detail):
    response = post_pdf(client, data)
    assert response.status_code == 422
    assert response.json() == {"detail": detail}
    assert "private malformed bytes" not in caplog.text


def test_requires_final_eof_for_incremental_revision(client, caplog):
    writer = PdfWriter(BytesIO(pdf_bytes(text("Original page"))), incremental=True)
    writer.append(BytesIO(pdf_bytes(text("Added page"))))
    data = BytesIO()
    writer.write(data)
    complete = data.getvalue()
    response = post_pdf(client, complete + b" " * 8190 + b"\r\n")
    assert response.status_code == 200
    assert response.json() == {
        "page_count": 2,
        "pages": [{"page": 1, "text": "Original page"}, {"page": 2, "text": "Added page"}],
        "sections": [],
    }

    truncated, eof, _ = complete.rpartition(b"%%EOF")
    assert eof
    for suffix in (b"", b"%%EO", b"%%EOFjunk"):
        response = post_pdf(client, truncated + suffix)
        assert response.status_code == 422
        assert response.json() == {"detail": "Unreadable PDF"}
    assert not any(record.exc_info for record in caplog.records)


def test_rejects_broken_xref_pointer_in_otherwise_readable_pdf(client, caplog):
    valid = pdf_bytes(text("Example"))
    body, _ = valid.rsplit(b"startxref\n", 1)
    response = post_pdf(client, body + b"startxref\n1\n%%EOF\n")
    assert response.status_code == 422
    assert response.json() == {"detail": "Unreadable PDF"}
    assert not any(record.exc_info for record in caplog.records)


def malformed_page_content_reference_pdf() -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(240, 200)
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject()})
    page[NameObject("/Contents")] = IndirectObject(-1, 0, writer)
    data = BytesIO()
    writer.write(data)
    payload = data.getvalue()
    wrong_offset = payload.index(b"1 0 obj")
    malformed_xref = f"\n-1 1\n{wrong_offset:010d} 00000 n \ntrailer\n".encode("ascii")
    return payload.replace(b"\ntrailer\n", malformed_xref, 1)


def test_rejects_malformed_page_content_reference_without_parser_traceback(client, caplog):
    response = post_pdf(client, malformed_page_content_reference_pdf())

    assert response.status_code == 422
    assert response.json() == {"detail": "Unreadable PDF"}
    assert not any(record.exc_info for record in caplog.records)


@pytest.mark.parametrize("files", [
    {"wrong_field": ("one.pdf", b"first", "application/pdf")},
    [("file", ("one.pdf", b"first")), ("file", ("two.pdf", b"second"))],
    [("file", ("one.pdf", b"first")), ("other", (None, "value"))],
    {"file": (None, "not a file")},
])
def test_requires_exactly_one_file_field(client, files):
    response = client.post("/pdf/extract", files=files)
    assert response.status_code == 422
    assert response.json() == {"detail": "Expected one multipart file field named file"}


@pytest.mark.parametrize("kwargs", [
    {},
    {"json": {"file": "no"}},
    {"content": b"not a form", "headers": {"Content-Type": "multipart/form-data"}},
    {"content": b"not a form", "headers": {"Content-Type": "multipart/form-data; boundary=example"}},
])
def test_rejects_missing_or_malformed_multipart(client, kwargs):
    response = client.post("/pdf/extract", **kwargs)
    assert response.status_code == 422
    assert response.json() == {"detail": "Expected one multipart file field named file"}


def test_rejects_attachment_disposition_for_readable_pdf(client):
    response = client.post(
        "/pdf/extract",
        content=(
            b'--upload\r\nContent-Disposition: attachment; name="file"; filename="paper.pdf"\r\n'
            b"Content-Type: application/pdf\r\n\r\n"
            + pdf_bytes(text("Example"))
            + b"\r\n--upload--\r\n"
        ),
        headers={"Content-Type": "multipart/form-data; boundary=upload"},
    )
    assert response.status_code == 422
    assert response.json() == {"detail": "Expected one multipart file field named file"}


def test_rejects_duplicate_dispositions_for_readable_pdf(client):
    response = client.post(
        "/pdf/extract",
        content=(
            b'--upload\r\nContent-Disposition: form-data; name="file"; filename="paper.pdf"\r\n'
            b'Content-Disposition: form-data; name="file"; filename="paper.pdf"\r\n'
            b"Content-Type: application/pdf\r\n\r\n"
            + pdf_bytes(text("Example"))
            + b"\r\n--upload--\r\n"
        ),
        headers={"Content-Type": "multipart/form-data; boundary=upload"},
    )
    assert response.status_code == 422
    assert response.json() == {"detail": "Expected one multipart file field named file"}


def test_rejects_truncated_multipart_after_readable_pdf(client):
    response = client.post(
        "/pdf/extract",
        content=(
            b'--upload\r\nContent-Disposition: form-data; name="file"; filename="paper.pdf"\r\n'
            b"Content-Type: application/pdf\r\n\r\n"
            + pdf_bytes(text("Example"))
            + b"\r\n--upload\r\n"
        ),
        headers={"Content-Type": "multipart/form-data; boundary=upload"},
    )
    assert response.status_code == 422
    assert response.json() == {"detail": "Expected one multipart file field named file"}


@pytest.mark.parametrize("name, mime, expected", [
    ("paper.txt", "application/pdf", 200),
    ("paper.PDF", None, 200),
    (".pdf", None, 200),
    ("paper.txt", None, 422),
    ("paper.pdf", "application/octet-stream", 422),
])
def test_upload_mime_and_missing_mime_fallback(client, name, mime, expected):
    mime_header = f"Content-Type: {mime}\r\n" if mime else ""
    head = f'--upload\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n{mime_header}\r\n'
    response = client.post(
        "/pdf/extract",
        content=head.encode() + pdf_bytes(text("Example")) + b"\r\n--upload--\r\n",
        headers={"Content-Type": "multipart/form-data; boundary=upload"},
    )
    assert response.status_code == expected
    if expected == 422:
        assert response.json() == {"detail": "Expected application/pdf"}


def test_upload_file_byte_limit(client):
    payload = pdf_bytes(text("Example"))
    startxref = payload.rindex(b"startxref")
    before, after = payload[:startxref], payload[startxref:]
    padded = before + b"\n" * (20_971_520 - len(payload)) + after
    assert post_pdf(client, padded).status_code == 200
    oversized = post_pdf(client, padded + b"\n")
    assert oversized.status_code == 422
    assert oversized.json() == {"detail": "PDF must be at most 20 MiB"}


def test_upload_bounds_chunked_multipart_before_extraction():
    async def body():
        yield b'--upload\r\nContent-Disposition: form-data; name="file"; filename="test.pdf"\r\n\r\n'
        for _ in range(21):
            yield b"a" * (1024 * 1024)
        raise AssertionError("Must stop reading oversized request")

    async def post_chunked():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            return await client.post(
                "/pdf/extract", content=body(), headers={"Content-Type": "multipart/form-data; boundary=upload"},
            )

    response = asyncio.run(post_chunked())
    assert response.status_code == 422
    assert response.json() == {"detail": "PDF must be at most 20 MiB"}


def test_extract_openapi(client):
    route = client.get("/openapi.json").json()["paths"]["/pdf/extract"]["post"]
    multipart = route["requestBody"]["content"]["multipart/form-data"]
    assert multipart["schema"]["required"] == ["file"]
    assert multipart["schema"]["properties"]["file"]["format"] == "binary"
    assert route["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/PdfExtractResponse",
    }
