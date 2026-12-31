"""Prepare disposable JPEG metadata controls from the local synthetic fixture."""

from hashlib import sha256
from pathlib import Path
from struct import pack, unpack_from

share = Path(__file__).resolve().parent / "share"
if not __debug__:
    raise SystemExit("Run without -O so fixture validation stays enabled")
if not (share / "control").is_dir():
    raise SystemExit("Run Linux.command or Start.command in a private copy first")
image = (share / "updated/pyimgtag-interop-embedded.jpg").read_bytes()
# Only handle the single Photoshop IPTC resource produced by this fixture.
start = image.index(b"Photoshop 3.0\0") - 4
assert image[start : start + 2] == b"\xff\xed"
length = unpack_from(">H", image, start + 2)[0]
end = start + 2 + length
size = image.index(b"8BIM\x04\x04\0\0", start, end) + 8
iptc = image[size + 4 : end]
assert len(iptc) == unpack_from(">I", image, size)[0] and len(iptc) % 2 == 0
city = "Óbidos".encode()
subject = b"\x1c\x02\x19" + pack(">H", len(city)) + city
assert subject not in iptc and iptc.count(b"\x1c\x02\x19") == 6
pos = iptc.index(b"\x1c\x02\x78")
iptc = iptc[:pos] + subject + iptc[pos:]
added = (
    image[: start + 2]
    + pack(">H", length + len(subject))
    + image[start + 4 : size]
    + pack(">I", len(iptc))
    + iptc
    + image[end:]
)
no_iptc = image[:start] + image[end:]
# Recreate the previous six-subject control without shipping any photos.
# Whitespace in the RDF bag keeps the APP1 length and other fields unchanged.
city_element = b"<rdf:li>" + city + b"</rdf:li>"
assert image.count(city_element) == 1
assert city_element in image[image.index(b"<dc:subject>") : image.index(b"</dc:subject>")]
baseline = image.replace(city_element, b" " * len(city_element))
(share / "control/baseline.jpg").write_bytes(baseline)
for name, data in [("matched-iptc", added), ("no-iptc", no_iptc)]:
    assert (
        data[data.index(b"http://ns.adobe.com/xap/1.0/") :]
        == image[image.index(b"http://ns.adobe.com/xap/1.0/") :]
    )
    (share / f"control/{name}.jpg").write_bytes(data)
(share / "control/input.sha256").write_text(
    sha256(image).hexdigest() + "  pyimgtag-interop-embedded.jpg\n"
)
