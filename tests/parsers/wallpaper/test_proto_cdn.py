"""Offline tests for Steam protobuf codec and CDN chunk decryption."""

from __future__ import annotations

import base64
import io
import lzma
import struct
import sys
import zipfile
import zlib
from unittest.mock import AsyncMock, MagicMock

import pytest

from data.plugins.astrbot_plugin_parser.core.parsers.wallpaper.proto import (
    EMSG_CLIENT_LOGON,
    MANIFEST_EOF_MAGIC,
    MANIFEST_METADATA_MAGIC,
    MANIFEST_PAYLOAD_MAGIC,
    ManifestChunk,
    ProtoHeader,
    SteamCDNServer,
    decode_get_depot_decryption_key_response,
    encode_bytes_field,
    encode_client_logon,
    encode_fixed32_field,
    encode_string_field,
    encode_varint_field,
    pack_proto_packet,
    parse_depot_manifest,
    unpack_proto_packet,
)
from data.plugins.astrbot_plugin_parser.core.parsers.wallpaper.steam_cdn import (
    SteamDownloadError,
    SteamWorkshopCMClient,
    decompress_vzstd,
    decrypt_manifest_filename,
    process_depot_chunk,
    steam_symmetric_decrypt,
)


def _encrypt_steam(payload: bytes, key: bytes, iv: bytes = b"\x01" * 16) -> bytes:
    from cryptography.hazmat.primitives import padding as crypto_padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    ecb = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    enc_iv = ecb.update(iv) + ecb.finalize()
    padder = crypto_padding.PKCS7(128).padder()
    padded = padder.update(payload) + padder.finalize()
    cbc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    return enc_iv + cbc.update(padded) + cbc.finalize()


def test_proto_packet_roundtrip():
    hdr = ProtoHeader(steamid=76561198000000001, client_sessionid=42, jobid_source=9)
    body = encode_client_logon(
        account_name="alice", access_token="jwt.token.val", machine_id=b"\x02" * 20
    )
    packed = pack_proto_packet(EMSG_CLIENT_LOGON, hdr, body)
    emsg, is_proto, out_hdr, out_body = unpack_proto_packet(packed)
    assert emsg == EMSG_CLIENT_LOGON
    assert is_proto is True
    assert out_hdr.steamid == 76561198000000001
    assert out_hdr.client_sessionid == 42
    assert out_hdr.jobid_source == 9
    assert out_body == body


def test_decode_depot_key_response():
    key = b"\x05" * 32
    raw = (
        encode_varint_field(1, 1)
        + encode_varint_field(2, 431960)
        + encode_bytes_field(3, key)
    )
    eresult, depot_id, out_key = decode_get_depot_decryption_key_response(raw)
    assert (eresult, depot_id, out_key) == (1, 431960, key)


def test_missing_optional_crypto_and_zstd_errors(monkeypatch):
    monkeypatch.setitem(sys.modules, "cryptography.hazmat.primitives", None)
    with pytest.raises(SteamDownloadError, match="cryptography"):
        steam_symmetric_decrypt(b"\x00" * 32, b"K" * 32)

    monkeypatch.setitem(sys.modules, "zstandard", None)
    fake_vzstd = (
        struct.pack("<II", 0x615A5356, 0)
        + b"\x00\x00"
        + struct.pack("<IIi", 0, 16, 0)[:12]
        + b"zsv"
    )
    with pytest.raises(SteamDownloadError, match="zstandard"):
        decompress_vzstd(fake_vzstd)


