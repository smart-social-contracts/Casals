"""The text of a principal, computed from its bytes: base32 of a CRC-32 of the bytes followed by the bytes, lower case,
in groups of five joined by dashes. Each principal has exactly one such text.

Basilisk's ``Principal.from_str`` checks nothing and keeps the text it was given, so two texts of one principal (one in
upper case, say) would pass for two principals, and a text with Candid in it would reach Candid text. The conductor
checks every id it takes from a caller here, before it compares one or writes one into a call."""

ALPHABET = "abcdefghijklmnopqrstuvwxyz234567"
MAX_BYTES = 29


def crc32(data):
    crc = 0xFFFFFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0xEDB88320 if crc & 1 else 0)
    return crc ^ 0xFFFFFFFF


def text_of(raw):
    """The canonical text of the principal whose bytes are ``raw``."""
    bits, held, out = 0, 0, []
    for byte in crc32(raw).to_bytes(4, "big") + raw:
        bits, held = (bits << 8) | byte, held + 8
        while held >= 5:
            held -= 5
            out.append(ALPHABET[(bits >> held) & 31])
        bits &= (1 << held) - 1
    if held:
        out.append(ALPHABET[(bits << (5 - held)) & 31])
    text = "".join(out)
    return "-".join(text[i:i + 5] for i in range(0, len(text), 5))


TEXT_MAX = 64  # characters of a principal's text: 63 in its canonical form, the longest


def raw_of(text):
    """The bytes of the principal ``text`` names, if its checksum holds; it need not be canonical."""
    if len(text) > TEXT_MAX:
        raise ValueError("wrong length")  # before a character of it is decoded
    bits, held, out = 0, 0, bytearray()
    for ch in text.replace("-", "").lower():  # upper case is decoded too, so that the refusal can name the text
        value = ALPHABET.find(ch)
        if value < 0:
            raise ValueError(f"{ch!r} is not a base32 digit")
        bits, held = (bits << 5) | value, held + 5
        if held >= 8:
            held -= 8
            out.append((bits >> held) & 0xFF)
            bits &= (1 << held) - 1
    if not 4 <= len(out) <= 4 + MAX_BYTES:
        raise ValueError("wrong length")
    raw = bytes(out[4:])
    if crc32(raw).to_bytes(4, "big") != bytes(out[:4]):
        raise ValueError("wrong checksum")
    return raw


def is_canister_id(text):
    """Whether ``text`` names a canister: an opaque id, whose bytes end in 0x01. A user's principal (self-authenticating,
    0x02), the anonymous principal (0x04) and the management canister (no bytes) are not."""
    try:
        raw = raw_of(text)
    except ValueError:
        return False
    return len(raw) > 0 and raw[-1] == 0x01


def canonical(text, what="principal"):
    """``text`` if it is a principal in its one canonical text, else a ValueError that says which text it should be."""
    raw = None
    if isinstance(text, str):
        try:
            raw = raw_of(text)
        except ValueError:
            pass
    if raw is None or text_of(raw) != text:
        hint = f" (did you mean {text_of(raw)}?)" if raw is not None else ""
        raise ValueError(f"{what} {text!r} is not a principal in its canonical text{hint}")
    return text


def subnet(value, check=canonical):
    """A placement: "" (the conductor's own subnet), "type:<letters and digits>" or a subnet's canonical principal."""
    if not value:
        return ""
    if isinstance(value, str) and value.startswith("type:"):
        kind = value[5:]
        if not (kind.isascii() and kind.isalnum()):
            raise ValueError(f"subnet type {kind!r} is letters and digits")
        return value
    return check(value, "subnet")
