"""Turning what a camera driver sends into what Alpaca sends, and compressing it on the way out."""

import ctypes
import ctypes.util
import os
import struct
import zlib
from array import array
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
CHUNK = 1 << 20


def _load(path):
    try:
        return ctypes.CDLL(path) if path else None
    except OSError:
        return None


_turn = _load(os.path.join(HERE, "_pixels.so"))
if _turn:
    _turn.cosmostro_turn16.argtypes = [ctypes.c_void_p, ctypes.c_void_p] + [ctypes.c_int] * 5 + [ctypes.c_uint16]
    _turn.cosmostro_turn8.argtypes = [ctypes.c_void_p, ctypes.c_void_p] + [ctypes.c_int] * 4
_cfitsio = None


class Image:
    """pixels are ready to send: unsigned, little-endian, [x][y][plane]."""

    def __init__(self, width, height, planes, depth, pixels):
        self.width, self.height, self.planes, self.depth, self.pixels = width, height, planes, depth, pixels

    def header(self, client: int, server: int) -> bytes:
        # version, error, ids, data offset, element type Int32, sent as, rank, dimensions
        return struct.pack("<iiIIiiiiiii", 1, 0, client & 0xFFFFFFFF, server & 0xFFFFFFFF, 44, 2,
                           8 if self.depth == 2 else 6, 3 if self.planes > 1 else 2,
                           self.width, self.height, self.planes if self.planes > 1 else 0)

    def as_lists(self):
        values = array("H" if self.depth == 2 else "B", bytes(self.pixels))
        step = self.height * self.planes
        columns = (values[i:i + step] for i in range(0, len(values), step))
        if self.planes == 1:
            return [c.tolist() for c in columns]
        return [[c[i:i + self.planes].tolist() for i in range(0, step, self.planes)] for c in columns]


def _fits_header(data):
    cards, offset = {}, 0
    while True:
        block = data[offset:offset + 2880]
        if len(block) < 2880:
            raise ValueError("not a FITS image")
        offset += 2880
        for i in range(0, 2880, 80):
            card = block[i:i + 80].decode("ascii", "replace")
            key = card[:8].strip()
            if key == "END":
                return cards, offset
            if card[8:10] == "= ":
                value = card[10:].strip()
                value = value[1:value.find("'", 1)].strip() if value.startswith("'") else value.split("/")[0].strip()
                cards[key] = value


def decode(data, form: str, size: int) -> Image:
    """A FITS image as INDI delivers it: plain, zlib compressed (.z) or fpack compressed (.fz)."""
    if form.endswith(".z"):
        data = zlib.decompressobj().decompress(data, size)
        form = form[:-2]
    if form.endswith(".fz"):
        return _unpack(data)
    if "fit" not in form:
        raise ValueError(f"the camera sends {form}; only FITS can be passed on")
    cards, offset = _fits_header(data)
    axes = int(cards.get("NAXIS", 0))
    if axes not in (2, 3):
        return _unpack(data)
    width, height = int(cards["NAXIS1"]), int(cards["NAXIS2"])
    planes = int(cards.get("NAXIS3", 1)) if axes == 3 else 1
    if int(cards["BITPIX"]) not in (8, 16):
        raise ValueError("only 8 and 16 bit images are supported")
    depth = int(cards["BITPIX"]) // 8
    length = width * height * planes * depth
    with memoryview(data) as whole, whole[offset:offset + length] as source:
        if len(source) != length:
            raise ValueError("the image is cut short")
        flip = cards.get("ROWORDER", "TOP-DOWN").upper() == "BOTTOM-UP"
        # FITS is big-endian, and keeps unsigned 16 bit as signed with an offset of 32768.
        offset16 = depth == 2 and float(cards.get("BZERO", 0)) == 32768
        return turn(source, width, height, planes, depth, flip, True, offset16)


