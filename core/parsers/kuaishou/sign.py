"""Sign Kuaishou web search requests."""

from base64 import urlsafe_b64encode
from secrets import randbits
from struct import pack, unpack
from time import time_ns

# Wire format documented in KuaiShou-Spider's utils/sign/falcon_pure.py.
# These masks are derived from the protocol's fixed stream-cipher parameters.
_DEVICE_MASK = bytes.fromhex(
    "9d64d7fa7f6c014157b1c0cf2b74cc3f9925b62b4973c7338f2671f3cdf8d473d"
    "a15be39015c85c0f2a76fcff0fea405c427f6070106299e196a6e1eddd996b9c6"
    "19b5e332f361150f7fb73028c3ffb0daf37bd948d813001f0aaaed4a37046076d"
    "1701f7bbaaad8b10f3862bd28ae3f41fbdd786dbfee7a8ab54185089f"
)
_DIGEST_MASK = bytes.fromhex("22eb4780")
_STACK_TAG = (
    b"spatchRequest (https://p23-plat.wskwai.com/kos/nlav111422/"
    b"ks-web/assets/index-bZyTA7JL.js:32:235479)"
)
_IV = (
    2837534710,
    2845986804,
    2436420605,
    706843635,
    719254516,
    2557931286,
    2596197199,
    2432949778,
)
# BLAKE2s message permutations and round positions per RFC 7693.
_PERMUTATIONS = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15),
    (14, 10, 4, 8, 9, 15, 13, 6, 1, 12, 0, 2, 11, 7, 5, 3),
    (11, 8, 12, 0, 5, 2, 15, 13, 10, 14, 3, 6, 7, 1, 9, 4),
    (7, 9, 3, 1, 13, 12, 11, 14, 2, 6, 5, 10, 4, 0, 15, 8),
    (9, 0, 5, 7, 2, 4, 10, 15, 14, 1, 11, 12, 6, 8, 3, 13),
    (2, 12, 6, 10, 0, 11, 8, 3, 4, 13, 7, 5, 15, 14, 1, 9),
    (12, 5, 1, 15, 14, 13, 4, 10, 0, 7, 6, 3, 9, 2, 8, 11),
    (13, 11, 7, 14, 12, 1, 3, 9, 5, 0, 15, 4, 8, 6, 2, 10),
    (6, 15, 14, 9, 11, 3, 0, 8, 12, 2, 13, 7, 1, 4, 10, 5),
    (10, 2, 8, 4, 7, 6, 1, 5, 15, 11, 9, 14, 3, 12, 13, 0),
)
_POSITIONS = (
    (0, 4, 8, 12),
    (1, 5, 9, 13),
    (2, 6, 10, 14),
    (3, 7, 11, 15),
    (0, 5, 10, 15),
    (1, 6, 11, 12),
    (2, 7, 8, 13),
    (3, 4, 9, 14),
)
_WORD_MASK = (1 << 32) - 1


def _rotate_right(word: int, bits: int) -> int:
    return ((word >> bits) | (word << (32 - bits))) & _WORD_MASK


def _checksum(message: bytes) -> int:
    total = sum(message)
    return total if total <= 255 else -total & 255


def _request_digest(message: bytes) -> bytes:
    # This variant counts four-byte words and folds up to 64 words per block.
    padded = message + bytes(-len(message) % 4)
    words = unpack(f"<{len(padded) // 4}I", padded)
    state = list(_IV)
    state[0] ^= 0x01010020
    for start in range(0, len(words), 64):
        block = words[start : start + 64]
        folded = [0] * 16
        for index, word in enumerate(block):
            folded[index % 16] ^= word
        vector = [*state, *_IV]
        processed = start + len(block)
        vector[12] ^= processed
        if processed == len(words):
            vector[14] ^= _WORD_MASK
        for permutation in _PERMUTATIONS:
            for index, (a, b, c, d) in enumerate(_POSITIONS):
                first, second = permutation[2 * index : 2 * index + 2]
                vector[a] = (vector[a] + vector[b] + folded[first]) & _WORD_MASK
                vector[d] = _rotate_right(vector[d] ^ vector[a], 16)
                vector[c] = (vector[c] + vector[d]) & _WORD_MASK
                vector[b] = _rotate_right(vector[b] ^ vector[c], 12)
                vector[a] = (vector[a] + vector[b] + folded[second]) & _WORD_MASK
                vector[d] = _rotate_right(vector[d] ^ vector[a], 8)
                vector[c] = (vector[c] + vector[d]) & _WORD_MASK
                vector[b] = _rotate_right(vector[b] ^ vector[c], 7)
        for index in range(8):
            state[index] ^= vector[index] ^ vector[index + 8]

    # The wire format uses the first four ASCII characters of the hex digest.
    digest = f"{state[0]:08x}"[:4].encode("ascii")
    return bytes(byte ^ mask for byte, mask in zip(digest, _DIGEST_MASK, strict=True))


