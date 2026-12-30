"""Pure-Python async Steam CM/CDN Workshop downloader."""

from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import io
import lzma
import struct
import zipfile
import zlib
from pathlib import Path, PurePosixPath

import aiohttp

from .login import extract_steamid_from_token
from .proto import (
    EMSG_CLIENT_GET_DEPOT_DECRYPTION_KEY,
    EMSG_CLIENT_HEARTBEAT,
    EMSG_CLIENT_HELLO,
    EMSG_CLIENT_LOGON,
    EMSG_CLIENT_LOGON_RESPONSE,
    EMSG_MULTI,
    EMSG_SERVICE_METHOD_CALL_FROM_CLIENT,
    ERESULT_OK,
    STEAM_INDIVIDUAL_DESKTOP_BASE,
    ManifestChunk,
    ManifestFile,
    ProtoHeader,
    SteamCDNServer,
    decode_get_cdn_auth_token_response,
    decode_get_depot_decryption_key_response,
    decode_get_manifest_request_code_response,
    decode_logon_response,
    decode_multi,
    decode_servers_for_steampipe_response,
    encode_client_hello,
    encode_client_logon,
    encode_get_cdn_auth_token,
    encode_get_depot_decryption_key,
    encode_get_manifest_request_code,
    encode_get_servers_for_steampipe,
    pack_proto_packet,
    parse_depot_manifest,
    unpack_proto_packet,
)

WALLPAPER_ENGINE_APP_ID = 431960
CMLIST_URL = "https://api.steampowered.com/ISteamDirectory/GetCMListForConnect/v1/"
VZIP_HEADER = 0x5A56  # "VZ"
VZIP_FOOTER = 0x767A  # "zv"
VZSTD_HEADER = 0x615A5356  # "VSZa"
VZSTD_FOOTER = b"zsv"
MAX_CHUNK_CONCURRENCY = 4
CM_CONNECT_TIMEOUT = 8.0
MAX_CM_ATTEMPTS = 6
CHUNK_MAX_RETRIES = 3
CHUNK_RETRY_DELAY = 0.5


class SteamDownloadError(RuntimeError):
    """Raised when downloading a Steam Workshop item fails."""


def steam_symmetric_decrypt(data: bytes, key: bytes) -> bytes:
    """Decrypt Steam AES-256-CBC payload whose first 16 bytes are the ECB-encrypted IV."""
    if len(key) != 32:
        raise SteamDownloadError("Steam depot key must be 32 bytes")
    if len(data) < 32 or (len(data) - 16) % 16 != 0:
        raise SteamDownloadError("Encrypted Steam payload has invalid length")
    try:
        from cryptography.hazmat.primitives import padding as crypto_padding
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    except ImportError as exc:
        raise SteamDownloadError("下载壁纸本体需要安装 cryptography 依赖") from exc
    ecb = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
    iv = ecb.update(data[:16]) + ecb.finalize()
    cbc = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    padded = cbc.update(data[16:]) + cbc.finalize()
    unpadder = crypto_padding.PKCS7(128).unpadder()
    return unpadder.update(padded) + unpadder.finalize()


def decrypt_manifest_filename(encoded_name: str, depot_key: bytes) -> str:
    """Base64-decode and decrypt a manifest filename using the depot key."""
    raw = base64.b64decode(encoded_name)
    decrypted = steam_symmetric_decrypt(raw, depot_key)
    if decrypted.endswith(b"\x00"):
        decrypted = decrypted[:-1]
    return decrypted.decode("utf-8", errors="replace").replace("\\", "/")


