import { describe, expect, it } from "vitest";

import { FRAME_HEADER_BYTES, FrameDecoder, FrameTooLargeError, encodeFrame } from "../src/framing.js";
import { LIMITS } from "../src/policy.js";

function decodeAll(chunks: Uint8Array[]): string[] {
  const decoder = new FrameDecoder();
  const bodies: string[] = [];
  for (const chunk of chunks) {
    for (const body of decoder.push(chunk)) bodies.push(Buffer.from(body).toString("utf8"));
  }
  return bodies;
}

describe("encodeFrame", () => {
  it("writes a little-endian length prefix followed by UTF-8 JSON", () => {
    const frame = encodeFrame({ ok: true, text: "é" });
    const body = Buffer.from(JSON.stringify({ ok: true, text: "é" }), "utf8");
    expect(frame.readUInt32LE(0)).toBe(body.byteLength);
    expect(frame.subarray(FRAME_HEADER_BYTES).equals(body)).toBe(true);
  });
});

describe("FrameDecoder", () => {
  it("round-trips a single message", () => {
    expect(decodeAll([encodeFrame({ a: 1 })])).toEqual([JSON.stringify({ a: 1 })]);
  });

  it("reassembles a frame split into one-byte chunks", () => {
    const frame = encodeFrame({ split: "yes" });
    const chunks = [...frame].map((byte) => Uint8Array.of(byte));
    expect(decodeAll(chunks)).toEqual([JSON.stringify({ split: "yes" })]);
  });

  it("returns every complete frame in a single chunk and keeps a trailing partial one", () => {
    const first = encodeFrame({ n: 1 });
    const second = encodeFrame({ n: 2 });
    const joined = Buffer.concat([first, second]);
    const decoder = new FrameDecoder();
    const bodies = decoder.push(joined.subarray(0, joined.byteLength - 2));
    expect(bodies.map((body) => Buffer.from(body).toString())).toEqual([JSON.stringify({ n: 1 })]);
    const rest = decoder.push(joined.subarray(joined.byteLength - 2));
    expect(rest.map((body) => Buffer.from(body).toString())).toEqual([JSON.stringify({ n: 2 })]);
  });

  it("rejects a declared length over the inbound cap before the body arrives", () => {
    const header = Buffer.alloc(FRAME_HEADER_BYTES);
    header.writeUInt32LE(LIMITS.inboundFrameBytes + 1, 0);
    expect(() => new FrameDecoder().push(header)).toThrow(FrameTooLargeError);
  });
});