def _device_prefix(count: int) -> bytes:
    device = (
        bytes.fromhex("2d3d0002")
        + pack("<HIHIHH", 68, 24, 112, count, 370, len(_STACK_TAG))
        + _STACK_TAG
        + pack("<HI", 115, count)
    )
    masked = bytes(
        byte ^ mask for byte, mask in zip(device, _DEVICE_MASK, strict=True)
    )
    return b"HUDR_" + urlsafe_b64encode(masked).replace(b"=", b".")


def _encode_signature(
    prefix: bytes,
    count: int,
    started_at: int,
    digest: bytes,
) -> str:
    now = time_ns() // 1_000_000
    environment = bytes.fromhex("9b563eda7b563e")
    envelope = (
        bytes.fromhex("4b54cca9ab")
        + started_at.to_bytes(6, "little")
        + randbits(48).to_bytes(6, "little")
        + bytes.fromhex("0100000001")
        + (count ^ 3131873467).to_bytes(4, "little")
        + digest
        + (now ^ 3360347992).to_bytes(6, "little")
        + environment
        + bytes([_checksum(environment)])
    )
    checksum = _checksum(envelope)
    encoded = bytes(byte ^ checksum for byte in envelope) + bytes([checksum])
    return f"{prefix.decode('ascii')}$HE_{encoded.hex()}"


class KuaishouSearchSigner:
    """Maintain the request counter for one Kuaishou search session."""

    PATH = "/rest/v/search/feed"
    VERSION = "2"

    def __init__(self) -> None:
        self._started_at = time_ns() // 1_000_000
        self._count = 100

    def sign(self, body: bytes) -> str:
        """Sign the exact JSON bytes sent to the search endpoint.

        Args:
            body: The UTF-8 JSON request body.

        Returns:
            The value of the search request's signature parameter.
        """
        count = self._count
        self._count += 1
        prefix = _device_prefix(count)
        digest = _request_digest(
            f"{self.PATH}caver={self.VERSION}".encode() + body + prefix
        )
        return _encode_signature(prefix, count, self._started_at, digest)


class KuaishouLoginSigner:
    """Maintain the request counter for one Kuaishou login session."""

    VERSION = "2"

    def __init__(self) -> None:
        self._started_at = time_ns() // 1_000_000
        self._count = 100

    def sign(
        self,
        path: str,
        fields: tuple[tuple[str, str], ...],
    ) -> str:
        """Sign one form-encoded request from the website login flow.

        Args:
            path: Endpoint path included in the signed request.
            fields: Form fields in the exact order sent on the wire.

        Returns:
            The value of the request's ``__NS_hxfalcon`` parameter.
        """
        count = self._count
        self._count += 1
        prefix = _device_prefix(count)
        merged = {"caver": self.VERSION}
        for name, value in fields:
            merged[name] = value
        items = sorted(f"{name}={value}" for name, value in merged.items())
        # The login engine always includes an empty requestBody object, while
        # the form fields are merged with the query parameters before sorting.
        serialized = path + "".join(items) + "{}"
        digest = _request_digest(serialized.encode("utf-8") + prefix)
        return _encode_signature(prefix, count, self._started_at, digest)