def decompress_vzip(data: bytes) -> bytes:
    """Decompress a Steam VZip ('VZa') LZMA depot chunk."""
    if len(data) < 7 + 5 + 10:
        raise SteamDownloadError("VZip chunk is too short")
    header, version = struct.unpack_from("<HB", data, 0)
    if header != VZIP_HEADER or version != ord("a"):
        raise SteamDownloadError("Invalid VZip header")
    _crc_out, decompressed_size, footer = struct.unpack_from("<IIH", data, len(data) - 10)
    if footer != VZIP_FOOTER:
        raise SteamDownloadError("Invalid VZip footer")
    props = data[7:12]
    compressed = data[12:-10]
    lzma_header = props + struct.pack("<Q", decompressed_size)
    out = lzma.decompress(lzma_header + compressed, format=lzma.FORMAT_ALONE)
    if len(out) != decompressed_size:
        raise SteamDownloadError("VZip decompressed length mismatch")
    return out


def decompress_vzstd(data: bytes) -> bytes:
    """Decompress a Steam VZstd ('VSZa') depot chunk."""
    if len(data) < 8 + 15:
        raise SteamDownloadError("VZstd chunk is too short")
    if struct.unpack_from("<I", data, 0)[0] != VZSTD_HEADER:
        raise SteamDownloadError("Invalid VZstd header")
    if data[-3:] != VZSTD_FOOTER:
        raise SteamDownloadError("Invalid VZstd footer")
    decompressed_size = struct.unpack_from("<i", data, len(data) - 11)[0]
    if decompressed_size < 0:
        raise SteamDownloadError("Invalid VZstd decompressed size")
    try:
        import zstandard  # type: ignore[import-not-found]
    except ImportError as exc:
        raise SteamDownloadError("解压该壁纸分片需要安装 zstandard 依赖") from exc
    dctx = zstandard.ZstdDecompressor()
    out = dctx.decompress(data[8:-15], max_output_size=decompressed_size)
    if len(out) != decompressed_size:
        raise SteamDownloadError("VZstd decompressed length mismatch")
    return out


def process_depot_chunk(chunk: ManifestChunk, encrypted_data: bytes, depot_key: bytes) -> bytes:
    """Decrypt, decompress, and verify Adler32 checksum for a single Steam depot chunk."""
    decrypted = steam_symmetric_decrypt(encrypted_data, depot_key)
    if decrypted.startswith(b"VSZa"):
        output = decompress_vzstd(decrypted)
    elif decrypted.startswith(b"VZa"):
        output = decompress_vzip(decrypted)
    elif decrypted.startswith(b"PK\x03\x04"):
        with zipfile.ZipFile(io.BytesIO(decrypted)) as zf:
            names = zf.namelist()
            if not names:
                raise SteamDownloadError("Empty PKZip depot chunk")
            output = zf.read(names[0])
    else:
        raise SteamDownloadError(
            f"Unsupported depot chunk compression magic: {decrypted[:4].hex()}"
        )
    if len(output) != chunk.cb_original:
        raise SteamDownloadError(
            f"Chunk size mismatch: got {len(output)}, expected {chunk.cb_original}"
        )
    crc = zlib.adler32(output, 0) & 0xFFFFFFFF
    if crc != chunk.crc:
        raise SteamDownloadError("Chunk Adler32 checksum mismatch")
    return output


def _safe_target_path(root: Path, rel_name: str) -> Path | None:
    normalized = rel_name.replace("\\", "/").lstrip("/")
    parts = PurePosixPath(normalized).parts
    if not parts or any(p in ("", ".", "..") for p in parts):
        return None
    return root.joinpath(*parts)


def _build_cdn_url(server: SteamCDNServer, path: str, auth_token: str = "") -> str:
    scheme = "https" if server.https_support in ("optional", "mandatory") else "http"
    query = f"?{auth_token.lstrip('?')}" if auth_token else ""
    return f"{scheme}://{server.vhost}/{path.lstrip('/')}{query}"


def _build_machine_id(account_name: str) -> bytes:
    digest = hashlib.sha256(f"astrbot-wallpaper:{account_name}".encode()).digest()
    return digest[:20]


