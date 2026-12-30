"""Minimal pure-Python protobuf wire codec and Steam message structures."""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

# Steam EMsg identifiers (with PROTO_MASK = 0x80000000 when serialized on wire)
PROTO_MASK = 0x80000000
EMSG_MULTI = 1
EMSG_SERVICE_METHOD = 146
EMSG_SERVICE_METHOD_RESPONSE = 147
EMSG_SERVICE_METHOD_CALL_FROM_CLIENT = 151
EMSG_CLIENT_HEARTBEAT = 703
EMSG_CLIENT_LOGON_RESPONSE = 751
EMSG_CLIENT_GET_DEPOT_DECRYPTION_KEY = 5438
EMSG_CLIENT_GET_DEPOT_DECRYPTION_KEY_RESPONSE = 5439
EMSG_CLIENT_LOGON = 5514
EMSG_CLIENT_HELLO = 9805

STEAM_PROTOCOL_VERSION = 65581
STEAM_CLIENT_PACKAGE_VERSION = 1771
STEAM_OS_WINDOWS_10 = 16
STEAM_INDIVIDUAL_DESKTOP_BASE = (1 << 56) | (1 << 52) | (1 << 32)
ERESULT_OK = 1

# Depot manifest section magics
MANIFEST_PAYLOAD_MAGIC = 0x71F617D0
MANIFEST_METADATA_MAGIC = 0x1F4812BE
MANIFEST_SIGNATURE_MAGIC = 0x1B81B817
MANIFEST_EOF_MAGIC = 0x32C415AB
DEPOT_FILE_FLAG_DIRECTORY = 64


class ProtobufError(ValueError):
    """Raised when a protobuf payload is truncated or malformed."""


def _encode_varint(value: int) -> bytes:
    if value < 0:
        value &= (1 << 64) - 1
    out = bytearray()
    while value >= 0x80:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value)
    return bytes(out)


def _decode_varint(buf: memoryview | bytes, pos: int) -> tuple[int, int]:
    shift = 0
    result = 0
    length = len(buf)
    while True:
        if pos >= length:
            raise ProtobufError("Truncated varint")
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            return result, pos
        shift += 7
        if shift >= 70:
            raise ProtobufError("Varint overflow")


def encode_varint_field(field_no: int, value: int) -> bytes:
    return _encode_varint((field_no << 3) | 0) + _encode_varint(value)


def encode_fixed64_field(field_no: int, value: int) -> bytes:
    return _encode_varint((field_no << 3) | 1) + struct.pack("<Q", value & ((1 << 64) - 1))


def encode_fixed32_field(field_no: int, value: int) -> bytes:
    return _encode_varint((field_no << 3) | 5) + struct.pack("<I", value & 0xFFFFFFFF)


def encode_bytes_field(field_no: int, value: bytes) -> bytes:
    return _encode_varint((field_no << 3) | 2) + _encode_varint(len(value)) + value


def encode_string_field(field_no: int, value: str) -> bytes:
    return encode_bytes_field(field_no, value.encode("utf-8"))


def decode_fields(data: bytes) -> dict[int, list[tuple[int, int | bytes]]]:
    """Decode a protobuf message into {field_number: [(wire_type, value), ...]}."""
    view = memoryview(data)
    pos = 0
    end = len(view)
    fields: dict[int, list[tuple[int, int | bytes]]] = {}
    while pos < end:
        tag, pos = _decode_varint(view, pos)
        field_no = tag >> 3
        wire_type = tag & 0x07
        if field_no == 0:
            raise ProtobufError("Invalid field number 0")
        if wire_type == 0:
            val, pos = _decode_varint(view, pos)
            value: int | bytes = val
        elif wire_type == 1:
            if pos + 8 > end:
                raise ProtobufError("Truncated fixed64 field")
            value = struct.unpack_from("<Q", view, pos)[0]
            pos += 8
        elif wire_type == 2:
            length, pos = _decode_varint(view, pos)
            if pos + length > end:
                raise ProtobufError("Truncated length-delimited field")
            value = bytes(view[pos : pos + length])
            pos += length
        elif wire_type == 5:
            if pos + 4 > end:
                raise ProtobufError("Truncated fixed32 field")
            value = struct.unpack_from("<I", view, pos)[0]
            pos += 4
        else:
            raise ProtobufError(f"Unsupported protobuf wire type {wire_type}")
        fields.setdefault(field_no, []).append((wire_type, value))
    return fields


def _get_int(fields: dict[int, list[tuple[int, int | bytes]]], num: int, default: int = 0) -> int:
    items = fields.get(num)
    if not items:
        return default
    _, val = items[-1]
    return int(val) if isinstance(val, int) else default


def _get_signed_int(
    fields: dict[int, list[tuple[int, int | bytes]]], num: int, default: int = 0
) -> int:
    raw = _get_int(fields, num, default)
    if raw >= (1 << 63):
        return raw - (1 << 64)
    return raw