def turn(source, width, height, planes, depth, flip, big_endian, offset16) -> Image:
    pixels = bytearray(len(source))
    if _turn:
        # A writable view lends ctypes its address; a read-only one (shared memory) is copied first.
        keep = (ctypes.c_char * len(source)).from_buffer(bytearray(source) if source.readonly else source)
        to = (ctypes.c_char * len(pixels)).from_buffer(pixels)
        if depth == 2:
            _turn.cosmostro_turn16(keep, to, width, height, planes, flip, big_endian, 0x8000 if offset16 else 0)
        else:
            _turn.cosmostro_turn8(keep, to, width, height, planes, flip)
        del keep, to
        return Image(width, height, planes, depth, pixels)
    values = array("H" if depth == 2 else "B")
    values.frombytes(source)
    if depth == 2 and big_endian:
        values.byteswap()
    if offset16:
        raw = bytearray(values.tobytes())
        raw[1::2] = raw[1::2].translate(bytes(i ^ 0x80 for i in range(256)))
        values = array("H", bytes(raw))
    out = array(values.typecode, bytes(len(pixels)))
    for p in range(planes):
        for x in range(width):
            column = values[p * width * height + x:(p + 1) * width * height:width]
            if flip:
                column.reverse()
            out[x * height * planes + p:(x + 1) * height * planes:planes] = column
    return Image(width, height, planes, depth, bytearray(out.tobytes()))


def _unpack(data) -> Image:
    """Driver compression (fpack): cfitsio unpacks it."""
    global _cfitsio
    if _cfitsio is None:
        _cfitsio = _load(ctypes.util.find_library("cfitsio")) or _load("libcfitsio.so.10")
    lib = _cfitsio
    if not lib:
        raise ValueError("cfitsio is needed for compressed images")
    raw = ctypes.create_string_buffer(bytes(data), len(data))
    memory, length = ctypes.c_void_p(ctypes.addressof(raw)), ctypes.c_size_t(len(data))
    handle, status = ctypes.c_void_p(), ctypes.c_int(0)
    check = ctypes.byref(status)
    lib.ffomem(ctypes.byref(handle), b"image", 0, ctypes.byref(memory), ctypes.byref(length),
               ctypes.c_size_t(0), None, check)
    try:
        axes, kind = ctypes.c_int(), ctypes.c_int()
        lib.ffgidm(handle, ctypes.byref(axes), check)
        if axes.value == 0:
            lib.ffmahd(handle, 2, None, check)
            lib.ffgidm(handle, ctypes.byref(axes), check)
        shape = (ctypes.c_long * 3)(1, 1, 1)
        lib.ffgisz(handle, 3, shape, check)
        lib.ffgidt(handle, ctypes.byref(kind), check)
        if status.value or axes.value not in (2, 3) or kind.value not in (8, 16):
            raise ValueError(f"unreadable compressed image (cfitsio status {status.value})")
        width, height, planes = shape[0], shape[1], shape[2] if axes.value == 3 else 1
        depth = kind.value // 8
        out = ctypes.create_string_buffer(width * height * planes * depth)
        # 20: unsigned short, 11: byte
        lib.ffgpv(handle, 20 if depth == 2 else 11, ctypes.c_longlong(1),
                  ctypes.c_longlong(width * height * planes), None, out, None, check)
        if status.value:
            raise ValueError(f"unreadable compressed image (cfitsio status {status.value})")
        order = ctypes.create_string_buffer(80)
        missing = ctypes.c_int(0)
        lib.ffgky(handle, 16, b"ROWORDER", order, None, ctypes.byref(missing))
        flip = order.value.strip().upper() == b"BOTTOM-UP"
        return turn(memoryview(out).cast("B"), width, height, planes, depth, flip, False, False)
    finally:
        closing = ctypes.c_int(0)
        if handle:
            lib.ffclos(handle, ctypes.byref(closing))


_workers = ThreadPoolExecutor(max_workers=os.cpu_count() or 4)


def _deflate(piece, last):
    z = zlib.compressobj(1, zlib.DEFLATED, -15, 8, zlib.Z_RLE)
    return z.compress(piece) + z.flush(zlib.Z_FINISH if last else zlib.Z_SYNC_FLUSH)


def gzip_stream(parts):
    """One ordinary gzip stream, its pieces compressed on all cores and yielded as they are ready."""
    pieces = [memoryview(p)[i:i + CHUNK] for p in parts for i in range(0, len(p), CHUNK)]
    yield b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x04\x03"
    jobs = [_workers.submit(_deflate, piece, i == len(pieces) - 1) for i, piece in enumerate(pieces)]
    crc, length = 0, 0
    for piece, job in zip(pieces, jobs):
        crc, length = zlib.crc32(piece, crc), length + len(piece)
        yield job.result()
    yield struct.pack("<II", crc, length & 0xFFFFFFFF)