def test_parse_depot_manifest_and_decrypt_filename():
    pytest.importorskip("cryptography")
    key = b"K" * 32
    enc_name = base64.b64encode(_encrypt_steam(b"materials\\bg.tex\x00", key)).decode()
    chunk_msg = (
        encode_bytes_field(1, b"\xaa" * 20)
        + encode_fixed32_field(2, 0x12345678)
        + encode_varint_field(3, 0)
        + encode_varint_field(4, 100)
        + encode_varint_field(5, 50)
    )
    file_msg = (
        encode_string_field(1, enc_name)
        + encode_varint_field(2, 100)
        + encode_varint_field(3, 0)
        + encode_bytes_field(6, chunk_msg)
    )
    payload_sec = encode_bytes_field(1, file_msg)
    meta_sec = (
        encode_varint_field(1, 431960)
        + encode_varint_field(2, 999)
        + encode_varint_field(4, 1)
        + encode_varint_field(5, 100)
    )
    raw = b"".join(
        (
            struct.pack("<II", MANIFEST_PAYLOAD_MAGIC, len(payload_sec)),
            payload_sec,
            struct.pack("<II", MANIFEST_METADATA_MAGIC, len(meta_sec)),
            meta_sec,
            struct.pack("<I", MANIFEST_EOF_MAGIC),
        )
    )
    manifest = parse_depot_manifest(raw)
    assert manifest.depot_id == 431960
    assert manifest.gid_manifest == 999
    assert manifest.filenames_encrypted is True
    assert decrypt_manifest_filename(manifest.files[0].filename, key) == "materials/bg.tex"


def test_process_depot_chunk_vzip():
    pytest.importorskip("cryptography")
    key = b"D" * 32
    plain = b"Wallpaper Engine chunk payload! " * 8
    crc = zlib.adler32(plain, 0) & 0xFFFFFFFF
    chunk = ManifestChunk(
        sha=b"\x01" * 20, crc=crc, offset=0, cb_original=len(plain), cb_compressed=0
    )

    alone = lzma.compress(plain, format=lzma.FORMAT_ALONE)
    props, comp = alone[:5], alone[13:]
    vzip = (
        struct.pack("<HBI", 0x5A56, ord("a"), 0)
        + props
        + comp
        + struct.pack("<IIH", zlib.crc32(plain), len(plain), 0x767A)
    )
    assert process_depot_chunk(chunk, _encrypt_steam(vzip, key), key) == plain

    bad_chunk = ManifestChunk(
        sha=b"\x01" * 20, crc=crc ^ 1, offset=0, cb_original=len(plain), cb_compressed=0
    )
    with pytest.raises(SteamDownloadError, match="Adler32"):
        process_depot_chunk(bad_chunk, _encrypt_steam(vzip, key), key)


def test_process_depot_chunk_vzstd():
    pytest.importorskip("cryptography")
    zstandard = pytest.importorskip("zstandard")
    key = b"D" * 32
    plain = b"Wallpaper Engine zstd payload!! " * 8
    crc = zlib.adler32(plain, 0) & 0xFFFFFFFF
    chunk = ManifestChunk(
        sha=b"\x02" * 20, crc=crc, offset=0, cb_original=len(plain), cb_compressed=0
    )
    zcomp = zstandard.ZstdCompressor().compress(plain)
    crc32 = zlib.crc32(plain) & 0xFFFFFFFF
    vzstd = (
        struct.pack("<II", 0x615A5356, crc32)
        + zcomp
        + struct.pack("<IIi", crc32, len(plain), 0)[:12]
        + b"zsv"
    )
    assert process_depot_chunk(chunk, _encrypt_steam(vzstd, key), key) == plain