class SteamWorkshopCMClient:
    """Minimal async Steam3 WebSocket CM client for downloading Workshop manifests."""

    def __init__(
        self,
        *,
        account_name: str,
        refresh_token: str,
        proxy: str | None = None,
        timeout: float = 30.0,
        depot_key_cache: dict[tuple[int, int], bytes] | None = None,
    ) -> None:
        self._account_name = account_name
        self._refresh_token = refresh_token
        self._proxy = proxy
        self._timeout = timeout
        self._depot_key_cache = depot_key_cache
        self._session: aiohttp.ClientSession | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._hb_task: asyncio.Task[None] | None = None
        self._pending: dict[int, asyncio.Future[tuple[ProtoHeader, bytes]]] = {}
        self._job_counter = 1
        self._steamid = (
            extract_steamid_from_token(refresh_token) or STEAM_INDIVIDUAL_DESKTOP_BASE
        )
        self._client_sessionid = 0
        self._cell_id = 0
        self._logon_future: asyncio.Future[tuple[int, int, int]] | None = None

    async def __aenter__(self) -> SteamWorkshopCMClient:
        await self.connect_and_logon()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def close(self) -> None:
        for task in (self._hb_task, self._reader_task):
            if task is not None:
                task.cancel()
        await asyncio.gather(
            *(t for t in (self._hb_task, self._reader_task) if t is not None),
            return_exceptions=True,
        )
        self._hb_task = None
        self._reader_task = None
        for fut in self._pending.values():
            if not fut.done():
                fut.cancel()
        self._pending.clear()
        if self._ws is not None and not self._ws.closed:
            await self._ws.close()
        self._ws = None
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    def _next_job_id(self) -> int:
        job_id = self._job_counter
        self._job_counter += 1
        return job_id

    async def _fetch_cm_endpoints(self) -> list[str]:
        assert self._session is not None
        params = {"cmtype": "websockets", "maxcount": 10}
        async with self._session.get(CMLIST_URL, params=params, proxy=self._proxy) as resp:
            if resp.status != 200:
                raise SteamDownloadError(f"CM list request failed: HTTP {resp.status}")
            payload = await resp.json(content_type=None)
        serverlist = ((payload or {}).get("response") or {}).get("serverlist") or []
        return [
            str(entry["endpoint"])
            for entry in serverlist
            if isinstance(entry, dict) and entry.get("endpoint")
        ]

    async def connect_and_logon(self) -> None:
        if not self._refresh_token:
            raise SteamDownloadError("缺少 Steam 登录凭据，请先扫码登录或填写凭据")
        self._session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=self._timeout)
        )
        endpoints = await self._fetch_cm_endpoints()
        if not endpoints:
            raise SteamDownloadError("未能获取可用的 Steam CM WebSocket 节点")

        last_err: Exception | None = None
        connect_timeout = min(CM_CONNECT_TIMEOUT, float(self._timeout))
        for endpoint in endpoints[:MAX_CM_ATTEMPTS]:
            url = f"wss://{endpoint}/cmsocket/"
            try:
                self._ws = await asyncio.wait_for(
                    self._session.ws_connect(
                        url,
                        proxy=self._proxy,
                        heartbeat=None,
                        max_msg_size=16 * 1024 * 1024,
                    ),
                    timeout=connect_timeout,
                )
                break
            except Exception as exc:
                last_err = exc
        if self._ws is None:
            raise SteamDownloadError(f"连接 Steam CM 失败: {last_err}")

        self._reader_task = asyncio.create_task(self._read_loop())
        hello_hdr = ProtoHeader(steamid=self._steamid)
        await self._ws.send_bytes(
            pack_proto_packet(EMSG_CLIENT_HELLO, hello_hdr, encode_client_hello())
        )

        self._logon_future = asyncio.get_running_loop().create_future()
        account_name = self._account_name or "steamuser"
        logon_body = encode_client_logon(
            account_name=account_name,
            access_token=self._refresh_token,
            machine_id=_build_machine_id(account_name),
            cell_id=self._cell_id,
        )
        await self._ws.send_bytes(
            pack_proto_packet(EMSG_CLIENT_LOGON, ProtoHeader(steamid=self._steamid), logon_body)
        )
        eresult, hb_secs, cell_id = await asyncio.wait_for(
            self._logon_future, timeout=self._timeout
        )
        if eresult != ERESULT_OK:
            raise SteamDownloadError(f"Steam 登录失败 (EResult={eresult})，请重新扫码登录")
        self._cell_id = cell_id
        self._hb_task = asyncio.create_task(self._heartbeat_loop(max(5, hb_secs)))

    async def _heartbeat_loop(self, interval: int) -> None:
        assert self._ws is not None
        while not self._ws.closed:
            await asyncio.sleep(interval)
            hdr = ProtoHeader(steamid=self._steamid, client_sessionid=self._client_sessionid)
            await self._ws.send_bytes(pack_proto_packet(EMSG_CLIENT_HEARTBEAT, hdr, b""))

    def _dispatch_packet(self, raw: bytes) -> None:
        try:
            emsg, is_proto, header, body = unpack_proto_packet(raw)
        except Exception:
            return
        if not is_proto:
            return
        if emsg == EMSG_MULTI:
            size_unzipped, payload = decode_multi(body)
            if size_unzipped > 0:
                payload = gzip.decompress(payload)
            pos = 0
            while pos + 4 <= len(payload):
                sub_len = struct.unpack_from("<I", payload, pos)[0]
                pos += 4
                if pos + sub_len > len(payload):
                    break
                self._dispatch_packet(payload[pos : pos + sub_len])
                pos += sub_len
            return
        if emsg == EMSG_CLIENT_LOGON_RESPONSE:
            if header.steamid:
                self._steamid = header.steamid
            if header.client_sessionid:
                self._client_sessionid = header.client_sessionid
            if self._logon_future is not None and not self._logon_future.done():
                self._logon_future.set_result(decode_logon_response(body))
            return
        if header.jobid_target in self._pending:
            fut = self._pending.pop(header.jobid_target)
            if not fut.done():
                fut.set_result((header, body))

    async def _read_loop(self) -> None:
        assert self._ws is not None
        async for msg in self._ws:
            if msg.type == aiohttp.WSMsgType.BINARY:
                self._dispatch_packet(msg.data)
            elif msg.type in (aiohttp.WSMsgType.ERROR, aiohttp.WSMsgType.CLOSED):
                break
        if self._logon_future is not None and not self._logon_future.done():
            self._logon_future.set_exception(SteamDownloadError("Steam CM 连接已断开"))
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_exception(SteamDownloadError("Steam CM 连接已断开"))
        self._pending.clear()

    async def _send_job(
        self, emsg: int, body: bytes, *, target_job_name: str = ""
    ) -> tuple[ProtoHeader, bytes]:
        assert self._ws is not None
        job_id = self._next_job_id()
        hdr = ProtoHeader(
            steamid=self._steamid,
            client_sessionid=self._client_sessionid,
            jobid_source=job_id,
            target_job_name=target_job_name,
        )
        fut: asyncio.Future[tuple[ProtoHeader, bytes]] = (
            asyncio.get_running_loop().create_future()
        )
        self._pending[job_id] = fut
        await self._ws.send_bytes(pack_proto_packet(emsg, hdr, body))
        try:
            return await asyncio.wait_for(fut, timeout=self._timeout)
        finally:
            self._pending.pop(job_id, None)

    async def get_depot_key(self, app_id: int, depot_id: int) -> bytes:
        cache_key = (app_id, depot_id)
        if self._depot_key_cache is not None:
            cached = self._depot_key_cache.get(cache_key)
            if cached is not None and len(cached) == 32:
                return cached
        _, body = await self._send_job(
            EMSG_CLIENT_GET_DEPOT_DECRYPTION_KEY,
            encode_get_depot_decryption_key(depot_id, app_id),
        )
        eresult, _, key = decode_get_depot_decryption_key_response(body)
        if eresult != ERESULT_OK or len(key) != 32:
            raise SteamDownloadError(
                f"无法获取 Depot 密钥 (EResult={eresult})，请确认 Steam 账号已拥有 Wallpaper Engine"
            )
        if self._depot_key_cache is not None:
            self._depot_key_cache[cache_key] = key
        return key

    async def get_cdn_servers(self) -> list[SteamCDNServer]:
        _, body = await self._send_job(
            EMSG_SERVICE_METHOD_CALL_FROM_CLIENT,
            encode_get_servers_for_steampipe(self._cell_id, max_servers=20),
            target_job_name="ContentServerDirectory.GetServersForSteamPipe#1",
        )
        servers = decode_servers_for_steampipe_response(body)
        usable = [
            s
            for s in servers
            if s.server_type in ("SteamCache", "CDN")
            and (not s.allowed_app_ids or WALLPAPER_ENGINE_APP_ID in s.allowed_app_ids)
        ]
        return usable or servers

    async def get_manifest_request_code(
        self, app_id: int, depot_id: int, manifest_id: int
    ) -> int:
        _, body = await self._send_job(
            EMSG_SERVICE_METHOD_CALL_FROM_CLIENT,
            encode_get_manifest_request_code(app_id, depot_id, manifest_id),
            target_job_name="ContentServerDirectory.GetManifestRequestCode#1",
        )
        return decode_get_manifest_request_code_response(body)

    async def get_cdn_auth_token(self, app_id: int, depot_id: int, host_name: str) -> str:
        _, body = await self._send_job(
            EMSG_SERVICE_METHOD_CALL_FROM_CLIENT,
            encode_get_cdn_auth_token(depot_id, host_name, app_id),
            target_job_name="ContentServerDirectory.GetCDNAuthToken#1",
        )
        token, _ = decode_get_cdn_auth_token_response(body)
        return token

    async def download_workshop_manifest(
        self,
        *,
        app_id: int,
        depot_id: int,
        manifest_id: int,
        out_dir: Path,
        max_bytes: int,
    ) -> list[Path]:
        """Download and decrypt a Workshop manifest depot into out_dir."""
        assert self._session is not None
        depot_key = await self.get_depot_key(app_id, depot_id)
        servers = await self.get_cdn_servers()
        if not servers:
            raise SteamDownloadError("未获取到可用的 Steam CDN 服务器")
        req_code = await self.get_manifest_request_code(app_id, depot_id, manifest_id)

        manifest_path = (
            f"depot/{depot_id}/manifest/{manifest_id}/5/{req_code}"
            if req_code > 0
            else f"depot/{depot_id}/manifest/{manifest_id}/5"
        )
        manifest_zip_bytes = b""
        chosen_server: SteamCDNServer | None = None
        auth_token = ""
        for server in servers[:5]:
            try:
                token = (
                    await self.get_cdn_auth_token(app_id, depot_id, server.vhost)
                    if server.server_type == "CDN"
                    else ""
                )
                url = _build_cdn_url(server, manifest_path, token)
                async with self._session.get(url, proxy=self._proxy) as resp:
                    if resp.status == 200:
                        manifest_zip_bytes = await resp.read()
                        chosen_server = server
                        auth_token = token
                        break
            except Exception:
                continue
        if not manifest_zip_bytes or chosen_server is None:
            raise SteamDownloadError("从 Steam CDN 下载清单失败")

        with zipfile.ZipFile(io.BytesIO(manifest_zip_bytes)) as zf:
            names = zf.namelist()
            if not names:
                raise SteamDownloadError("Steam 清单压缩包为空")
            manifest = parse_depot_manifest(zf.read(names[0]))

        if manifest.total_size > max_bytes:
            raise SteamDownloadError(
                f"壁纸体积 ({manifest.total_size / (1024 * 1024):.1f} MB) 超过当前上限"
            )

        out_dir.mkdir(parents=True, exist_ok=True)
        files_to_write: list[tuple[ManifestFile, Path]] = []
        total_declared = 0
        for entry in manifest.files:
            name = (
                decrypt_manifest_filename(entry.filename, depot_key)
                if manifest.filenames_encrypted
                else entry.filename.replace("\\", "/")
            )
            if entry.is_directory:
                continue
            target = _safe_target_path(out_dir, name)
            if target is None:
                continue
            total_declared += entry.size
            if total_declared > max_bytes:
                raise SteamDownloadError("壁纸解压总大小超过当前上限")
            files_to_write.append((entry, target))

        sem = asyncio.Semaphore(MAX_CHUNK_CONCURRENCY)
        candidate_servers = [
            chosen_server,
            *(s for s in servers[:5] if s is not chosen_server),
        ]
        auth_tokens: dict[str, str] = {chosen_server.vhost: auth_token}
        token_lock = asyncio.Lock()

        async def _token_for_server(server: SteamCDNServer) -> str:
            if server.vhost in auth_tokens:
                return auth_tokens[server.vhost]
            async with token_lock:
                if server.vhost in auth_tokens:
                    return auth_tokens[server.vhost]
                tok = (
                    await self.get_cdn_auth_token(app_id, depot_id, server.vhost)
                    if server.server_type == "CDN"
                    else ""
                )
                auth_tokens[server.vhost] = tok
                return tok

        written: list[Path] = []
        for entry, target in files_to_write:
            target.parent.mkdir(parents=True, exist_ok=True)
            if not entry.chunks:
                target.write_bytes(b"")
                written.append(target)
                continue

            write_lock = asyncio.Lock()
            try:
                with target.open("wb") as fh:

                    async def _download_and_write_chunk(chunk: ManifestChunk) -> None:
                        chunk_hex = chunk.sha.hex()
                        last_err: Exception | None = None
                        for attempt in range(CHUNK_MAX_RETRIES):
                            server = candidate_servers[attempt % len(candidate_servers)]
                            try:
                                tok = await _token_for_server(server)
                                url = _build_cdn_url(
                                    server, f"depot/{depot_id}/chunk/{chunk_hex}", tok
                                )
                                async with sem:
                                    async with self._session.get(
                                        url, proxy=self._proxy
                                    ) as resp:  # type: ignore[union-attr]
                                        if resp.status != 200:
                                            raise SteamDownloadError(
                                                f"下载分片失败: HTTP {resp.status} ({chunk_hex[:8]})"
                                            )
                                        enc = await resp.read()
                                    data = await asyncio.to_thread(
                                        process_depot_chunk, chunk, enc, depot_key
                                    )
                                    async with write_lock:
                                        fh.seek(chunk.offset)
                                        fh.write(data)
                                return
                            except Exception as exc:
                                last_err = exc
                                if attempt + 1 < CHUNK_MAX_RETRIES:
                                    await asyncio.sleep(CHUNK_RETRY_DELAY * (attempt + 1))
                        if isinstance(last_err, SteamDownloadError):
                            raise last_err
                        raise SteamDownloadError(
                            f"下载分片失败 ({chunk_hex[:8]}): {last_err}"
                        )

                    await asyncio.gather(
                        *(_download_and_write_chunk(c) for c in entry.chunks)
                    )
            except Exception:
                target.unlink(missing_ok=True)
                raise
            written.append(target)
        return written


async def download_direct_file(
    session: aiohttp.ClientSession,
    *,
    url: str,
    out_dir: Path,
    filename: str,
    max_bytes: int,
    proxy: str | None = None,
) -> Path:
    """Stream a legacy non-manifest Workshop file_url safely into out_dir."""
    safe_name = Path(filename).name or "wallpaper.bin"
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / safe_name
    total = 0
    async with session.get(url, proxy=proxy) as resp:
        if resp.status != 200:
            raise SteamDownloadError(f"直链下载失败: HTTP {resp.status}")
        with target.open("wb") as fh:
            async for chunk in resp.content.iter_chunked(65536):
                total += len(chunk)
                if total > max_bytes:
                    fh.close()
                    target.unlink(missing_ok=True)
                    raise SteamDownloadError("文件大小超过当前上限")
                fh.write(chunk)
    return target
