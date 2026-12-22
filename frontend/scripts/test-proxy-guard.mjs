// Unit tests for lib/proxy-guard.ts (API proxy: client address and body cap).
// Run: node --experimental-strip-types --test scripts/test-proxy-guard.mjs   (Node 22.6+)
import assert from "node:assert/strict";
import { test } from "node:test";
import { BodyTooLargeError, FORWARD_REQUEST_HEADERS, clientAddress, intFromEnv, isLoopbackHost, limitBody } from "../lib/proxy-guard.ts";

test("client address counts trusted hops from the right (RA-4)", () => {
  // One appending edge (the documented deployment): the left entry is client-typed, the right one the edge saw.
  assert.equal(clientAddress("203.0.113.9, 198.51.100.7", 1), "198.51.100.7");
  assert.equal(clientAddress("1.1.1.1, 2.2.2.2, 3.3.3.3", 2), "2.2.2.2");
  assert.equal(clientAddress("198.51.100.7", 1), "198.51.100.7");
  // Nothing in front: right-most (the socket peer Next.js fills in).
  assert.equal(clientAddress("1.1.1.1, 2.2.2.2", 0), "2.2.2.2");
  // Fewer entries than hops: the left-most is all there is.
  assert.equal(clientAddress("2.2.2.2", 3), "2.2.2.2");
  assert.equal(clientAddress("", 1), "");
  assert.equal(clientAddress(null, 1), "");
  assert.equal(clientAddress("::ffff:10.0.0.1", 1), "::ffff:10.0.0.1");
  assert.equal(clientAddress("evil\r\nx: y", 1), "");
});

test("env integers", () => {
  assert.equal(intFromEnv(undefined, 1), 1);
  assert.equal(intFromEnv("2", 1), 2);
  assert.equal(intFromEnv("-3", 1), 1);
  assert.equal(intFromEnv("x", 7), 7);
});

async function drain(stream) {
  const reader = stream.getReader();
  let n = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) return n;
    n += value.byteLength;
  }
}

function source(chunks, size, pulled) {
  let i = 0;
  return new ReadableStream({
    pull(c) {
      if (i++ >= chunks) return c.close();
      pulled.n += size;
      c.enqueue(new Uint8Array(size));
    }
  });
}

test("streamed body is cut off at the cap (RA-6)", async () => {
  const pulled = { n: 0 };
  let flagged = false;
  const limited = limitBody(source(100, 64 * 1024, pulled), 256 * 1024, () => { flagged = true; });
  await assert.rejects(drain(limited), BodyTooLargeError);
  assert.ok(flagged);
  assert.ok(pulled.n <= 512 * 1024, `read ${pulled.n} bytes of 6.4 MB`);
});

test("body under the cap passes unchanged", async () => {
  const pulled = { n: 0 };
  const n = await drain(limitBody(source(3, 1000, pulled), 4000, () => assert.fail("flagged")));
  assert.equal(n, 3000);
});

test("a sign-in-disabled build answers on loopback hosts only (RA6-8)", () => {
  for (const h of ["localhost", "localhost:3000", "LOCALHOST:3000", "127.0.0.1", "127.0.0.1:3000", "127.1.2.3:80", "[::1]", "[::1]:3000"]) {
    assert.equal(isLoopbackHost(h), true, h);
  }
  for (const h of ["", null, undefined, "cap.example.com", "cap.example.com:443", "10.0.0.5:3000", "192.168.1.2",
                   "localhost.evil.com", "127.0.0.1.evil.com", "[::2]:3000", "[::1", "api", "0.0.0.0:3000"]) {
    assert.equal(isLoopbackHost(h), false, String(h));
  }
});


test("RA9-5: the proxy forwards X-API-Key (feed pushes) and Authorization, never cookies", () => {
  assert.ok(FORWARD_REQUEST_HEADERS.includes("x-api-key"));
  assert.ok(FORWARD_REQUEST_HEADERS.includes("authorization"));
  assert.ok(!FORWARD_REQUEST_HEADERS.includes("cookie"));
});