def _get_bytes(fields: dict[int, list[tuple[int, int | bytes]]], num: int, default: bytes = b"") -> bytes:
    items = fields.get(num)
    if not items:
        return default
    _, val = items[-1]
    return val if isinstance(val, bytes) else default


def _get_str(fields: dict[int, list[tuple[int, int | bytes]]], num: int, default: str = "") -> str:
    raw = _get_bytes(fields, num, b"")
    if not raw:
        return default
    return raw.decode("utf-8", errors="replace")


@dataclass(slots=True)
class ProtoHeader:
    steamid: int = 0
    client_sessionid: int = 0
    jobid_source: int = (1 << 64) - 1
    jobid_target: int = (1 << 64) - 1
    target_job_name: str = ""
    eresult: int = 2
    error_message: str = ""

    def encode(self) -> bytes:
        parts: list[bytes] = []
        if self.steamid:
            parts.append(encode_fixed64_field(1, self.steamid))
        if self.client_sessionid:
            parts.append(encode_varint_field(2, self.client_sessionid))
        if self.jobid_source != (1 << 64) - 1:
            parts.append(encode_fixed64_field(10, self.jobid_source))
        if self.jobid_target != (1 << 64) - 1:
            parts.append(encode_fixed64_field(11, self.jobid_target))
        if self.target_job_name:
            parts.append(encode_string_field(12, self.target_job_name))
        return b"".join(parts)

    @classmethod
    def decode(cls, data: bytes) -> ProtoHeader:
        f = decode_fields(data)
        return cls(
            steamid=_get_int(f, 1),
            client_sessionid=_get_signed_int(f, 2),
            jobid_source=_get_int(f, 10, (1 << 64) - 1),
            jobid_target=_get_int(f, 11, (1 << 64) - 1),
            target_job_name=_get_str(f, 12),
            eresult=_get_signed_int(f, 13, 2),
            error_message=_get_str(f, 14),
        )


def pack_proto_packet(emsg: int, header: ProtoHeader, body: bytes) -> bytes:
    header_bytes = header.encode()
    return struct.pack("<II", emsg | PROTO_MASK, len(header_bytes)) + header_bytes + body


def unpack_proto_packet(data: bytes) -> tuple[int, bool, ProtoHeader, bytes]:
    """Return (emsg, is_proto, header, body)."""
    if len(data) < 4:
        raise ProtobufError("Packet shorter than 4 bytes")
    raw_emsg = struct.unpack_from("<I", data, 0)[0]
    is_proto = bool(raw_emsg & PROTO_MASK)
    emsg = raw_emsg & ~PROTO_MASK
    if not is_proto:
        return emsg, False, ProtoHeader(), data[4:]
    if len(data) < 8:
        raise ProtobufError("Proto packet missing header length")
    hdr_len = struct.unpack_from("<I", data, 4)[0]
    if 8 + hdr_len > len(data):
        raise ProtobufError("Proto packet header truncated")
    header = ProtoHeader.decode(data[8 : 8 + hdr_len])
    return emsg, True, header, data[8 + hdr_len :]


def encode_client_hello() -> bytes:
    return encode_varint_field(1, STEAM_PROTOCOL_VERSION)


def encode_client_logon(
    *,
    account_name: str,
    access_token: str,
    machine_id: bytes,
    cell_id: int = 0,
    machine_name: str = "AstrBot",
) -> bytes:
    return b"".join(
        (
            encode_varint_field(1, STEAM_PROTOCOL_VERSION),
            encode_varint_field(3, cell_id),
            encode_varint_field(5, STEAM_CLIENT_PACKAGE_VERSION),
            encode_string_field(6, "english"),
            encode_varint_field(7, STEAM_OS_WINDOWS_10),
            encode_varint_field(8, 1),  # should_remember_password
            encode_bytes_field(30, machine_id),
            encode_string_field(50, account_name),
            encode_string_field(96, machine_name),
            encode_varint_field(102, 1),  # supports_rate_limit_response
            encode_string_field(108, access_token),
        )
    )


def decode_logon_response(data: bytes) -> tuple[int, int, int]:
    """Return (eresult, heartbeat_seconds, cell_id)."""
    f = decode_fields(data)
    return (
        _get_signed_int(f, 1, 2),
        _get_signed_int(f, 3, 9),
        _get_int(f, 7, 0),
    )


def decode_multi(data: bytes) -> tuple[int, bytes]:
    """Return (size_unzipped, message_body)."""
    f = decode_fields(data)
    return _get_int(f, 1, 0), _get_bytes(f, 2)


def encode_get_depot_decryption_key(depot_id: int, app_id: int) -> bytes:
    return encode_varint_field(1, depot_id) + encode_varint_field(2, app_id)


def decode_get_depot_decryption_key_response(data: bytes) -> tuple[int, int, bytes]:
    """Return (eresult, depot_id, key)."""
    f = decode_fields(data)
    return _get_signed_int(f, 1, 2), _get_int(f, 2), _get_bytes(f, 3)


def encode_get_servers_for_steampipe(cell_id: int = 0, max_servers: int = 20) -> bytes:
    return encode_varint_field(1, cell_id) + encode_varint_field(2, max_servers)


