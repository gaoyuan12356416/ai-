"""Bounded gzip encoding for the database following the original manifest frame."""
import gzip
import hashlib
import tempfile
import zlib
from contextlib import contextmanager

CHUNK = 1024 * 1024
MAX_RAW = 1536 * CHUNK
MAX_WIRE = 511 * CHUNK


def sha_file(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(CHUNK), b''):
            digest.update(block)
    return digest.hexdigest()


@contextmanager
def pack(path, folder):
    if path.stat().st_size > MAX_RAW:
        raise ValueError('snapshot_too_large')
    with tempfile.TemporaryFile(dir=folder) as wire:
        digest = hashlib.sha256()
        with path.open('rb') as source, gzip.GzipFile(fileobj=wire, mode='wb', compresslevel=1, mtime=0) as output:
            for data in iter(lambda: source.read(CHUNK), b''):
                digest.update(data)
                output.write(data)
                if wire.tell() > MAX_WIRE:
                    raise ValueError('compressed_snapshot_too_large')
        length = wire.tell()
        if length > MAX_WIRE:
            raise ValueError('compressed_snapshot_too_large')
        wire.seek(0)
        yield wire, length, digest.hexdigest()


def unpack(stream, remaining, codec):
    if codec not in ('identity','gzip'):
        raise ValueError('unknown_snapshot_encoding')
    decoder = zlib.decompressobj(16+zlib.MAX_WBITS) if codec == 'gzip' else None
    total = 0
    while remaining:
        buf = stream.read(min(CHUNK, remaining))
        if not buf:
            raise ValueError('truncated_snapshot')
        remaining -= len(buf)
        while buf:
            if decoder:
                block = decoder.decompress(buf, CHUNK)
                if decoder.unused_data:
                    raise ValueError('snapshot_trailing_data')
                buf = decoder.unconsumed_tail
            else:
                block, buf = buf, b''
            total += len(block)
            if total > MAX_RAW:
                raise ValueError('snapshot_too_large')
            if block:
                yield block
    if decoder and not decoder.eof:
        raise ValueError('truncated_gzip_snapshot')
