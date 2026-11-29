"""Incremental FIX wire stream framer for TCP sockets."""

from __future__ import annotations

from typing import List


class FixStreamFramer:
    """Buffers raw TCP bytes and yields complete FIX 4.4 frames delimited by BodyLength & CheckSum."""

    def __init__(self, max_frame_bytes: int = 1024 * 1024) -> None:
        self._buf = bytearray()
        self._max_frame_bytes = max_frame_bytes

    def feed(self, chunk: bytes) -> List[bytes]:
        if not chunk:
            return []
        self._buf.extend(chunk)
        frames: List[bytes] = []

        while True:
            start = self._buf.find(b"8=FIX.")
            if start == -1:
                if len(self._buf) > self._max_frame_bytes:
                    self._buf.clear()
                break
            if start > 0:
                del self._buf[:start]

            # Find end of tag 8 (BeginString)
            soh1 = self._buf.find(b"\x01")
            if soh1 == -1:
                break
            # Find end of tag 9 (BodyLength)
            soh2 = self._buf.find(b"\x01", soh1 + 1)
            if soh2 == -1:
                break

            body_len_field = bytes(self._buf[soh1 + 1 : soh2])
            if not body_len_field.startswith(b"9="):
                # Corrupt prefix; skip past '8=' and resynchronize
                del self._buf[:2]
                continue
            try:
                body_len = int(body_len_field[2:])
            except ValueError:
                del self._buf[:2]
                continue

            if body_len < 0 or body_len > self._max_frame_bytes:
                del self._buf[:2]
                continue

            body_start = soh2 + 1
            checksum_start = body_start + body_len
            # Wait until CheckSum field '10=XXX\x01' (7 bytes) is present
            total_needed = checksum_start + 7
            if len(self._buf) < total_needed:
                break

            # Verify trailer terminates with SOH (tolerate slight search if checksum length differs)
            trailer_end = self._buf.find(b"\x01", checksum_start)
            if trailer_end == -1:
                break

            frame = bytes(self._buf[: trailer_end + 1])
            del self._buf[: trailer_end + 1]
            frames.append(frame)

        return frames
