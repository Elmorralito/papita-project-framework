/**
 * Chrome Native Messaging framing: each message is a 4-byte little-endian length followed by
 * UTF-8 JSON. The decoder enforces the inbound size cap before it buffers a body.
 */

import { LIMITS } from "./policy.js";

export const FRAME_HEADER_BYTES = 4;

/** Browsers cap host-to-browser messages at 1 MiB; responses here are far smaller. */
const OUTBOUND_FRAME_BYTES = 1024 * 1024;

export class FrameTooLargeError extends Error {
  constructor(declaredBytes: number) {
    super(`inbound frame of ${declaredBytes} bytes exceeds the ${LIMITS.inboundFrameBytes} byte limit`);
    this.name = "FrameTooLargeError";
  }
}

/** Serializes one outbound message as a Native Messaging frame. */
export function encodeFrame(message: unknown): Buffer {
  const body = Buffer.from(JSON.stringify(message), "utf8");
  if (body.byteLength > OUTBOUND_FRAME_BYTES) {
    throw new RangeError("outbound frame exceeds the 1 MiB browser limit");
  }
  const frame = Buffer.alloc(FRAME_HEADER_BYTES + body.byteLength);
  frame.writeUInt32LE(body.byteLength, 0);
  body.copy(frame, FRAME_HEADER_BYTES);
  return frame;
}

/**
 * Incremental decoder for the inbound stream. `push` returns the complete bodies received so far.
 * A declared length above `LIMITS.inboundFrameBytes` throws before any body bytes are buffered,
 * so a hostile peer cannot make the host allocate arbitrary memory.
 */
export class FrameDecoder {
  private pending: Buffer = Buffer.alloc(0);

  push(chunk: Uint8Array): Uint8Array[] {
    this.pending = this.pending.byteLength === 0 ? Buffer.from(chunk) : Buffer.concat([this.pending, chunk]);
    const bodies: Uint8Array[] = [];
    while (this.pending.byteLength >= FRAME_HEADER_BYTES) {
      const declared = this.pending.readUInt32LE(0);
      if (declared > LIMITS.inboundFrameBytes) throw new FrameTooLargeError(declared);
      if (this.pending.byteLength < FRAME_HEADER_BYTES + declared) break;
      bodies.push(this.pending.subarray(FRAME_HEADER_BYTES, FRAME_HEADER_BYTES + declared));
      this.pending = this.pending.subarray(FRAME_HEADER_BYTES + declared);
    }
    return bodies;
  }
}
