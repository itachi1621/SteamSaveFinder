"""Minimal parsers for Valve's text VDF/ACF and binary VDF (shortcuts.vdf) formats."""

from __future__ import annotations

import struct


# --------------------------------------------------------------------------- text


def _tokenize(text: str):
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in " \t\r\n":
            i += 1
        elif c == "/" and text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j == -1 else j + 1
        elif c in "{}":
            yield c
            i += 1
        elif c == "[":  # conditional like [$WIN32] - skip
            j = text.find("]", i)
            i = n if j == -1 else j + 1
        elif c == '"':
            i += 1
            buf = []
            while i < n:
                c = text[i]
                if c == "\\" and i + 1 < n:
                    nxt = text[i + 1]
                    buf.append({"n": "\n", "t": "\t", "\\": "\\", '"': '"'}.get(nxt, "\\" + nxt))
                    i += 2
                    continue
                if c == '"':
                    i += 1
                    break
                buf.append(c)
                i += 1
            yield ("s", "".join(buf))
        else:
            j = i
            while j < n and text[j] not in ' \t\r\n{}"':
                j += 1
            yield ("s", text[i:j])
            i = j


def loads(text: str) -> dict:
    """Parse text VDF into nested dicts. Never raises on malformed trailing data."""
    root: dict = {}
    stack = [root]
    key = None
    for tok in _tokenize(text):
        if tok == "{":
            new: dict = {}
            if key is not None:
                stack[-1][key] = new
            stack.append(new)
            key = None
        elif tok == "}":
            if len(stack) > 1:
                stack.pop()
            key = None
        else:
            if key is None:
                key = tok[1]
            else:
                stack[-1][key] = tok[1]
                key = None
    return root


def load_file(path) -> dict:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return loads(fh.read())
    except OSError:
        return {}


def ci_get(d, *keys, default=None):
    """Case-insensitive nested dict lookup."""
    cur = d
    for k in keys:
        if not isinstance(cur, dict):
            return default
        if k in cur:
            cur = cur[k]
            continue
        lk = k.lower()
        for kk, vv in cur.items():
            if kk.lower() == lk:
                cur = vv
                break
        else:
            return default
    return cur


# ------------------------------------------------------------------------- binary


def _read_cstr(data: bytes, pos: int):
    end = data.index(b"\x00", pos)
    return data[pos:end].decode("utf-8", errors="replace"), end + 1


def binary_loads(data: bytes) -> dict:
    """Parse binary VDF (as used by shortcuts.vdf)."""

    def parse(pos):
        obj = {}
        while pos < len(data):
            t = data[pos]
            pos += 1
            if t == 0x08:  # end of map
                return obj, pos
            key, pos = _read_cstr(data, pos)
            if t == 0x00:
                val, pos = parse(pos)
            elif t == 0x01:
                val, pos = _read_cstr(data, pos)
            elif t == 0x02:
                (val,) = struct.unpack_from("<i", data, pos)
                pos += 4
            elif t == 0x03:
                (val,) = struct.unpack_from("<f", data, pos)
                pos += 4
            elif t in (0x04, 0x06):
                (val,) = struct.unpack_from("<I", data, pos)
                pos += 4
            elif t == 0x07:
                (val,) = struct.unpack_from("<Q", data, pos)
                pos += 8
            elif t == 0x05:  # wide string
                end = pos
                while end + 1 < len(data) and data[end:end + 2] != b"\x00\x00":
                    end += 2
                val = data[pos:end].decode("utf-16-le", errors="replace")
                pos = end + 2
            else:
                raise ValueError(f"unknown binary vdf type 0x{t:02x}")
            obj[key] = val
        return obj, pos

    result, _ = parse(0)
    return result


def binary_load_file(path) -> dict:
    try:
        with open(path, "rb") as fh:
            return binary_loads(fh.read())
    except (OSError, ValueError, struct.error, IndexError):
        return {}
