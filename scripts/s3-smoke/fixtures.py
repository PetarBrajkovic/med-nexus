PAGE_TEXT = {
    1: "The fictional Cedar Trail survey counted wooden trail markers.",
    3: "The fictional Cedar Trail survey recorded exactly 37 blue trail markers.",
}
QUESTION = "How many blue trail markers did the fictional Cedar Trail survey record?"
PDF_NAME = "cedar-trail-survey.pdf"


def stream(data, attributes=b""):
    return (b"<< /Length %d " % len(data) + attributes + b" >>\nstream\n"
            + data + b"\nendstream")


def pdf_bytes(*, image_only=False):
    pages = range(1, 2 if image_only else 4)
    kids = b" ".join(b"%d 0 R" % (4 + 2 * i) for i in range(len(pages)))
    resource, use = (b"/XObject", b"/Im") if image_only else (b"/Font", b"/F")
    shared = (stream(b"\x00\xff\xff\x00", b"/Type /XObject /Subtype /Image /Width 2 /Height 2 "
                     b"/ColorSpace /DeviceGray /BitsPerComponent 8") if image_only
              else b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>",
               b"<< /Type /Pages /Count %d /Kids [" % len(pages) + kids + b"] >>", shared]
    for page in pages:
        page_object = (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << "
                       + resource + b" << " + use + b" 3 0 R >> >> /Contents %d 0 R >>"
                       % (len(objects) + 2))
        text = PAGE_TEXT.get(page)
        content = b""
        if image_only:
            content = b"q 300 0 0 300 72 400 cm /Im Do Q"
        elif text:
            content = b"BT /F 12 Tf 72 700 Td (" + text.encode("ascii") + b") Tj ET"
        objects.extend((page_object, stream(content)))

    data = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(b"%d 0 obj\n" % number + obj + b"\nendobj\n")
    xref = len(data)
    data.extend(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    for offset in offsets:
        data.extend(b"%010d 00000 n \n" % offset)
    data.extend(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
                % (len(objects) + 1, xref))
    return bytes(data)