@dataclass(slots=True)
class SteamCDNServer:
    server_type: str
    host: str
    vhost: str
    https_support: str = ""
    use_as_proxy: bool = False
    proxy_path_template: str = ""
    allowed_app_ids: tuple[int, ...] = ()


def decode_servers_for_steampipe_response(data: bytes) -> list[SteamCDNServer]:
    f = decode_fields(data)
    servers: list[SteamCDNServer] = []
    for _, raw in f.get(1, ()):
        if not isinstance(raw, bytes):
            continue
        sf = decode_fields(raw)
        allowed = tuple(
            v for _, v in sf.get(13, ()) if isinstance(v, int)
        )
        host = _get_str(sf, 8)
        vhost = _get_str(sf, 9) or host
        if not vhost:
            continue
        servers.append(
            SteamCDNServer(
                server_type=_get_str(sf, 1),
                host=host,
                vhost=vhost,
                use_as_proxy=bool(_get_int(sf, 10)),
                proxy_path_template=_get_str(sf, 11),
                https_support=_get_str(sf, 12),
                allowed_app_ids=allowed,
            )
        )
    return servers


def encode_get_manifest_request_code(app_id: int, depot_id: int, manifest_id: int) -> bytes:
    return (
        encode_varint_field(1, app_id)
        + encode_varint_field(2, depot_id)
        + encode_varint_field(3, manifest_id)
    )


def decode_get_manifest_request_code_response(data: bytes) -> int:
    return _get_int(decode_fields(data), 1, 0)


def encode_get_cdn_auth_token(depot_id: int, host_name: str, app_id: int) -> bytes:
    return (
        encode_varint_field(1, depot_id)
        + encode_string_field(2, host_name)
        + encode_varint_field(3, app_id)
    )


def decode_get_cdn_auth_token_response(data: bytes) -> tuple[str, int]:
    f = decode_fields(data)
    return _get_str(f, 1), _get_int(f, 2)


@dataclass(slots=True)
class ManifestChunk:
    sha: bytes
    crc: int
    offset: int
    cb_original: int
    cb_compressed: int


@dataclass(slots=True)
class ManifestFile:
    filename: str
    size: int
    flags: int
    chunks: list[ManifestChunk] = field(default_factory=list)
    linktarget: str = ""

    @property
    def is_directory(self) -> bool:
        return bool(self.flags & DEPOT_FILE_FLAG_DIRECTORY)


@dataclass(slots=True)
class DepotManifestData:
    depot_id: int = 0
    gid_manifest: int = 0
    filenames_encrypted: bool = False
    total_size: int = 0
    files: list[ManifestFile] = field(default_factory=list)


def parse_depot_manifest(data: bytes) -> DepotManifestData:
    """Parse Steam depot manifest v5 protobuf container."""
    pos = 0
    end = len(data)
    manifest = DepotManifestData()
    saw_payload = False
    saw_metadata = False

    while pos + 4 <= end:
        magic = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if magic == MANIFEST_EOF_MAGIC:
            break
        if pos + 4 > end:
            raise ProtobufError("Truncated depot manifest section length")
        sec_len = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if pos + sec_len > end:
            raise ProtobufError("Truncated depot manifest section payload")
        section = data[pos : pos + sec_len]
        pos += sec_len

        if magic == MANIFEST_PAYLOAD_MAGIC:
            pf = decode_fields(section)
            for _, raw_map in pf.get(1, ()):
                if not isinstance(raw_map, bytes):
                    continue
                mf = decode_fields(raw_map)
                chunks: list[ManifestChunk] = []
                for _, raw_chunk in mf.get(6, ()):
                    if not isinstance(raw_chunk, bytes):
                        continue
                    cf = decode_fields(raw_chunk)
                    chunks.append(
                        ManifestChunk(
                            sha=_get_bytes(cf, 1),
                            crc=_get_int(cf, 2),
                            offset=_get_int(cf, 3),
                            cb_original=_get_int(cf, 4),
                            cb_compressed=_get_int(cf, 5),
                        )
                    )
                manifest.files.append(
                    ManifestFile(
                        filename=_get_str(mf, 1),
                        size=_get_int(mf, 2),
                        flags=_get_int(mf, 3),
                        chunks=chunks,
                        linktarget=_get_str(mf, 7),
                    )
                )
            saw_payload = True
        elif magic == MANIFEST_METADATA_MAGIC:
            mf = decode_fields(section)
            manifest.depot_id = _get_int(mf, 1)
            manifest.gid_manifest = _get_int(mf, 2)
            manifest.filenames_encrypted = bool(_get_int(mf, 4))
            manifest.total_size = _get_int(mf, 5)
            saw_metadata = True
        elif magic == MANIFEST_SIGNATURE_MAGIC:
            continue
        else:
            raise ProtobufError(f"Unrecognized manifest magic 0x{magic:08X}")

    if not saw_payload or not saw_metadata:
        raise ProtobufError("Depot manifest missing payload or metadata section")
    return manifest