@pytest.mark.asyncio
async def test_cm_depot_key_cache_and_streaming_chunk_retry(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    key = b"Z" * 32
    cache: dict[tuple[int, int], bytes] = {(431960, 431960): key}
    cm = SteamWorkshopCMClient(
        account_name="alice", refresh_token="a.b.c", depot_key_cache=cache
    )
    cm._send_job = AsyncMock(side_effect=AssertionError("Should hit depot key cache"))
    assert await cm.get_depot_key(431960, 431960) == key

    part0 = b"AAAA" * 10
    part1 = b"BBBB" * 10
    sha0 = b"\x11" * 20
    sha1 = b"\x22" * 20

    def _make_vzip_enc(raw_bytes: bytes) -> bytes:
        alone = lzma.compress(raw_bytes, format=lzma.FORMAT_ALONE)
        vzip = (
            struct.pack("<HBI", 0x5A56, ord("a"), 0)
            + alone[:5]
            + alone[13:]
            + struct.pack("<IIH", zlib.crc32(raw_bytes), len(raw_bytes), 0x767A)
        )
        return _encrypt_steam(vzip, key)

    enc0 = _make_vzip_enc(part0)
    enc1 = _make_vzip_enc(part1)

    c0 = (
        encode_bytes_field(1, sha0)
        + encode_fixed32_field(2, zlib.adler32(part0, 0) & 0xFFFFFFFF)
        + encode_varint_field(3, 0)
        + encode_varint_field(4, len(part0))
        + encode_varint_field(5, len(enc0))
    )
    c1 = (
        encode_bytes_field(1, sha1)
        + encode_fixed32_field(2, zlib.adler32(part1, 0) & 0xFFFFFFFF)
        + encode_varint_field(3, len(part0))
        + encode_varint_field(4, len(part1))
        + encode_varint_field(5, len(enc1))
    )
    file_msg = (
        encode_string_field(1, "video.mp4")
        + encode_varint_field(2, len(part0) + len(part1))
        + encode_varint_field(3, 0)
        + encode_bytes_field(6, c1)  # intentionally reversed order
        + encode_bytes_field(6, c0)
    )
    payload_sec = encode_bytes_field(1, file_msg)
    meta_sec = (
        encode_varint_field(1, 431960)
        + encode_varint_field(2, 100)
        + encode_varint_field(4, 0)
        + encode_varint_field(5, len(part0) + len(part1))
    )
    manifest_raw = b"".join(
        (
            struct.pack("<II", MANIFEST_PAYLOAD_MAGIC, len(payload_sec)),
            payload_sec,
            struct.pack("<II", MANIFEST_METADATA_MAGIC, len(meta_sec)),
            meta_sec,
            struct.pack("<I", MANIFEST_EOF_MAGIC),
        )
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("z", manifest_raw)
    manifest_zip = buf.getvalue()

    servers = [
        SteamCDNServer(
            "SteamCache", "cdn1.steamcontent.com", "cdn1.steamcontent.com", "mandatory"
        ),
        SteamCDNServer(
            "SteamCache", "cdn2.steamcontent.com", "cdn2.steamcontent.com", "mandatory"
        ),
    ]
    cm.get_cdn_servers = AsyncMock(return_value=servers)
    cm.get_manifest_request_code = AsyncMock(return_value=777)

    chunk0_calls = 0

    def _fake_get(url: str, **kwargs):
        nonlocal chunk0_calls
        resp = MagicMock()
        resp.__aenter__ = AsyncMock(return_value=resp)
        resp.__aexit__ = AsyncMock(return_value=None)
        if "/manifest/" in url:
            resp.status = 200
            resp.read = AsyncMock(return_value=manifest_zip)
        elif sha0.hex() in url:
            chunk0_calls += 1
            if chunk0_calls == 1:
                resp.status = 502  # force retry + failover to cdn2
                resp.read = AsyncMock(return_value=b"bad gateway")
            else:
                assert "cdn2.steamcontent.com" in url
                resp.status = 200
                resp.read = AsyncMock(return_value=enc0)
        elif sha1.hex() in url:
            resp.status = 200
            resp.read = AsyncMock(return_value=enc1)
        else:
            resp.status = 404
            resp.read = AsyncMock(return_value=b"")
        return resp

    mock_session = MagicMock()
    mock_session.get.side_effect = _fake_get
    cm._session = mock_session
    monkeypatch.setattr(
        "data.plugins.astrbot_plugin_parser.core.parsers.wallpaper.steam_cdn.CHUNK_RETRY_DELAY",
        0.0,
    )

    written = await cm.download_workshop_manifest(
        app_id=431960,
        depot_id=431960,
        manifest_id=100,
        out_dir=tmp_path / "dl",
        max_bytes=1024 * 1024,
    )
    assert len(written) == 1
    assert written[0].read_bytes() == part0 + part1
    assert chunk0_calls == 2
